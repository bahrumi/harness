"""Loop do agente: modelo -> ferramentas -> resultados -> modelo ... até responder sem ferramentas."""
import base64
import json
import re
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import compact as C
from . import focus as F
from . import local as L
from . import small as S
from . import tools as T
from .ollama import OllamaError
from .openai_compat import make_client
from .prompt import build_system_prompt

OUTPUT_RESERVE = 4096  # tokens reservados para a resposta
CHARS_PER_TOKEN = 3.2
TOKENS_PER_IMAGE = 1000


def new_id():
    return "call_" + uuid.uuid4().hex[:10]


# ---------------------------------------------------------------- tool calls em texto (fallback)

_TOOL_CALL_RX = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
_FUNC_RX = re.compile(r"<function=([\w.-]+)>(.*?)</function>", re.S)
_PARAM_RX = re.compile(r"<parameter=([\w.-]+)>\n?(.*?)\n?</parameter>", re.S)


def parse_text_tool_calls(content, known):
    """Alguns modelos às vezes escrevem a chamada como texto em vez de usar tool_calls.
    Reconhece <tool_call>{json}</tool_call> e <function=x><parameter=y>..</parameter></function>."""
    calls = []
    for m in _TOOL_CALL_RX.finditer(content):
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            continue
        name = obj.get("name")
        args = obj.get("arguments", obj.get("parameters", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        name = S.fix_name(name, known)
        if name:
            calls.append({"id": new_id(), "function": {"name": name, "arguments": args or {}}})
    if not calls:
        for m in _FUNC_RX.finditer(content):
            name = S.fix_name(m.group(1), known)
            if not name:
                continue
            args = {}
            for pm in _PARAM_RX.finditer(m.group(2)):
                val = pm.group(2)
                try:
                    val = json.loads(val)
                except ValueError:
                    pass
                args[pm.group(1)] = val
            calls.append({"id": new_id(), "function": {"name": name, "arguments": args}})
    if not calls:  # a resposta inteira é só o JSON da chamada (às vezes dentro de uma cerca de código)
        obj = S.loose_json(content) if content.lstrip().startswith(("{", "```")) else None
        if isinstance(obj, dict) and isinstance(obj.get("arguments", obj.get("parameters")), dict):
            name = S.fix_name(obj.get("name"), known)
            if name:
                return [{"id": new_id(), "function": {"name": name, "arguments": obj.get("arguments", obj.get("parameters"))}}], ""
    if calls:
        content = _TOOL_CALL_RX.sub("", content)
        content = re.sub(r"<tool_call>\s*<function=.*?</function>\s*</tool_call>", "", content, flags=re.S)
        content = _FUNC_RX.sub("", content).strip()
    return calls, content


# ---------------------------------------------------------------- continuação automática

_INTENT_RX = re.compile(
    r"\b(vou|irei|agora vou|em seguida|a seguir|pr[oó]ximo passo|deixa eu|deixe-me|vamos (agora|l[aá])|"
    r"let me|i'?ll|i will|now i|next,? i|going to|voy a|ahora voy)\b", re.I)

NUDGES = {
    "length": ("a resposta foi cortada (limite de tamanho)",
               "[harness] Your previous reply was cut off because it hit the output length limit. Continue exactly "
               "where you stopped. If you were writing a big file, split it: write part of it now and add the rest "
               "with edit_file."),
    "connection": ("a conexão com o Ollama caiu no meio da resposta",
                   "[harness] Your previous reply was interrupted (the connection dropped). Continue the task from "
                   "where you stopped."),
    "empty": ("o modelo devolveu uma resposta vazia",
              "[harness] Your last reply was empty. Continue the task: call the next tool you need. If everything is "
              "done and verified, write the final summary for the user instead."),
    "intent": ("o modelo anunciou o próximo passo mas não chamou nenhuma ferramenta",
               "[harness] You described what you will do next but did not call any tool, so nothing happened. If "
               "there is more to do, call the tool now (do not just describe it). If the task is complete, give the "
               "final summary."),
    "loop": ("o modelo ficou repetindo o mesmo texto",
             "[harness] Your previous reply got stuck repeating the same text, so it was cut. Do not repeat it. "
             "Take the next concrete action with a tool, or give a short final answer."),
    "todos": ("ainda há itens pendentes na lista de tarefas",
              "[harness] Your task list still has unfinished items:\n{todos}\nKeep working on them now using the "
              "tools. If some are no longer needed, update the list with todo_write. When everything is done, give "
              "the final summary."),
}


def continue_reason(assistant, todos):
    """Por que vale pedir para o modelo continuar em vez de encerrar (ou None)."""
    if assistant.get("_cut"):
        return assistant["_cut"]
    text = (assistant.get("content") or "").strip()
    if not text:
        return "empty"
    if text.endswith("?"):
        return None  # o modelo fez uma pergunta ao usuário: parar é o certo
    if _INTENT_RX.search(text[-400:]) and len(text) < 1500:
        return "intent"
    if any(t.get("status") != "completed" for t in todos or []):
        return "todos"
    return None


def nudge_message(reason, todos):
    label, text = NUDGES[reason]
    pending = "\n".join(f"- [{t['status']}] {t['content']}" for t in todos or [] if t.get("status") != "completed")
    return {"role": "user", "content": text.format(todos=pending), "_auto": label, "_ts": time.time()}


# ---------------------------------------------------------------- contexto

def estimate_stored(m):
    """Tokens aproximados de uma mensagem do histórico salvo."""
    chars = len(m.get("content") or "") + len(json.dumps(m.get("tool_calls", ""))) + 20
    return int(chars / CHARS_PER_TOKEN) + len(m.get("_images") or []) * TOKENS_PER_IMAGE


def _estimate(messages):
    chars = sum(len(m.get("content") or "") + len(json.dumps(m.get("tool_calls", ""))) for m in messages)
    imgs = sum(len(m.get("images") or []) for m in messages)
    return int(chars / CHARS_PER_TOKEN) + imgs * TOKENS_PER_IMAGE


def build_messages(session, system_prompt, settings, vision, trim=True):
    """Converte o histórico salvo no formato do Ollama, cuidando do tamanho do contexto."""
    stored = session.messages
    summary = getattr(session, "summary", None)
    start = summary["upto"] if summary else 0
    keep_images = max(int(settings.get("keep_images", 4)), 0) if vision else 0

    # quais imagens (das mais recentes) continuam no contexto
    all_imgs = []
    for i, m in enumerate(stored):
        if i < start:
            continue
        for p in m.get("_images") or []:
            all_imgs.append((i, p))
    keep = set(all_imgs[-keep_images:]) if keep_images else set()

    def load(i, paths):
        out, dropped = [], 0
        for p in paths:
            if (i, p) in keep:
                try:
                    out.append(base64.b64encode((session.dir / p).read_bytes()).decode())
                    continue
                except OSError:
                    pass
            dropped += 1
        return out, dropped

    stale = S.stale_reads(stored, start)
    goal_i = next((i for i in range(len(stored) - 1, -1, -1) if stored[i].get("role") == "user"
                   and not stored[i].get("_auto") and not (stored[i].get("content") or "").startswith("[harness]")),
                  None)
    goal_msg = None
    msgs = []
    pending_imgs, pending_names = [], []

    def flush_tool_images():
        if pending_imgs or pending_names:
            text = "[Images returned by the tool calls above: " + ", ".join(pending_names) + "]"
            msg = {"role": "user", "content": text}
            if pending_imgs:
                msg["images"] = list(pending_imgs)
            else:
                msg["content"] += " (omitted from context to save space)"
            msgs.append(msg)
            pending_imgs.clear()
            pending_names.clear()

    for i, m in enumerate(stored):
        if i < start:
            continue
        role = m["role"]
        if role != "tool":
            flush_tool_images()
        if role == "user":
            msg = {"role": "user", "content": m.get("content", "")}
            imgs, dropped = load(i, m.get("_images") or [])
            if imgs:
                msg["images"] = imgs
            if dropped:
                msg["content"] += f"\n[{dropped} image(s) attached here were removed from context to save space]"
            if i == goal_i:
                goal_msg = msg
            msgs.append(msg)
        elif role == "assistant":
            msg = {"role": "assistant", "content": m.get("content", "")}
            if m.get("tool_calls"):
                msg["tool_calls"] = [{"function": c["function"]} for c in m["tool_calls"]]
            msgs.append(msg)
        elif role == "tool":
            content = m.get("content", "")
            if i in stale:
                content = ("[old read_file result removed from context: this file was read again or rewritten "
                           "later; use the newer result]")
            msgs.append({"role": "tool", "tool_name": m.get("tool_name", ""), "content": content})
            imgs, dropped = load(i, m.get("_images") or [])
            pending_imgs.extend(imgs)
            pending_names.extend(Path(p).name for p in m.get("_images") or [])
    flush_tool_images()

    if summary:
        note = ("[Summary of the earlier part of this conversation, written automatically because the context "
                "window was filling up. The full history is no longer available to you; rely on this summary.]\n\n"
                + summary["text"])
        if msgs and msgs[0]["role"] == "user":
            msgs[0] = dict(msgs[0], content=note + "\n\n---\n\n" + msgs[0]["content"])
        else:
            msgs.insert(0, {"role": "user", "content": note + "\n\n---\nContinue from where you left off."})

    budget = int(settings.get("num_ctx", 32768)) - OUTPUT_RESERVE
    sys_msg = {"role": "system", "content": system_prompt}
    trimmed = False
    if not trim:  # só para estimar o tamanho real
        return [sys_msg] + msgs

    # 1) encurtar resultados antigos de ferramentas
    if _estimate([sys_msg] + msgs) > budget:
        for m in msgs[:-6]:
            if m["role"] == "tool" and len(m["content"]) > 1200:
                m["content"] = m["content"][:600] + "\n[... old tool output trimmed ...]\n" + m["content"][-400:]
                trimmed = True
    # 2) descartar as trocas mais antigas, sempre recomeçando numa mensagem do usuário
    while _estimate([sys_msg] + msgs) > budget and len(msgs) > 2:
        cut = None
        for j in range(1, len(msgs)):
            if msgs[j]["role"] == "user" and not msgs[j]["content"].startswith("[Images returned"):
                cut = j
                break
        if cut is None or cut >= len(msgs) - 1:
            # uma única troca enorme: corta resultados de ferramentas no meio
            for m in msgs[:-2]:
                if m["role"] == "tool" and len(m["content"]) > 300:
                    m["content"] = m["content"][:300] + "\n[... trimmed ...]"
                m.pop("images", None)
            break
        msgs = msgs[cut:]
        trimmed = True
    pin = ""
    if goal_i is not None and not any(m is goal_msg for m in msgs):
        # o pedido atual saiu do contexto (cortado ou resumido): sem ele o modelo esquece o que estava fazendo
        goal = F.goal_text(stored, 3000)
        pin = f"\n\n[The user's current request, kept by the harness so it is not lost:]\n{goal}"
    if trimmed or pin:
        note = "[Note: older parts of this conversation were trimmed to fit the context window.]" if trimmed else ""
        msgs.insert(0, {"role": "user", "content": (note + pin).strip()})
        msgs.insert(1, {"role": "assistant", "content": "Understood."})
    return [sys_msg] + msgs


# ---------------------------------------------------------------- runner

class Runner:
    def __init__(self, session, settings, processes):
        self.session = session
        self.settings_obj = settings  # leitura ao vivo (ex.: modo trocado no meio da execução)
        self.settings = settings.all()
        self.processes = processes
        self.stop_event = threading.Event()
        self._approvals = {}
        self.thread = None
        self.ratio = 1.0  # calibra a estimativa de tokens com a contagem real do Ollama
        self._compact_requested = False  # botão Compactar apertado durante a tarefa
        self.guard = S.LoopGuard() if self.settings.get("loop_guard", True) else None
        self.recent_files = []  # arquivos lidos/escritos neste pedido (para completar edit_file sem path)

    # ---- controle
    def start(self, user_message):
        self.session.runner = self
        self.thread = threading.Thread(target=self._run_safe, args=(user_message,), daemon=True)
        self.thread.start()

    def request_compact(self):
        self._compact_requested = True
        self.session.emit("status", running=True, text="vai compactar antes do próximo passo…")

    def start_compact(self, force=True):
        self.session.runner = self
        self._force_compact = force
        self.thread = threading.Thread(target=self._run_safe, args=(None,), daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        for ev in list(self._approvals.values()):
            ev["event"].set()

    def resolve(self, approval_id, decision, feedback=""):
        ap = self._approvals.get(approval_id)
        if not ap:
            return False
        ap["decision"], ap["feedback"] = decision, feedback
        ap["event"].set()
        return True

    # ---- loop
    def _run_safe(self, user_message):
        s = self.session
        if user_message is not None or getattr(self, "_force_compact", True):
            s.emit("status", running=True, text="pensando…" if user_message else "resumindo a conversa…")
        try:
            if user_message is None:
                self._compact_only()
            else:
                self._run(user_message)
        except OllamaError as e:
            s.emit("error", text=str(e))
        except Exception as e:  # nunca deixar a sessão travada como "rodando"
            traceback.print_exc()
            s.emit("error", text=f"erro interno: {type(e).__name__}: {e}")
        finally:
            if user_message is not None:
                s.save()
            s.runner = None
            s.emit("done")

    def _add(self, msg):
        s = self.session
        with s.lock:
            s.messages.append(msg)
        s.emit("message", message=msg)
        s.save()

    def _prepare(self, compact_only=False):
        s, st = self.session, self.settings
        if st.get("backend") == "local":
            # modo local: o harness liga o llama-server com o modelo escolhido (ou troca, se mudou)
            if not L.MANAGER:
                raise OllamaError("o gerenciador de modelos locais não foi iniciado")
            try:
                L.MANAGER.ensure_running(st.get("local_model"), int(st["num_ctx"]), self.stop_event,
                                         lambda text: s.emit("status", running=True, text=text))
            except L.LocalError as e:
                raise OllamaError(str(e)) from None
            st["model"] = st.get("local_model")
        model = st.get("model")
        if not model:
            raise OllamaError("nenhum modelo escolhido. Abra Configurações e selecione um modelo do Ollama.")
        client = make_client(st)
        caps = client.capabilities(model)
        vision = caps is None or "vision" in caps  # desconhecido: deixa tentar
        max_ctx = client.context_length(model)
        if max_ctx and int(st["num_ctx"]) > max_ctx:
            st["num_ctx"] = max_ctx  # nunca pedir mais contexto do que o modelo aguenta
        workdir = Path(s.workdir or st["workdir"])
        if not workdir.is_dir():
            if compact_only:
                workdir = Path(st["workdir"])  # só resumir: a pasta não importa
            else:
                raise OllamaError(f"a pasta de trabalho não existe: {workdir}. Troque no 📁 do topo.")
        mode = self.settings_obj["mode"]
        tools = T.available_tools(vision, st.get("internet", True), mode)
        system_prompt = build_system_prompt(str(workdir), tools, mode, st.get("extra_prompt", ""))
        return client, model, caps, vision, workdir, tools, system_prompt

    def _compact_only(self):
        client, model, caps, vision, workdir, tools, system_prompt = self._prepare(compact_only=True)
        self._maybe_compact(client, model, caps, system_prompt, vision, force=getattr(self, "_force_compact", True))

    def _maybe_compact(self, client, model, caps, system_prompt, vision, force=False):
        """Resume a parte antiga da conversa se o contexto estiver perto do limite (ou se force=True)."""
        s, st = self.session, self.settings
        num_ctx = int(st["num_ctx"])
        est = int(_estimate(build_messages(s, system_prompt, st, vision, trim=False)) * self.ratio)
        limit = num_ctx * max(min(int(st.get("compact_at", 75)), 95), 30) / 100
        if not force and (not st.get("auto_compact", True) or est < limit):
            return False
        start = s.summary["upto"] if s.summary else 0
        cut = C.choose_cut(s.messages, start, min(int(num_ctx * 0.25), est // 3), estimate_stored)
        if cut is None:
            if force:
                s.emit("error", text="ainda não há o que resumir nesta conversa.")
            return False
        s.emit("status", running=True, text=f"contexto em ~{est * 100 // num_ctx}%: resumindo a conversa…")
        try:
            text = C.summarize(client, model, s.messages[start:cut], s.summary["text"] if s.summary else "",
                               num_ctx, CHARS_PER_TOKEN / self.ratio, caps is not None and "thinking" in caps,
                               self.stop_event, st.get("keep_alive", "30m"),
                               lambda n: s.emit("status", running=True, text=f"resumindo a conversa… ({n} caracteres)"))
        except OllamaError as e:
            s.emit("error", text=f"não consegui resumir a conversa: {e}")
            return False
        if self.stop_event.is_set() or not text:
            return False
        with s.lock:
            s.summary = C.make_summary_record(text, cut, len(s.messages))
        s.save()
        after = int(_estimate(build_messages(s, system_prompt, st, vision, trim=False)) * self.ratio)
        # a barrinha mostrava a contagem de antes da compactação até a próxima resposta do modelo
        s.usage = {"prompt_tokens": after, "output_tokens": 0, "context": after, "num_ctx": num_ctx, "estimated": True}
        s.save()
        s.emit("usage", usage=s.usage)
        s.emit("compacted", summary=s.summary, before=est, after=after, num_ctx=num_ctx, auto=not force)
        return True

    def _run(self, user_message):
        s, st = self.session, self.settings
        client, model, caps, vision, workdir, tools, system_prompt = self._prepare()
        if caps is not None and "tools" not in caps:
            s.emit("error", text=f"aviso: o Ollama diz que '{model}' não suporta tools; o agente pode não funcionar.")
        if user_message.get("_images") and not vision:
            s.emit("error", text=f"aviso: '{model}' não tem visão; as imagens anexadas serão ignoradas pelo modelo.")

        if s.title in ("", "Nova conversa") and user_message.get("content"):
            s.title = user_message["content"].strip().splitlines()[0][:70] or "Conversa com imagem"
            s.emit("title", title=s.title)
        self._add(user_message)

        def set_todos(todos):
            s.todos = todos
            s.emit("todos", todos=todos)

        # tirada uma vez por pedido: se mudasse a cada passo, o Ollama reprocessaria o contexto inteiro
        listing = S.workdir_listing(workdir)
        max_steps = int(st.get("max_steps", 100))
        max_nudges = max(int(st.get("auto_continue", 3)), 0)
        nudges = 0  # continuações automáticas seguidas sem nenhuma ferramenta chamada
        used_reasons = set()
        focus = st.get("focus_guard", True)
        self.progress = F.Progress(max_steps)
        verify_asked = False
        for step in range(1, max_steps + 1):
            if self.stop_event.is_set():
                break
            if focus and step > 1:
                note = self.progress.reminder(step, F.goal_text(s.messages, 800), s.todos)
                if note:
                    self._add({"role": "user", "content": note[1], "_auto": F.LABELS[note[0]], "_ts": time.time()})
            # menos ferramentas = menos erro em modelo pequeno: as de processo só aparecem quando há processo
            background = not st.get("lean_tools", True) or bool(self.processes and self.processes.keys(s.id))
            mode = self.settings_obj["mode"]  # ao vivo: trocar o modo no meio da tarefa já muda as ferramentas
            tools = T.available_tools(vision, st.get("internet", True), mode, background)
            tool_map = {t.name: t for t in tools}
            # refeito a cada passo: pega mudanças no AGENTS.md (memória do projeto)
            system_prompt = build_system_prompt(str(workdir), tools, mode, st.get("extra_prompt", ""), listing)
            force, self._compact_requested = self._compact_requested, False
            self._maybe_compact(client, model, caps, system_prompt, vision, force=force)
            if self.stop_event.is_set():
                break
            s.emit("status", running=True, text=f"passo {step}: gerando…")
            messages = build_messages(s, system_prompt, st, vision)
            sent_estimate = _estimate(messages)
            payload = {"model": model, "messages": messages, "tools": [t.schema for t in tools],
                       "options": {"num_ctx": int(st["num_ctx"])}, "keep_alive": st.get("keep_alive", "30m")}
            if st.get("temperature") is not None:
                payload["options"]["temperature"] = st["temperature"]
            if caps is not None and "thinking" in caps:
                payload["think"] = bool(st.get("think", True))

            think_limit = int(max(int(st.get("think_budget", 2000) or 0), 0) * CHARS_PER_TOKEN)
            assistant = self._stream(client, payload, tool_map, think_limit)
            if assistant and assistant.get("_think_cut"):
                # modelo pequeno às vezes fica preso raciocinando: refaz o passo sem raciocínio para ele agir
                s.emit("status", running=True, text=f"passo {step}: raciocínio longo demais, respondendo direto…")
                assistant = self._stream(client, dict(payload, think=False), tool_map)
            if assistant is None:  # interrompido antes de qualquer coisa
                break
            real = (assistant.get("_usage") or {}).get("prompt_tokens") or 0
            if sent_estimate and real > sent_estimate * self.ratio:
                self.ratio = min(real / sent_estimate, 3.0)
            self._add(assistant)
            calls = assistant.get("tool_calls") or []
            if not calls:
                reason = continue_reason(assistant, s.todos)
                if reason == "todos" and "todos" in used_reasons:
                    reason = None  # lista desatualizada: só insistir uma vez por pedido
                if reason and nudges < max_nudges and not self.stop_event.is_set():
                    nudges += 1
                    used_reasons.add(reason)
                    self._add(nudge_message(reason, s.todos))
                    continue
                if (reason is None and focus and st.get("verify_before_done", True) and not verify_asked
                        and "bash" in tool_map and self.progress.needs_verification()
                        and not self.stop_event.is_set()):
                    verify_asked = True  # uma vez por pedido: se ele não quiser/conseguir, não insistir
                    self._add({"role": "user", "content": self.progress.verify_message(),
                               "_auto": F.LABELS["verify"], "_ts": time.time()})
                    continue
                if reason and max_nudges:
                    s.emit("error", text=f"o modelo parou: {NUDGES[reason][0]}. Mande \"continue\" para ele seguir.")
                break
            nudges = 0

            for call in calls:
                if self.stop_event.is_set():
                    self._add(self._tool_msg(call, "cancelado: o usuário interrompeu o agente.", error=True))
                    continue
                result = self._execute(call, tool_map, workdir, vision, set_todos)
                self._add(result)
                tool = tool_map.get(call["function"]["name"])
                self.progress.record(call["function"]["name"], tool.kind if tool else "", call["function"].get("arguments"),
                                     bool(result.get("_error")), s.todos)
            self.progress.end_step()
        else:
            self._final_answer(client, model, caps, vision, workdir, max_steps)
            s.emit("error", text=f"limite de {max_steps} passos atingido; mande uma mensagem para continuar.")

        if self.stop_event.is_set():
            s.emit("error", text="interrompido.")

    def _final_answer(self, client, model, caps, vision, workdir, max_steps):
        """Passos esgotados: uma última resposta, sem ferramentas, dizendo o que foi feito e o que falta.
        Sem isso a conversa termina no meio de uma chamada de ferramenta e o usuário fica sem resumo."""
        s, st = self.session, self.settings
        if self.stop_event.is_set():
            return
        self._add({"role": "user", "content": F.final_message(max_steps, F.goal_text(s.messages, 800), s.todos),
                   "_auto": "limite de passos: pedindo um resumo final", "_ts": time.time()})
        system_prompt = build_system_prompt(str(workdir), [], self.settings_obj["mode"], st.get("extra_prompt", ""))
        payload = {"model": model, "messages": build_messages(s, system_prompt, st, vision),
                   "options": {"num_ctx": int(st["num_ctx"])}, "keep_alive": st.get("keep_alive", "30m")}
        if caps is not None and "thinking" in caps:
            payload["think"] = False
        s.emit("status", running=True, text="limite de passos: escrevendo o resumo final…")
        assistant = self._stream(client, payload, {})
        if assistant:
            assistant.pop("tool_calls", None)
            self._add(assistant)

    def _stream(self, client, payload, tool_map, think_limit=0):
        """Uma resposta do modelo. think_limit (caracteres) corta o raciocínio que não termina: nesse caso
        devolve {"_think_cut": True} para o passo ser refeito sem raciocínio."""
        s = self.session
        s.emit("assistant_start")
        content, thinking, calls = [], [], []
        final = {}
        started = time.time()
        first_token = None
        think_chars = unchecked = 0
        think_cut = looping = False
        stream = client.chat_stream(payload, self.stop_event)
        for chunk in stream:
            msg = chunk.get("message") or {}
            if msg.get("thinking"):
                thinking.append(msg["thinking"])
                s.emit("delta", field="thinking", text=msg["thinking"])
                first_token = first_token or time.time()
                think_chars += len(msg["thinking"])
                if think_limit and think_chars > think_limit and not content and not calls:
                    think_cut = True
                    break
            if msg.get("content"):
                content.append(msg["content"])
                s.emit("delta", field="content", text=msg["content"])
                first_token = first_token or time.time()
                unchecked += len(msg["content"])
                if unchecked >= 400:
                    unchecked = 0
                    if S.is_repeating("".join(content)):
                        looping = True
                        break
            for c in msg.get("tool_calls") or []:
                fn = c.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {"_raw": args}
                calls.append({"id": c.get("id") or new_id(), "function": {"name": fn.get("name", ""), "arguments": args}})
            if chunk.get("done"):
                final = chunk
        stream.close()
        if think_cut and not self.stop_event.is_set():
            s.emit("message", message={"role": "assistant", "content": "", "_discard": True})
            return {"_think_cut": True}
        text = "".join(content)
        if looping:
            text = text[:text.find(text[-60:]) + 60] + " […]"
        if not calls and ("<tool_call>" in text or "<function=" in text or text.lstrip().startswith(("{", "```"))):
            calls, text = parse_text_tool_calls(text, tool_map)
        think_text = "".join(thinking)
        if not calls and ("<tool_call>" in think_text or "<function=" in think_text):
            calls, _ = parse_text_tool_calls(think_text, tool_map)  # chamada escrita dentro do raciocínio
        for c in calls:
            S.repair_call(c, tool_map)  # nome ou argumentos quase certos: conserta em vez de devolver erro
        if self.stop_event.is_set() and not text and not calls and not thinking:
            s.emit("message", message={"role": "assistant", "content": "", "_discard": True})
            return None
        msg = {"role": "assistant", "content": text, "_ts": time.time()}
        if thinking:
            msg["_thinking"] = "".join(thinking)
        if calls and not self.stop_event.is_set():
            msg["tool_calls"] = calls
        if not self.stop_event.is_set() and not calls:
            if looping:
                msg["_cut"] = "loop"
            elif not final:
                msg["_cut"] = "connection"  # o stream terminou sem o pedaço final
            elif final.get("done_reason") == "length":
                msg["_cut"] = "length"
        if final:
            prompt_tokens = final.get("prompt_eval_count", 0)
            out_tokens = final.get("eval_count", 0)
            gen_s = (final.get("eval_duration") or 0) / 1e9
            s.usage = {"prompt_tokens": prompt_tokens, "output_tokens": out_tokens,
                       "context": prompt_tokens + out_tokens, "num_ctx": payload["options"]["num_ctx"],
                       "tok_per_s": round(out_tokens / gen_s, 1) if gen_s else None,
                       "ttft": round(first_token - started, 1) if first_token else None}
            msg["_usage"] = s.usage
            s.emit("usage", usage=s.usage)
        return msg

    def _tool_msg(self, call, text, error=False, images=(), diff=""):
        msg = {"role": "tool", "tool_name": call["function"]["name"], "tool_call_id": call["id"],
               "content": text, "_ts": time.time()}
        if error:
            msg["_error"] = True
        if images:
            msg["_images"] = [str(Path(p).relative_to(self.session.dir)) for p in images]
        if diff:
            msg["_diff"] = diff
        return msg

    def _execute(self, call, tool_map, workdir, vision, set_todos):
        s = self.session
        name = call["function"]["name"]
        args = call["function"].get("arguments") or {}
        tool = tool_map.get(name)
        if tool is None:
            return self._tool_msg(call, f"Erro: a ferramenta '{name}' não existe. Disponíveis: {', '.join(tool_map)}", error=True)
        if not isinstance(args, dict) or "_raw" in args:
            return self._tool_msg(call, "Erro: os argumentos precisam ser um objeto JSON válido.", error=True)

        if name == "edit_file":
            S.infer_edit_path(args, self.recent_files)
        blocked = S.missing_args(args, tool.schema) or (self.guard.check(name, args) if self.guard else None)
        if blocked:
            return self._tool_msg(call, blocked, error=True)

        decision = T.needs_approval(tool, args, self.settings_obj["mode"], workdir, s.always_allowed)
        if decision == "deny":
            return self._tool_msg(call, f"Negado: o modo somente-leitura não permite '{name}'.", error=True)
        if decision == "ask":
            answer, feedback = self._ask(call, tool, args, workdir)
            if answer == "deny":
                text = "O usuário NEGOU esta ação."
                if feedback:
                    text += f" Mensagem do usuário: {feedback}"
                return self._tool_msg(call, text, error=True)
            if answer == "always":
                s.always_allowed.add(name)

        s.emit("tool_start", call_id=call["id"], name=name)
        s.emit("status", running=True, text=f"executando {name}…")
        ctx = T.ToolContext(workdir=workdir, session_dir=s.dir, settings=self.settings, vision=vision,
                            stop_event=self.stop_event, processes=self.processes, todos_cb=set_todos,
                            emit_output=lambda txt: s.emit("tool_output", call_id=call["id"], text=txt), owner=s.id)
        try:
            res = tool.run(ctx, args)
        except T.ToolError as e:
            res = T.ToolResult(f"Erro: {e}", error=True)
        except Exception as e:
            traceback.print_exc()
            res = T.ToolResult(f"Erro inesperado em {name}: {type(e).__name__}: {e}", error=True)
        text = res.text
        if name in ("read_file", "write_file", "edit_file") and not res.error:
            path = str(T.resolve_path(ctx, args.get("path")))
            self.recent_files = [p for p in self.recent_files if p != path][-9:] + [path]
        if tool.kind == "edit" and not res.error and self.settings.get("verify_edits", True):
            text += S.syntax_check(T.resolve_path(ctx, args.get("path")))
        # um resultado sozinho não pode tomar a janela inteira (o que mais pesa em contexto pequeno)
        cap = max(4000, int(int(self.settings.get("num_ctx", 32768)) * 0.25 * CHARS_PER_TOKEN))
        if len(text) > cap:
            text = T.clip(text, cap) + ("\n[saída cortada para caber no contexto; use offset/limit, grep ou um "
                                        "comando mais específico para ver o resto]")
        if self.guard:
            text += self.guard.record(name, args, text, res.error)
        return self._tool_msg(call, text, error=res.error, images=res.images, diff=res.diff)

    def _ask(self, call, tool, args, workdir):
        s = self.session
        if self.stop_event.is_set():
            return "deny", ""
        aid = uuid.uuid4().hex[:8]
        ev = {"event": threading.Event(), "decision": "deny", "feedback": ""}
        self._approvals[aid] = ev
        dangerous = tool.name == "bash" and T.is_dangerous(args.get("command", ""))
        s.emit("approval", approval_id=aid, call_id=call["id"], name=tool.name, kind=tool.kind, args=args,
               preview=T.approval_preview(tool, args, workdir), dangerous=dangerous)
        s.emit("status", running=True, text="aguardando sua aprovação…")
        ev["event"].wait()
        self._approvals.pop(aid, None)
        decision = ev["decision"] if not self.stop_event.is_set() else "deny"
        s.emit("approval_resolved", approval_id=aid, decision=decision)
        return decision, ev["feedback"]
