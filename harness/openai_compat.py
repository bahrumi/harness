"""Cliente para servidores com API compatível com OpenAI (/v1/chat/completions).

Serve para llama.cpp (`llama-server`, inclusive dividindo o modelo entre várias máquinas com `--rpc`), LM Studio,
vLLM, LocalAI, Jan e outros. Tem a mesma interface do cliente do Ollama (`harness/ollama.py`): recebe o payload no
formato do /api/chat do Ollama e devolve os pedaços também nesse formato, então o resto do harness não muda.
"""
import json
import time
import urllib.error
import urllib.request

from .ollama import OllamaError

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # servidor local: sem proxy do sistema


def _image_url(b64):
    mime = "image/jpeg" if b64.startswith("/9j/") else "image/webp" if b64.startswith("UklGR") else \
        "image/gif" if b64.startswith("R0lGOD") else "image/png"
    return f"data:{mime};base64,{b64}"


def to_openai_messages(messages):
    """Mensagens no formato do Ollama -> formato OpenAI. Os ids das chamadas de ferramenta são criados aqui,
    ligando cada resultado (role=tool) à chamada correspondente, na ordem."""
    out, pending, n = [], [], 0
    for m in messages:
        role = m.get("role")
        content = m.get("content") or ""
        if role == "assistant":
            msg = {"role": "assistant", "content": content}
            calls = []
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                n += 1
                cid = f"call_{n}"
                args = fn.get("arguments")
                calls.append({"id": cid, "type": "function", "function": {
                    "name": fn.get("name", ""),
                    "arguments": args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)}})
            if calls:
                msg["tool_calls"] = calls
                pending = [c["id"] for c in calls]
            out.append(msg)
        elif role == "tool":
            if pending:
                out.append({"role": "tool", "tool_call_id": pending.pop(0), "content": content})
            else:  # resultado sem a chamada (não deveria acontecer): vira texto para não quebrar o pedido
                out.append({"role": "user", "content": f"[result of {m.get('tool_name') or 'tool'}]\n{content}"})
        elif role == "user" and m.get("images"):
            parts = [{"type": "text", "text": content}] if content else []
            parts += [{"type": "image_url", "image_url": {"url": _image_url(b)}} for b in m["images"]]
            out.append({"role": "user", "content": parts})
        else:
            out.append({"role": role, "content": content})
    return out


def to_openai_payload(payload):
    body = {"model": payload.get("model"), "messages": to_openai_messages(payload.get("messages") or []),
            "stream": True, "stream_options": {"include_usage": True}}
    if payload.get("tools"):
        body["tools"] = payload["tools"]
    opts = payload.get("options") or {}
    if opts.get("temperature") is not None:
        body["temperature"] = opts["temperature"]
    if payload.get("think") is False:
        # Qwen3 e afins no llama.cpp/vLLM: desliga o raciocínio pelo template; os outros ignoram o campo
        body["chat_template_kwargs"] = {"enable_thinking": False}
    return body


class OpenAICompat:
    name = "OpenAI-compatível"

    def __init__(self, base_url, api_key=""):
        base = base_url.rstrip("/")
        self.base = base if base.endswith("/v1") else base + "/v1"
        self.root = self.base[:-3]
        self.api_key = api_key
        self._models = None
        self._props = None

    def _open(self, url, payload=None, timeout=30):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET", headers=headers)
        try:
            return _opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                err = json.loads(body).get("error", body)
                body = err.get("message", err) if isinstance(err, dict) else err
            except (ValueError, AttributeError):
                pass
            raise OllamaError(f"o servidor respondeu {e.code}: {body}") from None
        except (urllib.error.URLError, OSError) as e:
            raise OllamaError(f"não consegui falar com o servidor em {self.base}: {e}") from None

    def _json(self, url, timeout=10):
        with self._open(url, timeout=timeout) as r:
            return json.load(r)

    def _model_list(self):
        if self._models is None:
            self._models = self._json(self.base + "/models").get("data") or []
        return self._models

    def props(self):
        """/props do llama-server (contexto real e se o modelo vê imagens); {} nos outros servidores."""
        if self._props is None:
            try:
                self._props = self._json(self.root + "/props", timeout=5)
            except (OllamaError, ValueError):
                self._props = {}
        return self._props

    def version(self):
        self._model_list()
        build = self.props().get("build_info")
        return f"llama.cpp {build}" if build else "API OpenAI"

    def list_models(self):
        out = []
        for m in self._model_list():
            name = m.get("id", "")
            caps = self.capabilities(name)
            out.append({"name": name, "size": 0, "parameter_size": "",
                        "capabilities": sorted(caps) if caps is not None else None,
                        "context_length": self.context_length(name)})
        return out

    def capabilities(self, model, digest=""):
        """Só o llama-server diz o que o modelo faz; nos outros devolve None (desconhecido: deixa tentar)."""
        props = self.props()
        if "modalities" not in props:
            return None
        caps = {"completion", "tools"}
        if (props.get("modalities") or {}).get("vision"):
            caps.add("vision")
        return caps

    def context_length(self, model, digest=""):
        n = (self.props().get("default_generation_settings") or {}).get("n_ctx")
        if n:
            return int(n)  # llama-server: o contexto com que o servidor foi iniciado (-c)
        try:
            for m in self._model_list():
                if m.get("id") == model:
                    v = m.get("max_model_len") or m.get("context_length") or (m.get("meta") or {}).get("n_ctx_train")
                    return int(v) if v else None
        except (OllamaError, ValueError, TypeError):
            pass
        return None

    def chat_stream(self, payload, stop_event=None):
        """Mesmo contrato do Ollama.chat_stream: pedaços {"message": {...}} e um final com "done": True."""
        resp = self._open(self.base + "/chat/completions", to_openai_payload(payload), timeout=900)
        calls = {}  # índice -> {"name", "arguments"} (os argumentos chegam em pedaços)
        usage, timings, reason = {}, {}, None
        first = None
        try:
            for raw in resp:
                if stop_event is not None and stop_event.is_set():
                    return
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    err = chunk["error"]
                    raise OllamaError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
                usage = chunk.get("usage") or usage
                timings = chunk.get("timings") or timings
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    msg = {"role": "assistant", "content": delta.get("content") or ""}
                    think = delta.get("reasoning_content") or delta.get("reasoning")
                    if think:
                        msg["thinking"] = think
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", len(calls)), {"name": "", "arguments": ""})
                        fn = tc.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        args = fn.get("arguments")
                        slot["arguments"] += args if isinstance(args, str) else json.dumps(args) if args else ""
                    if msg["content"] or think:
                        first = first or time.time()
                        yield {"message": msg, "done": False}
                    reason = choice.get("finish_reason") or reason
        finally:
            resp.close()
        if calls:
            yield {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                for _, c in sorted(calls.items())]}, "done": False}
        out_tokens = usage.get("completion_tokens") or timings.get("predicted_n") or 0
        gen_ms = timings.get("predicted_ms") or ((time.time() - first) * 1000 if first else 0)
        yield {"message": {"role": "assistant", "content": ""}, "done": True,
               "done_reason": "length" if reason == "length" else "stop",
               "prompt_eval_count": usage.get("prompt_tokens") or (timings.get("prompt_n", 0) + timings.get("cache_n", 0)),
               "eval_count": out_tokens, "eval_duration": int(gen_ms * 1e6)}


def make_client(settings):
    """Cliente do backend escolhido nas configurações ("ollama" ou "openai")."""
    from .ollama import Ollama
    if settings.get("backend") == "local":
        from . import local
        client = OpenAICompat(local.MANAGER.url() if local.MANAGER else "http://127.0.0.1:1/v1")
        client.name = "llama.cpp"
        return client
    if settings.get("backend") == "openai":
        return OpenAICompat(settings.get("openai_url") or "http://127.0.0.1:8080/v1", settings.get("openai_key") or "")
    return Ollama(settings["ollama_url"])
