"""Infraestrutura dos testes e2e: Ollama falso programável, server.Handler numa thread e Chromium via Playwright."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import profiles
import server
import sessions
import systemprompt

try:
    from playwright.sync_api import sync_playwright
except ImportError:                                       # os e2e são pulados sem o Playwright
    sync_playwright = None

CHROMIUM = "/opt/pw-browsers/chromium"
requires_playwright = unittest.skipIf(sync_playwright is None, "playwright não está instalado")


def _chunks(item):
    """Uma resposta do roteiro: texto, uma mensagem/chunk (dict) ou uma lista de chunks."""
    if isinstance(item, str):
        return [{"message": {"content": item}}]
    if isinstance(item, dict):
        return [item if "message" in item else {"message": item}]
    return list(item)


class FakeOllama:
    """Servidor HTTP que imita o Ollama. `script` é uma lista de respostas (uma por chamada de chat) ou uma função
    (corpo_da_requisição) -> resposta. Chamadas estruturadas (corpo com `format`: revisor/validador) respondem
    {"edits": []}. `requests` guarda o corpo JSON de cada chamada de chat sem `format`."""

    def __init__(self, script):
        self.script = script
        self.requests = []
        self.structured = []
        self._lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"models": [{"name": "fake:latest"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if "format" in body:
                    fake.structured.append(body)
                    out = (json.dumps({"message": {"content": '{"edits": []}'}}) + "\n").encode()
                else:
                    out = "".join(json.dumps(c) + "\n" for c in fake.next_reply(body)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def next_reply(self, body):
        with self._lock:
            self.requests.append(body)
            n = len(self.requests) - 1
        if callable(self.script):
            return _chunks(self.script(body))
        if n < len(self.script):
            return _chunks(self.script[n])
        return _chunks("(roteiro esgotado)")

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


# atributos do módulo `server` lidos no import e trocados durante o teste
_PATCHED = ("OLLAMA_URL", "WORKSPACE", "PROFILES", "SESSIONS", "SYSTEM_PROMPT", "AUTO_APPROVE", "HOST", "WEB")


class HarnessServer:
    """server.Handler numa porta livre, ligado ao Ollama falso, com pastas temporárias."""

    def __init__(self, ollama_url, auto_approve=False):
        self.ollama_url, self.auto_approve = ollama_url, auto_approve

    def start(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.workspace = root / "workspace"
        self._saved = {k: getattr(server, k) for k in _PATCHED}
        server.OLLAMA_URL = self.ollama_url
        server.WORKSPACE = self.workspace.resolve()
        server.PROFILES = profiles.Profiles(root / "profiles")
        self.sessions_dir = root / "sessions"
        server.SESSIONS = sessions.Sessions(self.sessions_dir, server.WORKSPACE)
        server.SYSTEM_PROMPT = systemprompt.SystemPrompt(root / "system_prompt.md")
        server.AUTO_APPROVE = self.auto_approve
        server.HOST = "127.0.0.1"
        server.WEB = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)
        for k, v in self._saved.items():
            setattr(server, k, v)
        self.tmp.cleanup()


def launch_browser(pw):
    """Abre o Chromium: usa o do ambiente (/opt/pw-browsers/chromium) quando existir, senão o padrão do Playwright."""
    if os.path.exists(CHROMIUM):
        return pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
    return pw.chromium.launch()


class E2ETestCase(unittest.TestCase):
    """Base: self.start(script, auto_approve=False) sobe Ollama falso + servidor + navegador; tudo fecha no tearDown."""

    def setUp(self):
        self._closers = []

    def tearDown(self):
        for close in reversed(self._closers):
            try:
                close()
            except Exception:
                pass

    def start(self, script, auto_approve=False):
        self.ollama = FakeOllama(script).start()
        self._closers.append(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url, auto_approve).start()
        self._closers.append(self.srv.stop)
        pw = sync_playwright().start()
        self._closers.append(pw.stop)
        browser = launch_browser(pw)
        self._closers.append(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(15000)
        self.page.goto(self.srv.url)
        return self.page
