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
SYNTHETIC_TOOLS = ("system_note", "check_images")   # chamadas inventadas pelo harness: não são ações do modelo


def _last_user(msgs) -> int:
    return max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=-1)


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
    arg = short(a.get("command") or a.get("path") or a.get("query") or a.get("url") or a.get("section") or "")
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
            out.append({"role": "assistant", "content": (m.get("content") or "") + _suffix(_collect_actions(pending))})
            pending = []
        else:
            flush_interrupted()
            out.append(m)
    return out


def state_block(msgs, request_text: str = "") -> str:
    """Texto 'onde estamos' para o fim do prompt de sistema: o que já foi feito neste pedido e o que falhou."""
    steps = _collect_actions(msgs[_last_user(msgs) + 1:])
    if not steps:
        return ""
    shown = steps[-12:]
    lines = ["", "", "## Estado do pedido atual (gerado pelo sistema)"]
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


def _size(msgs, tools_chars: int) -> int:
    return tools_chars + sum(len(m.get("content") or "") + sum(len(json.dumps(c)) for c in m.get("tool_calls") or []) + 12 for m in msgs)


def estimate_tokens(msgs, tools) -> int:
    return int(_size(msgs, len(json.dumps(tools))) / CHARS_PER_TOKEN)


def _clip(text: str, n: int) -> str:
    if len(text) <= n:
        return text
    return text[: n // 2] + f"\n… [{len(text) - n} caracteres omitidos para caber no contexto] …\n" + text[-(n // 2):]


def fit_context(msgs, tools, num_ctx: int):
    """Cabe a conversa na janela ANTES de o Ollama cortar sozinho. Devolve (mensagens, foi_compactado).
    Ordem: encurta saídas antigas de tools do pedido atual; depois descarta os turnos mais antigos; por fim
    encurta o que sobrou. Nunca mexe no prompt de sistema nem remove o pedido atual."""
    budget = max(1000, num_ctx - RESERVE_TOKENS) * CHARS_PER_TOKEN
    tools_chars = len(json.dumps(tools))
    msgs = [dict(m) for m in msgs]
    if _size(msgs, tools_chars) <= budget:
        return msgs, False
    cur = _last_user(msgs)
    older_tools = [i for i in range(cur + 1, len(msgs)) if msgs[i].get("role") == "tool"][:-1]
    for limit in (1500, 600, 250):
        for i in older_tools:
            msgs[i]["content"] = _clip(msgs[i].get("content") or "", limit)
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
    if _size(msgs, tools_chars) > budget:                       # último recurso
        last_tools = [i for i in range(cur + 1, len(msgs)) if msgs[i].get("role") == "tool"]
        if last_tools:
            msgs[last_tools[-1]]["content"] = _clip(msgs[last_tools[-1]].get("content") or "", 3000)
        msgs[cur]["content"] = _clip(msgs[cur].get("content") or "", 6000)
    return msgs, True
