"""Ollama falso para testes: responde /api/chat com uma lista roteirizada de respostas."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeOllama:
    def __init__(self, script=None, capabilities=("completion", "tools", "vision", "thinking"), context_length=262144):
        self.script = list(script or [])
        self.requests = []
        self.capabilities = list(capabilities)
        self.context_length = context_length
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/version":
                    return self._json({"version": "0.0-fake"})
                if self.path == "/api/tags":
                    return self._json({"models": [{"name": "fake:latest", "size": 1, "digest": "d",
                                                   "details": {"parameter_size": "1B"}}]})
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    return self._json({"capabilities": fake.capabilities,
                                       "model_info": {"general.architecture": "qwen3", "qwen3.context_length": fake.context_length}})
                if self.path != "/api/chat":
                    self.send_response(404)
                    self.end_headers()
                    return
                fake.requests.append(body)
                step = fake.script.pop(0) if fake.script else {"content": "fim"}
                if callable(step):
                    step = step(body)
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                chunks = []
                if step.get("thinking"):
                    chunks.append({"message": {"role": "assistant", "content": "", "thinking": step["thinking"]}, "done": False})
                for piece in _split(step.get("content", "")):
                    chunks.append({"message": {"role": "assistant", "content": piece}, "done": False})
                if step.get("tool_calls"):
                    chunks.append({"message": {"role": "assistant", "content": "", "tool_calls": [
                        {"function": {"name": n, "arguments": a}} for n, a in step["tool_calls"]]}, "done": False})
                if not step.get("no_done"):  # no_done: simula a conexão caindo antes do fim
                    chunks.append({"message": {"role": "assistant", "content": ""}, "done": True,
                                   "done_reason": step.get("done_reason", "stop"),
                                   "prompt_eval_count": 100, "eval_count": 20, "eval_duration": 1_000_000_000})
                try:
                    for c in chunks:
                        self.wfile.write(json.dumps(c).encode() + b"\n")
                        self.wfile.flush()
                except OSError:
                    pass  # o harness fechou a conexão no meio (ex.: cortou um raciocínio sem fim)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def _split(text, n=7):
    return [text[i:i + n] for i in range(0, len(text), n)] if text else []
