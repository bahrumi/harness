"""Loop do agente: modelo -> ferramentas -> resultados -> modelo ... até responder sem ferramentas."""
import base64
import json
import re
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import tools as T
from .ollama import Ollama, OllamaError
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
        if name in known:
            calls.append({"id": new_id(), "function": {"name": name, "arguments": args or {}}})
    if not calls:
        for m in _FUNC_RX.finditer(content):
            name = m.group(1)
            if name not in known:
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
    if calls:
        content = _TOOL_CALL_RX.sub("", content)
        content = re.sub(r"<tool_call>\s*<function=.*?</function>\s*</tool_call>", "", content, flags=re.S)
        content = _FUNC_RX.sub("", content).strip()
    return calls, content


# ---------------------------------------------------------------- contexto

def _estimate(messages):
    chars = sum(len(m.get("content") or "") + len(json.dumps(m.get("tool_calls", ""))) for m in messages)
    imgs = sum(len(m.get("images") or []) for m in messages)
    return int(chars / CHARS_PER_TOKEN) + imgs * TOKENS_PER_IMAGE


def build_messages(session, system_prompt, settings, vision):
    """Converte o histórico salvo no formato do Ollama, cuidando do tamanho do contexto."""
    stored = session.messages
    keep_images = max(int(settings.get("keep_images", 4)), 0) if vision else 0

    # quais imagens (das mais recentes) continuam no contexto
    all_imgs = []
    for i, m in enumerate(stored):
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
            msgs.append(msg)
        elif role == "assistant":
            msg = {"role": "assistant", "content": m.get("content", "")}
            if m.get("tool_calls"):
                msg["tool_calls"] = [{"function": c["function"]} for c in m["tool_calls"]]
            msgs.append(msg)
        elif role == "tool":
            msgs.append({"role": "tool", "tool_name": m.get("tool_name", ""), "content": m.get("content", "")})
            imgs, dropped = load(i, m.get("_images") or [])
            pending_imgs.extend(imgs)
            pending_names.extend(Path(p).name for p in m.get("_images") or [])
    flush_tool_images()

    budget = int(settings.get("num_ctx", 32768)) - OUTPUT_RESERVE
    sys_msg = {"role": "system", "content": system_prompt}
    trimmed = False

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
    if trimmed:
        msgs.insert(0, {"role": "user", "content": "[Note: older parts of this conversation were trimmed to fit the context window.]"})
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

    # ---- controle
    def start(self, user_message):
        self.session.runner = self
        self.thread = threading.Thread(target=self._run_safe, args=(user_message,), daemon=True)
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
        s.emit("status", running=True, text="pensando…")
        try:
            self._run(user_message)
        except OllamaError as e:
            s.emit("error", text=str(e))
        except Exception as e:  # nunca deixar a sessão travada como "rodando"
            traceback.print_exc()
            s.emit("error", text=f"erro interno: {type(e).__name__}: {e}")
        finally:
            s.save()
            s.runner = None
            s.emit("done")

    def _add(self, msg):
        s = self.session
        with s.lock:
            s.messages.append(msg)
        s.emit("message", message=msg)
        s.save()

    def _run(self, user_message):
        s, st = self.session, self.settings
        model = st.get("model")
        if not model:
            raise OllamaError("nenhum modelo escolhido. Abra Configurações e selecione um modelo do Ollama.")
        client = Ollama(st["ollama_url"])
        caps = client.capabilities(model)
        vision = caps is None or "vision" in caps  # desconhecido: deixa tentar
        if caps is not None and "tools" not in caps:
            s.emit("error", text=f"aviso: o Ollama diz que '{model}' não suporta tools; o agente pode não funcionar.")
        if user_message.get("_images") and caps is not None and "vision" not in caps:
            s.emit("error", text=f"aviso: '{model}' não tem visão; as imagens anexadas serão ignoradas pelo modelo.")
        if caps is not None and "vision" not in caps:
            vision = False

        workdir = Path(s.workdir or st["workdir"])
        if not workdir.is_dir():
            raise OllamaError(f"a pasta de trabalho não existe: {workdir}")
        mode = st["mode"]
        tools = T.available_tools(vision, st.get("internet", True), mode)
        tool_map = {t.name: t for t in tools}
        system_prompt = build_system_prompt(str(workdir), tools, mode, st.get("extra_prompt", ""))

        if s.title in ("", "Nova conversa") and user_message.get("content"):
            s.title = user_message["content"].strip().splitlines()[0][:70] or "Conversa com imagem"
            s.emit("title", title=s.title)
        self._add(user_message)

        def set_todos(todos):
            s.todos = todos
            s.emit("todos", todos=todos)

        max_steps = int(st.get("max_steps", 100))
        for step in range(1, max_steps + 1):
            if self.stop_event.is_set():
                break
            s.emit("status", running=True, text=f"passo {step}: gerando…")
            messages = build_messages(s, system_prompt, st, vision)
            payload = {"model": model, "messages": messages, "tools": [t.schema for t in tools],
                       "options": {"num_ctx": int(st["num_ctx"])}, "keep_alive": st.get("keep_alive", "30m")}
            if st.get("temperature") is not None:
                payload["options"]["temperature"] = st["temperature"]
            if caps is not None and "thinking" in caps:
                payload["think"] = bool(st.get("think", True))

            assistant = self._stream(client, payload, set(tool_map))
            if assistant is None:  # interrompido antes de qualquer coisa
                break
            self._add(assistant)
            calls = assistant.get("tool_calls") or []
            if not calls:
                break

            for call in calls:
                if self.stop_event.is_set():
                    self._add(self._tool_msg(call, "cancelado: o usuário interrompeu o agente.", error=True))
                    continue
                self._add(self._execute(call, tool_map, workdir, vision, set_todos))
        else:
            s.emit("error", text=f"limite de {max_steps} passos atingido; mande uma mensagem para continuar.")

        if self.stop_event.is_set():
            s.emit("error", text="interrompido.")

    def _stream(self, client, payload, known_tools):
        s = self.session
        s.emit("assistant_start")
        content, thinking, calls = [], [], []
        final = {}
        started = time.time()
        first_token = None
        for chunk in client.chat_stream(payload, self.stop_event):
            msg = chunk.get("message") or {}
            if msg.get("thinking"):
                thinking.append(msg["thinking"])
                s.emit("delta", field="thinking", text=msg["thinking"])
                first_token = first_token or time.time()
            if msg.get("content"):
                content.append(msg["content"])
                s.emit("delta", field="content", text=msg["content"])
                first_token = first_token or time.time()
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
        text = "".join(content)
        if not calls and ("<tool_call>" in text or "<function=" in text):
            calls, text = parse_text_tool_calls(text, known_tools)
        if self.stop_event.is_set() and not text and not calls and not thinking:
            s.emit("message", message={"role": "assistant", "content": "", "_discard": True})
            return None
        msg = {"role": "assistant", "content": text, "_ts": time.time()}
        if thinking:
            msg["_thinking"] = "".join(thinking)
        if calls and not self.stop_event.is_set():
            msg["tool_calls"] = calls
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
                            emit_output=lambda txt: s.emit("tool_output", call_id=call["id"], text=txt))
        try:
            res = tool.run(ctx, args)
        except T.ToolError as e:
            return self._tool_msg(call, f"Erro: {e}", error=True)
        except Exception as e:
            traceback.print_exc()
            return self._tool_msg(call, f"Erro inesperado em {name}: {type(e).__name__}: {e}", error=True)
        return self._tool_msg(call, res.text, error=res.error, images=res.images, diff=res.diff)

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
