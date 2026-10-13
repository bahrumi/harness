"""Servidor do chat: serve a UI e repassa as requisições ao Ollama (API OpenAI-compatível).

Sem dependências externas. Configuração por variáveis de ambiente:
  OLLAMA_URL   base da API  (padrão: http://localhost:11434)
  MODEL        modelo       (padrão: qwen3:8b)
  HOST / PORT  onde servir  (padrão: 127.0.0.1:8000)
"""
import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
MODEL = os.environ.get("MODEL", "qwen3:8b")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
INDEX = Path(__file__).parent / "static" / "index.html"


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/config":
            self._send(200, json.dumps({"model": MODEL}).encode())
        else:
            self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        if self.path != "/api/chat":
            return self._send(404, b'{"error":"not found"}')
        try:
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            messages = data["messages"]
        except (ValueError, KeyError):
            return self._send(400, b'{"error":"corpo invalido"}')

        payload = {"model": data.get("model") or MODEL, "messages": messages, "stream": True}
        req = urllib.request.Request(
            f"{OLLAMA_URL}/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            upstream = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            return self._send(e.code, e.read() or b'{"error":"erro no Ollama"}')
        except OSError as e:
            msg = f"Nao consegui falar com o Ollama em {OLLAMA_URL}: {e}"
            return self._send(502, json.dumps({"error": msg}).encode())

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            with upstream:
                while chunk := upstream.read1(4096):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # o navegador cancelou (botão parar)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"Chat em http://{HOST}:{PORT}  ->  {OLLAMA_URL}  (modelo {MODEL})")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
