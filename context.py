"""Contexto do agente: deixa a conversa legível para um modelo pequeno.

Problemas que isto resolve (modelo de 8B, janela de 8k tokens):
- uma lista plana com todos os turnos, comandos e saídas faz o modelo tratar tudo como pendente;
- ele não sabe o que já executou e o que falhou neste pedido;
- quando a janela enche, o Ollama corta o histórico sozinho, sem avisar.

Tudo aqui trabalha numa CÓPIA enviada ao modelo; o histórico guardado (no navegador ou na sessão) não muda.
"""
import json
import re

CHARS_PER_TOKEN = 3.0        # estimativa conservadora para português
RESERVE_TOKENS = 2500        # espaço para a resposta (e o raciocínio)
ERROR_LINE_RE = re.compile(r"error|erro|fatal|not found|não encontrado|denied|negad|failed|falh|cannot|undefined|traceback", re.I)
MAX_ACTIONS_IN_SUFFIX = 6
SYNTHETIC_TOOLS = ("system_note", "check_images", "review_images")   # chamadas inventadas pelo harness: não são ações do modelo
# Raciocínio devolvido ao modelo (E10, P6): o `thinking` dos últimos passos do pedido atual, cortado.
KEEP_THINKING_STEPS = 2
MAX_THINKING_CHARS = 1200



def _last_user(msgs) -> int:
    return max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=-1)


def replaces_answer(call: dict) -> bool:
    """Depois desta chamada do harness, a próxima resposta com texto substitui a anterior? Vale para a conferência de
    imagens que reprovou alguma (E9: `rejected` não vazio; as da E8, sem `rejected`, valem como antes) e para o
    lembrete "você não mostrou as imagens" (system_note com `replace`). A conferência que só registra imagens
    aprovadas (`rejected` vazio) não substitui nada."""
    fn = call.get("function") or {}
    a = fn.get("arguments")
    if fn.get("name") == "system_note":
        return isinstance(a, dict) and a.get("replace") is True
    if fn.get("name") != "review_images":
        return False
    return not isinstance(a, dict) or "rejected" not in a or bool(a.get("rejected"))


def action_label(call: dict) -> str:
    fn = call.get("function", {})
    name = fn.get("name", "?")
    a = fn.get("arguments") or {}
    if not isinstance(a, dict):
        a = {}

    def short(v, n=70):
        v = str(v if v is not None else "").replace("\n", " ")
        return v[:n] + ("…" if len(v) > n else "")

    if name == "search":
        parts = [f'"{short(a.get("pattern"), 50)}"', short(a.get("path"), 40), short(a.get("glob"), 40)]
        return "search " + " ".join(p for p in parts if p and p != '""')
    if name == "read_file" and (a.get("start_line") or a.get("end_line")):
        return f"read_file {short(a.get('path'), 50)}:{a.get('start_line') or 1}-{a.get('end_line') or ''}"
    if name == "list_dir" and a.get("depth"):
        return f"list_dir {short(a.get('path') or '.', 50)} (depth {a.get('depth')})"
    arg = short(a.get("command") or a.get("path") or a.get("query") or a.get("url") or a.get("section") or a.get("prompt")
                or a.get("nome") or a.get("texto") or "")
    return f"{name} {arg}".strip()


def action_outcome(result):
    """(deu_certo, detalhe) a partir do texto devolvido pela tool."""
    text = (result or "").strip()
    if text.startswith("Erro:"):
        return False, (text[5:].strip().splitlines() or [""])[0][:140]
    m = re.match(r"\[exit (\d+)\]", text)
    if m and m.group(1) != "0":
        lines = [ln.strip() for ln in text.splitlines()[1:] if ln.strip()]
        line = next((ln for ln in lines if ERROR_LINE_RE.search(ln)), lines[0] if lines else "")
        return False, f"exit {m.group(1)}: {line[:140]}".rstrip(": ")
    return True, ""


def _collect_actions(msgs):
    """Pares (chamada, resultado) de uma sequência de mensagens, na ordem. Resultado ausente = ok None.
    Chamadas sintéticas do harness (SYNTHETIC_TOOLS) não contam: consomem o resultado, mas não aparecem."""
    actions, unresolved = [], []
    for m in msgs:
        if m.get("role") == "assistant":
            for c in m.get("tool_calls") or []:
                a = {"label": action_label(c), "ok": None, "detail": ""}
                if c.get("function", {}).get("name") not in SYNTHETIC_TOOLS:
                    actions.append(a)
                unresolved.append(a)
        elif m.get("role") == "tool" and unresolved:
            a = unresolved.pop(0)
            a["ok"], a["detail"] = action_outcome(m.get("content"))
    return actions


def trim_incomplete(turn):
    """Descarta no fim do turno uma chamada de tool sem todos os resultados (ex.: o pedido parou no meio).
    Mesma regra do trimIncomplete do navegador; o servidor aplica nas sessões."""
    for i in range(len(turn) - 1, -1, -1):
        calls = turn[i].get("tool_calls")
        if not isinstance(calls, list):
            continue
        results = sum(1 for m in turn[i + 1:] if m.get("role") == "tool")
        return list(turn[:i]) if results < len(calls) else list(turn)
    return list(turn)


def attribute_tool_results(msgs):
    """Cópia em que cada resultado de tool começa com uma linha dizendo que foi o ASSISTENTE quem executou a ação.
    O template do Qwen3 entrega o resultado dentro de um turno de usuário, e um modelo pequeno acaba achando que foi
    o usuário quem rodou o comando que falhou. Só a cópia enviada ao modelo muda; histórico e UI ficam puros."""
    out, calls = [], []
    for m in msgs:
        if m.get("role") == "assistant":
            calls += m.get("tool_calls") or []
        elif m.get("role") == "tool" and calls:
            c = calls.pop(0)
            name = c.get("function", {}).get("name", "?")
            if name not in SYNTHETIC_TOOLS:
                rest = action_label(c)[len(name):].strip()
                head = f"[Resultado da ferramenta {name} que VOCÊ (o assistente) executou" + (f": {rest}]" if rest else "]")
                m = {**m, "content": head + "\n" + (m.get("content") or "")}
        out.append(m)
    return out


def _suffix(actions) -> str:
    if not actions:
        return ""
    parts = []
    for a in actions[:MAX_ACTIONS_IN_SUFFIX]:
        mark = "✓" if a["ok"] else ("✗" + (f" ({a['detail']})" if a["detail"] else "") if a["ok"] is False else "?")
        parts.append(f"{a['label']} {mark}")
    more = len(actions) - MAX_ACTIONS_IN_SUFFIX
    return "\n\n[Ações executadas nesta resposta: " + " · ".join(parts) + (f" · e mais {more}" if more > 0 else "") + "]"


def compact_history(history):
    """Turnos antigos viram pergunta + resposta final, com um resumo curto das ações (sem as saídas completas).
    O pedido atual (a última mensagem do usuário) e tudo depois dela ficam intactos."""
    cur = _last_user(history)
    out, pending = [], []          # pending: mensagens de tools do turno antigo em andamento
    answer = None                  # (mensagem em `out`, ações) da última resposta final de um turno antigo

    def flush_interrupted():
        nonlocal pending
        acts = _collect_actions(pending)
        if acts:
            out.append({"role": "assistant", "content": "(turno interrompido, sem resposta final)" + _suffix(acts)})
        pending = []

    for i, m in enumerate(history):
        if i >= cur:
            flush_interrupted()
            out.extend(history[i:])
            break
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls") or role == "tool":
            pending.append(m)
        elif role == "assistant":
            acts = _collect_actions(pending)
            content = m.get("content") or ""
            reviewed = any(replaces_answer(c) for p in pending for c in p.get("tool_calls") or [])
            if reviewed and answer is not None and out and out[-1] is answer[0]:
                # resposta depois da conferência que reprovou imagens: com texto, ela substitui a anterior (que
                # mostrava uma imagem errada), somando as ações; vazia (o "OK" das conferências da E8) mantém a anterior
                if content.strip():
                    acts = answer[1] + acts
                    out[-1] = {"role": "assistant", "content": content + _suffix(acts)}
                    answer = (out[-1], acts)
            else:
                out.append({"role": "assistant", "content": content + _suffix(acts)})
                answer = (out[-1], acts)
            pending = []
        else:
            flush_interrupted()
            out.append(m)
            answer = None
    return out


STATE_HEAD = ("[Nota do sistema: estado do pedido atual. Não é saída da ferramenta acima nem mensagem do usuário.]")


def state_block(msgs, request_text: str = "") -> str:
    """Nota 'onde estamos': o que já foi feito neste pedido e o que falhou. Vai no fim do último resultado de tool
    da cópia enviada ao modelo (with_state), e não no prompt de sistema: assim o prompt fica idêntico em todos os
    passos (o Ollama reaproveita o cache do prefixo) e o lembrete fica perto de onde o modelo vai escrever."""
    steps = _collect_actions(msgs[_last_user(msgs) + 1:])
    if not steps:
        return ""
    shown = steps[-12:]
    lines = [STATE_HEAD]
    if request_text.strip():
        lines.append("Pedido: " + json.dumps(request_text.strip()[:200], ensure_ascii=False))
    lines.append("Ações que você já executou neste pedido, da mais antiga para a mais recente:")
    for n, a in enumerate(shown, len(steps) - len(shown) + 1):
        status = "ok" if a["ok"] else (("FALHOU" + (f" ({a['detail']})" if a["detail"] else "")) if a["ok"] is False else "sem resultado")
        lines.append(f"{n}. {a['label']} → {status}")
    failed = [a["label"] for a in steps if a["ok"] is False]
    if failed:
        repeated = sorted({lb for lb in failed if failed.count(lb) > 1})
        lines.append("Não repita uma ação que já falhou do mesmo jeito: leia o erro e mude a abordagem."
                     + (f" Já falhou mais de uma vez: {', '.join(repeated)}." if repeated else ""))
    lines.append("Continue a partir daqui; não refaça o que já deu certo.")
    return "\n".join(lines)


def with_state(msgs, block: str):
    """Cópia com a nota de estado (`block`, do state_block calculado sobre as mensagens puras) no fim do ÚLTIMO
    resultado de tool do pedido atual. Não cria mensagem nova: uma mensagem `user` no meio do pedido seria, para o
    template do Qwen, uma pergunta nova (muda a "última pergunta" e descarta o raciocínio). A nota diz que é do
    sistema, como a linha de autoria do attribute_tool_results diz quem executou a ação."""
    if not block:
        return list(msgs)
    cur = _last_user(msgs)
    last = max((i for i in range(cur + 1, len(msgs)) if msgs[i].get("role") == "tool"), default=None)
    out = list(msgs)
    if last is not None:
        out[last] = {**out[last], "content": (out[last].get("content") or "") + "\n\n" + block}
    return out


def with_thinking(msgs, recent):
    """Cópia em que as mensagens do assistente em `recent` ([(mensagem, raciocínio)], as do pedido atual, identificadas
    pelo próprio objeto) levam de volta o `thinking` que o modelo produziu, cortado em MAX_THINKING_CHARS. É o que o
    template do Qwen3.5 no Ollama espera: ele re-renderiza o <think> das mensagens do assistente depois da última
    pergunta. Qualquer outro `thinking` (ex.: vindo do navegador no /api/chat sem estado) sai. Só a cópia muda."""
    keep = {id(m): t for m, t in recent}
    out = []
    for m in msgs:
        if id(m) in keep:
            m = {**m, "thinking": _clip(keep[id(m)].strip(), MAX_THINKING_CHARS)}
        elif "thinking" in m:
            m = {k: v for k, v in m.items() if k != "thinking"}
        out.append(m)
    return out


def _size(msgs, tools_chars: int) -> int:
    return int(tools_chars + sum(len(m.get("content") or "") + len(m.get("thinking") or "")
                                 + sum(len(json.dumps(c)) for c in m.get("tool_calls") or []) + 12 for m in msgs))


def estimate_tokens(msgs, tools) -> int:
    return int(_size(msgs, len(json.dumps(tools))) / CHARS_PER_TOKEN)


def _clip(text: str, n: int) -> str:
    if len(text) <= n:
        return text
    return text[: n // 2] + f"\n… [{len(text) - n} caracteres omitidos para caber no contexto] …\n" + text[-(n // 2):]


def fit_context(msgs, tools, num_ctx: int):
    """Cabe a conversa na janela ANTES de o Ollama cortar sozinho. Devolve (mensagens, foi_compactado).
    Ordem: encurta saídas antigas de tools do pedido atual; tira o raciocínio devolvido (P6); tira as rodadas antigas
    da conferência de imagens; depois
    descarta os turnos mais antigos; por fim encurta o que sobrou. Nunca mexe no prompt de sistema nem remove o
    pedido atual."""
    budget = max(1000, num_ctx - RESERVE_TOKENS) * CHARS_PER_TOKEN
    tools_chars = len(json.dumps(tools))
    msgs = [dict(m) for m in msgs]
    if _size(msgs, tools_chars) <= budget:
        return msgs, False
    cur = _last_user(msgs)
    # o resultado da conferência (lista das imagens reprovadas) não é encurtado aqui: sem ele o modelo repetiria imagens
    older_tools = [i for i in range(cur + 1, len(msgs)) if msgs[i].get("role") == "tool"
                   and msgs[i].get("tool_name") != "review_images"][:-1]
    for limit in (1500, 600, 250):
        for i in older_tools:
            msgs[i]["content"] = _clip(msgs[i].get("content") or "", limit)
        if _size(msgs, tools_chars) <= budget:
            return msgs, True
    if any("thinking" in m for m in msgs):
        for m in msgs:
            m.pop("thinking", None)
        if _size(msgs, tools_chars) <= budget:
            return msgs, True
    # Conferência de imagens em várias rodadas (E9): o que veio antes da última conferência que reprovou imagens
    # (buscas, descrições e respostas já trocadas) sai da cópia. Fica a última resposta, que o modelo vai reescrever;
    # a conferência lista as imagens reprovadas e a nota de estado (no fim do último resultado) lista as ações.
    rounds = [i for i in range(cur + 1, len(msgs)) if msgs[i].get("role") == "assistant"
              and any(replaces_answer(c) for c in msgs[i].get("tool_calls") or [])]
    if rounds:
        keep = rounds[-1] - 1 if msgs[rounds[-1] - 1].get("role") == "assistant" and not msgs[rounds[-1] - 1].get("tool_calls") else rounds[-1]
        if keep > cur + 1:
            del msgs[cur + 1:keep]
            if _size(msgs, tools_chars) <= budget:
                return msgs, True
    dropped = False
    while cur > 1 and _size(msgs, tools_chars) > budget:
        j = 2
        while j < cur and msgs[j].get("role") != "user":
            j += 1
        del msgs[1:j]
        cur -= j - 1
        dropped = True
    if dropped and msgs[1].get("role") == "user":
        msgs[1]["content"] = "[Mensagens anteriores da conversa foram omitidas para caber no contexto.]\n" + (msgs[1].get("content") or "")
    last_tools = [i for i in range(cur + 1, len(msgs)) if msgs[i].get("role") == "tool"]
    for limit in (3000, 1500, 800):                             # último recurso, em degraus
        if _size(msgs, tools_chars) <= budget:
            break
        for i in last_tools[:-1]:
            msgs[i]["content"] = _clip(msgs[i].get("content") or "", min(limit, 1500))
        if last_tools:
            msgs[last_tools[-1]]["content"] = _clip(msgs[last_tools[-1]].get("content") or "", limit)
        msgs[cur]["content"] = _clip(msgs[cur].get("content") or "", 2 * limit)
    return msgs, True


def drop_images(msgs):
    """Cópia final para o Ollama sem nenhum campo `images`: o agente nunca recebe imagens (E9: quem vê é a chamada
    isolada do modelo de imagem, e o agente recebe a descrição). Um `images` mandado pelo navegador no histórico do
    /api/chat sem estado também é descartado."""
    return [{k: v for k, v in m.items() if k != "images"} if "images" in m else m for m in msgs]


# Filtro de eco: modelos pequenos às vezes copiam para a resposta as marcas que o harness insere no contexto
# (resumo de ações, cabeçalho do pedido atual, estado do pedido, autoria dos resultados, avisos e lembretes).
# Essas linhas saem da resposta antes de ela ser emitida e gravada; blocos de código cercados ficam intactos.
FENCE_SPLIT_RE = re.compile(r"(^[ \t]*```.*?(?:^[ \t]*```[^\n]*$|\Z))", re.S | re.M)
ECHO_LINE_RE = re.compile(
    r"^\s*(?:"
    r"\[Ações executadas nesta resposta\b"
    r"|#{1,6}\s*Pedido atual do usuário\b|Pedido atual do usuário \(responda a ESTE"
    r"|\[Resultado da ferramenta \S+ que VOCÊ \(o assistente\)"
    r"|\[Aviso do sistema, não escrito pelo usuário\b"
    r"|\[Nota do sistema:"
    r"|\[Mensagens anteriores da conversa foram omitidas\b"
    r"|Lembrete do sistema:"
    r"|\[Anexo do sistema, não escrito pelo usuário\b"
    r"|Conferência automática do sistema\b"
    r"|\[imagem vista: "
    r"|Avaliação do sistema: "
    r"|Checklist do sistema \(|Perguntas sobre a imagem \(respondidas"
    r")", re.I)
# o cabeçalho da nota de estado (E10) e o antigo, do fim do prompt de sistema (até a E9)
STATE_HEAD_RE = re.compile(r"^\s*(?:(?:#{1,6}\s*)?Estado do pedido atual \(gerado pelo sistema\)\s*"
                           r"|\[Nota do sistema: estado do pedido atual\b.*)$", re.I)
# linhas que o state_block escreve logo depois do cabeçalho
STATE_LINE_RE = re.compile(
    r"^\s*(?:Pedido: \"|Ações que você já executou neste pedido|\d+\. .*→ (?:ok|FALHOU|sem resultado)"
    r"|Não repita uma ação que já falhou|Continue a partir daqui)")


def _strip_echo_prose(text: str) -> str:
    out, in_state = [], False
    for line in text.split("\n"):
        if in_state and STATE_LINE_RE.match(line):
            continue
        in_state = False
        if STATE_HEAD_RE.match(line):
            in_state = True
            continue
        if not ECHO_LINE_RE.match(line):
            out.append(line)
    return "\n".join(out)


def strip_echo(text: str) -> str:
    """Remove da resposta do modelo as linhas que imitam marcas do sistema (fora de blocos de código cercados) e
    junta as linhas em branco que sobrarem. Texto sem nenhuma marca volta igual."""
    if not text:
        return text
    parts = FENCE_SPLIT_RE.split(text)
    cleaned = [_strip_echo_prose(p) if i % 2 == 0 else p for i, p in enumerate(parts)]
    if cleaned == parts:
        return text
    for i in range(0, len(cleaned), 2):
        cleaned[i] = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", cleaned[i])
    return "".join(cleaned).strip()
