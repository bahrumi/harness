"""Infraestrutura dos testes e2e: Ollama falso programável, server.Handler numa thread e Chromium via Playwright."""
import json
import os
import socket
import struct
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import imagegen
import profiles
import server
import sessions
import settings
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
    (corpo_da_requisição) -> resposta. Chamadas estruturadas (corpo com `format`: o validador e o juiz de imagens)
    respondem `structured_reply` (um dict ou uma função corpo -> dict; padrão: {}, que o validador lê como "unsure" e o
    juiz como "não sei") e o corpo delas fica em `structured`.
    `requests` guarda o corpo JSON de cada chamada de chat sem `format`. `POST /api/show` (capacidades) responde
    `model_caps[modelo]` se houver (None = 404, modelo desconhecido), senão `capabilities` (padrão: sem "vision"); o
    corpo fica em `shows`. `GET /api/tags` lista `models` (nome ou dict com digest/modified_at)."""

    def __init__(self, script, capabilities=("completion", "tools"), model_caps=None, models=("fake:latest",)):
        self.script = script
        self.capabilities = list(capabilities)
        self.model_caps = dict(model_caps or {})
        self.models = list(models)
        self.requests = []
        self.shows = []
        self.structured = []
        self.structured_reply = {}
        self.loaded = []                  # GET /api/ps; POST /api/generate com keep_alive 0 tira daqui e fica em `unloads`
        self.unloads = []
        self._lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                listed = fake.loaded if self.path == "/api/ps" else fake.models     # /api/ps: modelos na VRAM
                body = json.dumps({"models": [m if isinstance(m, dict) else {"name": m} for m in listed]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    fake.shows.append(body)
                    caps = fake.model_caps.get(body.get("model"), fake.capabilities)
                    if caps is None:
                        self.send_response(404)
                        self.send_header("Content-Length", "2")
                        self.end_headers()
                        self.wfile.write(b"{}")
                        return
                    out = json.dumps({"capabilities": list(caps)}).encode()
                elif self.path == "/api/generate":                # descarregar da VRAM (keep_alive 0), E12
                    fake.unloads.append(body)
                    if body.get("keep_alive") == 0 and body.get("model") in fake.loaded:
                        fake.loaded.remove(body["model"])
                    out = json.dumps({"model": body.get("model"), "done": True, "done_reason": "unload"}).encode()
                elif "format" in body:
                    fake.structured.append(body)
                    reply = fake.structured_reply(body) if callable(fake.structured_reply) else fake.structured_reply
                    out = (json.dumps({"message": {"content": json.dumps(reply)}}) + "\n").encode()
                else:
                    out = "".join(json.dumps(c) + "\n" for c in fake.next_reply(body)).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:                           # o harness já desistiu (ex.: o vigia cortou a conexão)
                    pass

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


def tiny_png(w=64, h=64) -> bytes:
    """Um PNG válido de verdade (o navegador consegue desenhá-lo), de uma cor só."""
    import zlib
    row = b"\x00" + b"\x30\x80\xc0" * w
    raw = zlib.compress(row * h)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


class FakeComfy:
    """Servidor HTTP que imita a API do ComfyUI (E12): POST /prompt, GET /history/<id>, GET /view, POST /free,
    POST /interrupt, POST /queue, GET /queue, GET /models/checkpoints e GET /object_info/CheckpointLoaderSimple.
    `log` guarda (método, caminho) na ordem; `prompts` o corpo de cada POST /prompt. Comportamento:
    `polls` = quantos GET /history vazios antes da saída; `never_done` = nunca termina; `prompt_error` = corpo do 400
    do /prompt; `exec_error` = mensagem de um execution_error no histórico; `image` = bytes do /view;
    `models_route` = False responde 404 em /models/checkpoints (ComfyUI antigo)."""

    def __init__(self, checkpoints=("sd_xl_base_1.0.safetensors",), image=None):
        self.checkpoints = list(checkpoints)
        self.image = image if image is not None else tiny_png()
        self.polls, self.never_done, self.prompt_error, self.exec_error = 0, False, None, None
        self.models_route = True
        self.log, self.prompts = [], []
        self._seen = {}
        fake = self

        class H(BaseHTTPRequestHandler):
            def reply(self, status, body, ctype="application/json"):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.log.append(("GET", self.path))
                path = self.path.split("?")[0]
                if path == "/queue":
                    return self.reply(200, {"queue_running": [], "queue_pending": []})
                if path == "/models/checkpoints":
                    return self.reply(200, fake.checkpoints) if fake.models_route else self.reply(404, b"")
                if path == "/object_info/CheckpointLoaderSimple":
                    return self.reply(200, {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [fake.checkpoints, {}]}}}})
                if path.startswith("/history/"):
                    pid = path.rsplit("/", 1)[1]
                    n = fake._seen[pid] = fake._seen.get(pid, 0) + 1
                    if fake.never_done or n <= fake.polls:
                        return self.reply(200, {})
                    if fake.exec_error:
                        return self.reply(200, {pid: {"outputs": {}, "status": {"status_str": "error", "completed": False, "messages": [
                            ["execution_start", {"prompt_id": pid}],
                            ["execution_error", {"prompt_id": pid, "node_id": "3", "node_type": "KSampler",
                                                 "exception_message": fake.exec_error, "exception_type": "RuntimeError"}]]}}})
                    return self.reply(200, {pid: {"outputs": {"9": {"images": [{"filename": "harness_00001_.png", "subfolder": "", "type": "output"}]}},
                                                  "status": {"status_str": "success", "completed": True, "messages": []}}})
                if path == "/view":
                    return self.reply(200, fake.image, "image/png")
                self.reply(404, b"")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.log.append(("POST", self.path))
                body = json.loads(raw) if raw else {}
                if self.path == "/prompt":
                    fake.prompts.append(body)
                    if fake.prompt_error:
                        return self.reply(400, fake.prompt_error)
                    return self.reply(200, {"prompt_id": f"pid{len(fake.prompts)}", "number": len(fake.prompts), "node_errors": {}})
                if self.path in ("/free", "/interrupt", "/queue"):
                    fake.log[-1] = ("POST", self.path, body)
                    return self.reply(200, b"")
                self.reply(404, b"")

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def calls(self):
        """Só (método, caminho sem query) de cada chamada, para conferir a ordem."""
        return [(e[0], e[1].split("?")[0]) for e in self.log]

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


# atributos do módulo `server` lidos no import e trocados durante o teste
_PATCHED = ("OLLAMA_URL", "WORKSPACE", "PROFILES", "SESSIONS", "SYSTEM_PROMPT", "AUTO_APPROVE", "HOST", "WEB", "SETTINGS")


class HarnessServer:
    """server.Handler numa porta livre, ligado ao Ollama falso, com pastas temporárias. Começa com o Tor DESLIGADO
    (settings.json temporário), para os testes não dependerem de um Tor de verdade; `socks` aponta o modo Tor
    para um SOCKS5 falso (padrão: uma porta fechada)."""

    def __init__(self, ollama_url, auto_approve=False, socks=None):
        self.ollama_url, self.auto_approve, self.socks = ollama_url, auto_approve, socks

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
        server.SETTINGS = settings.Settings(root / "settings.json", default_tor=False, socks=self.socks or f"127.0.0.1:{closed_port()}")
        # geração de imagens (E12): um fluxo personalizado de verdade na pasta do projeto não vale nos testes
        self._imagegen = (imagegen.COMFYUI_URL, imagegen.WORKFLOW_FILE)
        imagegen.WORKFLOW_FILE = root / "imagegen_workflow.json"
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
        imagegen.COMFYUI_URL, imagegen.WORKFLOW_FILE = self._imagegen
        self.tmp.cleanup()


def closed_port() -> int:
    """Uma porta local onde (quase certamente) ninguém escuta."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _recv(conn, n):
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        if not chunk:
            raise ConnectionError("fechou")
        data += chunk
    return data


class FakeSocks:
    """Servidor SOCKS5 falso: registra o handshake de cada conexão em `log` (methods, user, password, atyp, host,
    port) e encaminha qualquer CONNECT para `target` (host, porta) local, ignorando o host pedido.
    `reply` != 0 responde esse código de erro SOCKS ao CONNECT."""

    def __init__(self, target=None, reply=0):
        self.target, self.reply, self.log = target, reply, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.addr = f"127.0.0.1:{self.sock.getsockname()[1]}"
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        entry = {}
        try:
            ver, n = _recv(conn, 2)
            entry["methods"] = list(_recv(conn, n))
            self.log.append(entry)                      # só handshakes (um teste de porta TCP não entra)
            if 2 in entry["methods"]:
                conn.sendall(b"\x05\x02")
                _recv(conn, 1)
                entry["user"] = _recv(conn, _recv(conn, 1)[0]).decode()
                entry["password"] = _recv(conn, _recv(conn, 1)[0]).decode()
                conn.sendall(b"\x01\x00")
            elif 0 in entry["methods"]:
                conn.sendall(b"\x05\x00")
            else:
                conn.sendall(b"\x05\xff")
                return conn.close()
            _, cmd, _, atyp = _recv(conn, 4)
            entry["atyp"] = atyp
            if atyp == 3:
                entry["host"] = _recv(conn, _recv(conn, 1)[0]).decode()
            else:
                entry["host"] = socket.inet_ntop(socket.AF_INET if atyp == 1 else socket.AF_INET6, _recv(conn, 4 if atyp == 1 else 16))
            entry["port"] = struct.unpack(">H", _recv(conn, 2))[0]
            if self.reply or not self.target:
                conn.sendall(bytes([5, self.reply or 1, 0, 1]) + b"\x00" * 6)
                return conn.close()
            up = socket.create_connection(self.target)
            conn.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
        except (OSError, ValueError):
            return conn.close()

        def pipe(a, b):
            try:
                while True:
                    data = a.recv(65536)
                    if not data:
                        break
                    b.sendall(data)
            except OSError:
                pass
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        back = threading.Thread(target=pipe, args=(up, conn), daemon=True)
        back.start()
        pipe(conn, up)
        back.join(5)
        conn.close()
        up.close()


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

    def start(self, script, auto_approve=False, socks=None, capabilities=("completion", "tools"), **ollama):
        self.ollama = FakeOllama(script, capabilities, **ollama).start()
        self._closers.append(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url, auto_approve, socks).start()
        self._closers.append(self.srv.stop)
        pw = sync_playwright().start()
        self._closers.append(pw.stop)
        browser = launch_browser(pw)
        self._closers.append(browser.close)
        self.context = browser.new_context()           # um contexto explícito: dá para abrir outra aba nele
        self._closers.append(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(15000)
        self.page.goto(self.srv.url)
        return self.page
