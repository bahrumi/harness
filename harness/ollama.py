"""Cliente mínimo da API nativa do Ollama (/api/chat, /api/tags, /api/show)."""
import json
import threading
import urllib.error
import urllib.request

# O Ollama é local: nunca passar pelo proxy do sistema.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class OllamaError(Exception):
    pass


class Ollama:
    name = "Ollama"

    def __init__(self, base_url):
        self.base = base_url.rstrip("/")
        self._show_cache = {}
        self._lock = threading.Lock()

    def _open(self, path, payload=None, timeout=30):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method="POST" if data is not None else "GET",
            headers={"Content-Type": "application/json"},
        )
        try:
            return _opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                body = json.loads(body).get("error", body)
            except ValueError:
                pass
            raise OllamaError(f"Ollama respondeu {e.code}: {body}") from None
        except (urllib.error.URLError, OSError) as e:
            raise OllamaError(f"não consegui falar com o Ollama em {self.base}: {e}") from None

    def version(self):
        with self._open("/api/version", timeout=5) as r:
            return json.load(r).get("version", "?")

    def list_models(self):
        with self._open("/api/tags", timeout=10) as r:
            models = json.load(r).get("models", [])
        out = []
        for m in models:
            name = m.get("name") or m.get("model")
            caps = self.capabilities(name, m.get("digest", ""))
            out.append({
                "name": name,
                "size": m.get("size", 0),
                "parameter_size": (m.get("details") or {}).get("parameter_size", ""),
                "capabilities": sorted(caps) if caps is not None else None,
                "context_length": self.context_length(name, m.get("digest", "")),
            })
        return out

    def show(self, model, digest=""):
        key = (model, digest)
        with self._lock:
            if key in self._show_cache:
                return self._show_cache[key]
        with self._open("/api/show", {"model": model}, timeout=30) as r:
            info = json.load(r)
        with self._lock:
            self._show_cache[key] = info
        return info

    def capabilities(self, model, digest=""):
        """Conjunto como {'completion','tools','vision','thinking'}; None se desconhecido."""
        try:
            caps = self.show(model, digest).get("capabilities")
        except OllamaError:
            return None
        return set(caps) if caps else None

    def context_length(self, model, digest=""):
        """Contexto máximo do modelo (model_info.<arch>.context_length); None se desconhecido."""
        try:
            info = self.show(model, digest)
        except OllamaError:
            return None
        found = []
        for section in (info.get("model_info") or {}, info.get("projector_info") or {}):
            for key, value in section.items():
                if key == "context_length" or key.endswith(".context_length"):
                    try:
                        found.append(int(value))
                    except (TypeError, ValueError):
                        pass
        if found:
            return max(found)
        # alguns modelos só trazem o valor nos parâmetros do Modelfile
        for line in str(info.get("parameters") or "").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "num_ctx" and parts[1].isdigit():
                return int(parts[1])
        return None

    def chat_stream(self, payload, stop_event=None):
        """Gera os pedaços (dicts) do /api/chat em stream. Para cedo se stop_event for setado."""
        payload = dict(payload, stream=True)
        resp = self._open("/api/chat", payload, timeout=900)
        try:
            for line in resp:
                if stop_event is not None and stop_event.is_set():
                    return
                line = line.strip()
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise OllamaError(chunk["error"])
                yield chunk
        finally:
            resp.close()
