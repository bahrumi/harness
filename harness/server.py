"""Servidor HTTP: interface web, API JSON e eventos ao vivo (SSE). Só biblioteca padrão."""
import base64
import json
import mimetypes
import os
import queue
import re
import string
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from . import catalog as K
from . import local as L
from . import tools as T
from .agent import Runner
import threading

from .config import DATA_DIR, MODES, ROOT, STATIC_DIR, Settings
from .ollama import OllamaError
from .openai_compat import make_client
from .sessions import SessionStore


class App:
    def __init__(self, data_dir=DATA_DIR, legacy_dir=ROOT / "sessions"):
        self.settings = Settings(Path(data_dir) / "settings.json")
        self.store = SessionStore(Path(data_dir) / "sessions")
        self.processes = T.ProcessRegistry()
        self.local = L.LocalManager(data_dir, self.settings)
        L.MANAGER = self.local
        self.imported = self.store.import_legacy(legacy_dir) if legacy_dir else []

    def compact_on_start(self, wait=False):
        """Ao iniciar: resume, uma de cada vez, as conversas que já passaram do limite do contexto."""
        def work():
            if not self.settings["auto_compact"] or self.settings["backend"] == "local":
                return  # local: não carrega um modelo pesado só para resumir; resume na próxima mensagem
            for _ in range(30):  # espera o Ollama subir (até ~1 min)
                try:
                    self.ollama().version()
                    break
                except OllamaError:
                    time.sleep(2)
            else:
                return
            for info in self.store.list():
                s = self.store.get(info["id"])
                if not s or not s.messages:
                    continue
                with s.lock:
                    if s.runner is not None:
                        continue
                    runner = Runner(s, self.settings, self.processes)
                    runner._force_compact = False
                    s.runner = runner
                runner._run_safe(None)
                if s.summary and s.summary.get("ts", 0) > time.time() - 600:
                    print(f"  resumida ao iniciar: {s.title}")
        t = threading.Thread(target=work, daemon=True)
        t.start()
        if wait:
            t.join()
        return t

    def ollama(self):
        return make_client(self.settings.all())

    def pick_default_model(self):
        """Se nenhum modelo foi escolhido, escolhe um instalado com tools (preferindo Qwen). No modo local, o
        melhor modelo já baixado para esta máquina."""
        if self.settings["backend"] == "local":
            if self.local.downloaded(self.settings["local_model"]):
                return
            ids = set(self.local.downloaded_ids())
            best = next((r["id"] for r in K.rank(self.local.hardware(), self.settings["num_ctx"]) if r["id"] in ids), None)
            self.settings.update({"local_model": best or ""})
            return
        if self.settings["model"]:
            return
        try:
            models = self.ollama().list_models()
        except OllamaError:
            return
        with_tools = [m for m in models if m["capabilities"] and "tools" in m["capabilities"]]
        pool = with_tools or models
        if not pool:
            return
        pool.sort(key=lambda m: ("qwen" not in m["name"].lower(), "vision" not in (m["capabilities"] or []), -m["size"]))
        self.settings.update({"model": pool[0]["name"]})


ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn
    return deco


class HttpError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class Handler(BaseHTTPRequestHandler):
    app: App = None
    protocol_version = "HTTP/1.1"
    server_version = "harness/" + __version__

    def log_message(self, fmt, *args):
        if os.environ.get("HARNESS_DEBUG"):
            super().log_message(fmt, *args)

    # ---- helpers
    def send_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, cache=False):
        data = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        """Lê o corpo inteiro do pedido. Precisa acontecer em todo pedido, mesmo nas rotas que não usam o corpo:
        com a conexão mantida aberta (HTTP/1.1), um corpo que sobra vira o começo do pedido seguinte, que então
        falha (o navegador recebia 501 ao clicar em Instalar e depois em Baixar)."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise HttpError(400, "Content-Length inválido")
        if n > 100_000_000:
            self.close_connection = True
            raise HttpError(413, "corpo grande demais")
        self._raw = self.rfile.read(n) if n > 0 else b""

    def body(self):
        raw = getattr(self, "_raw", b"")
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise HttpError(400, "JSON inválido")

    def _check_origin(self):
        # Proteção contra sites de terceiros chamando a API local (CSRF / DNS rebinding).
        if os.environ.get("HARNESS_ALLOW_REMOTE"):
            return
        host = _hostname(self.headers.get("Host") or "")
        allowed = {"localhost", "127.0.0.1", "::1", self.server.server_address[0]}
        if host not in allowed:
            raise HttpError(403, "host não permitido")
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in {"localhost", "127.0.0.1", "::1", self.server.server_address[0]}:
            raise HttpError(403, "origem não permitida")

    def dispatch(self, method):
        url = urlparse(self.path)
        self._raw = b""
        try:
            self._read_body()
            self._check_origin()
            for m, rx, fn in ROUTES:
                if m == method:
                    match = rx.match(url.path)
                    if match:
                        result = fn(self, *[unquote(g) for g in match.groups()], query=parse_qs(url.query))
                        if result is not None:
                            self.send_json(result)
                        return
            raise HttpError(404, "não encontrado")
        except HttpError as e:
            self.send_json({"error": str(e)}, e.code)
        except (OllamaError, ValueError) as e:
            self.send_json({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)
            except OSError:
                pass

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")


def _hostname(host_header):
    """Nome do host de um cabeçalho Host, sem a porta. Entende IPv6 entre colchetes ("[::1]:8765" -> "::1")."""
    try:
        return (urlparse("//" + host_header.strip()).hostname or "").lower()
    except ValueError:
        return ""


def _session(h, sid):
    s = h.app.store.get(sid)
    if not s:
        raise HttpError(404, "sessão não existe")
    return s


# ---------------------------------------------------------------- rotas

@route("GET", "/")
def index(h, query):
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "md.js", "app.js"):
        html = html.replace(f"/static/{name}\"", f"/static/{name}?v={__version__}\"")
    body = html.encode()
    h.send_response(200)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(body)


@route("GET", "/static/(.+)")
def static(h, name, query):
    path = (STATIC_DIR / name).resolve()
    if not T.is_inside(path, STATIC_DIR) or not path.is_file():
        raise HttpError(404, "não encontrado")
    h.send_file(path)


@route("GET", "/api/state")
def state(h, query):
    app = h.app
    info = {"version": __version__, "settings": app.settings.all(), "modes": MODES,
            "playwright": T.playwright_available(), "ollama": None, "models": [], "ollama_error": None,
            "home": str(Path.home())}
    if app.settings["backend"] == "local":
        return dict(info, **local_state(app))
    try:
        client = app.ollama()
        info["backend_name"] = client.name
        info["ollama"] = client.version()
        info["models"] = client.list_models()
    except OllamaError as e:
        info["ollama_error"] = str(e)
    return info


def local_state(app):
    """Estado do modo local no formato do /api/state (modelos = os baixados)."""
    m = app.local
    srv = m.status()
    models = [{"name": r["id"], "label": r["name"], "size": int(r["size_gb"] * 1e9), "parameter_size": "",
               "capabilities": ["completion", "tools"] + (["vision"] if r["vision"] else []),
               "context_length": r["ctx"]} for r in K.CATALOG if m.downloaded(r["id"])]
    error = None
    if not m.llama_server():
        error = "o llama.cpp ainda não está instalado: abra Modelos"
    elif not models:
        error = "nenhum modelo baixado: abra Modelos"
    current = K.BY_ID.get(app.settings["local_model"], {}).get("name") or "nenhum modelo"
    state = {"ready": "carregado", "starting": "carregando", "error": "erro"}.get(srv["state"], "liga ao enviar")
    return {"backend_name": "llama.cpp", "ollama": f"llama.cpp · {current} ({state})", "models": models,
            "ollama_error": error, "local_server": srv}


@route("GET", "/api/local")
def local_overview(h, query):
    if query.get("refresh"):
        h.app.local.hardware(refresh=True)
    return h.app.local.overview(int(h.app.settings["num_ctx"]))


@route("POST", "/api/local/install")
def local_install(h, query):
    h.app.local.install()
    return {"ok": True}


@route("POST", "/api/local/download")
def local_download(h, query):
    mid = h.body().get("id", "")
    try:
        h.app.local.download(mid)
    except L.LocalError as e:
        raise HttpError(400, str(e))
    return {"ok": True}


@route("POST", "/api/local/cancel")
def local_cancel(h, query):
    h.app.local.cancel(h.body().get("id", ""))
    return {"ok": True}


@route("POST", "/api/local/delete")
def local_delete(h, query):
    mid = h.body().get("id", "")
    if mid not in K.BY_ID:
        raise HttpError(400, "modelo desconhecido")
    h.app.local.delete(mid)
    if h.app.settings["local_model"] == mid:
        h.app.settings.update({"local_model": ""})
        h.app.pick_default_model()
    return {"ok": True}


@route("POST", "/api/local/use")
def local_use(h, query):
    """Passa a usar este modelo local (e o modo local). O servidor troca de modelo na próxima mensagem."""
    mid = h.body().get("id", "")
    if not h.app.local.downloaded(mid):
        raise HttpError(400, "esse modelo ainda não foi baixado")
    return {"settings": h.app.settings.update({"backend": "local", "local_model": mid})}


@route("POST", "/api/local/stop")
def local_stop(h, query):
    h.app.local.stop()
    return {"ok": True}


@route("POST", "/api/settings")
def save_settings(h, query):
    app = h.app
    before = {k: app.settings[k] for k in ("backend", "ollama_url", "openai_url")}
    settings = app.settings.update(h.body())
    if any(settings[k] != v for k, v in before.items()):
        # trocou de servidor: o modelo escolhido pode não existir lá; escolhe um que exista
        try:
            names = [m["name"] for m in app.ollama().list_models()]
        except OllamaError:
            names = None
        if names is not None and settings["model"] not in names:
            app.settings.update({"model": ""})
            app.pick_default_model()
            settings = app.settings.all()
    return {"settings": settings}


@route("GET", "/api/fs")
def list_fs(h, query):
    """Lista pastas para o seletor de pasta de trabalho."""
    raw = (query.get("path") or [""])[0] or str(Path.home())
    p = Path(raw).expanduser()
    if not p.is_dir():
        raise HttpError(400, f"não é uma pasta: {p}")
    p = p.resolve()
    dirs = []
    try:
        for c in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if c.is_dir() and not c.name.startswith("."):
                dirs.append(c.name)
    except PermissionError:
        pass
    roots = []
    if os.name == "nt":
        roots = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "dirs": dirs[:500], "roots": roots}


@route("POST", "/api/fs/mkdir")
def make_dir(h, query):
    p = Path(h.body().get("path", "")).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return {"path": str(p.resolve())}


@route("GET", "/api/sessions")
def list_sessions(h, query):
    return {"sessions": h.app.store.list()}


@route("POST", "/api/sessions")
def create_session(h, query):
    workdir = h.body().get("workdir") or h.app.settings["workdir"]
    p = Path(workdir).expanduser()
    if not p.is_dir():
        raise HttpError(400, f"a pasta não existe: {p}")
    return h.app.store.create(str(p.resolve())).to_dict()


@route("GET", "/api/sessions/([\\w-]+)")
def get_session(h, sid, query):
    return _session(h, sid).to_dict()


@route("PATCH", "/api/sessions/([\\w-]+)")
def patch_session(h, sid, query):
    s = _session(h, sid)
    data = h.body()
    if "title" in data:
        s.title = str(data["title"])[:120] or s.title
    if "workdir" in data:
        p = Path(data["workdir"]).expanduser()
        if not p.is_dir():
            raise HttpError(400, f"a pasta não existe: {p}")
        s.workdir = str(p.resolve())
    if data.get("clear_permissions"):
        s.always_allowed.clear()
    s.save()
    s.emit("session", session=s.to_dict(full=False))
    return s.to_dict(full=False)


@route("DELETE", "/api/sessions/([\\w-]+)")
def delete_session(h, sid, query):
    return {"ok": h.app.store.delete(sid)}


@route("GET", "/api/sessions/([\\w-]+)/files/(.+)")
def session_file(h, sid, name, query):
    s = _session(h, sid)
    path = (s.dir / name).resolve()
    if not T.is_inside(path, s.dir) or not path.is_file():
        raise HttpError(404, "arquivo não existe")
    h.send_file(path, cache=True)


@route("POST", "/api/sessions/([\\w-]+)/message")
def send_message(h, sid, query):
    s = _session(h, sid)
    data = h.body()
    text = (data.get("text") or "").strip()
    images = data.get("images") or []
    if not text and not images:
        raise HttpError(400, "mensagem vazia")
    with s.lock:
        if s.runner is not None:
            raise HttpError(409, "o agente já está trabalhando nesta conversa; espere ou interrompa")
        saved = []
        for i, durl in enumerate(images[:10]):
            m = re.match(r"data:image/(\w+);base64,(.+)", durl, re.S)
            if not m:
                continue
            raw = base64.b64decode(m.group(2))
            ext = "." + m.group(1).replace("jpeg", "jpg")
            ctx = type("C", (), {"session_dir": s.dir, "settings": h.app.settings.all()})
            path = T.save_image(ctx, raw, ext, "user")
            saved.append(str(path.relative_to(s.dir)))
        msg = {"role": "user", "content": text, "_ts": time.time()}
        if saved:
            msg["_images"] = saved
        runner = Runner(s, h.app.settings, h.app.processes)
        s.runner = runner
        s.live["running"] = True
    runner.start(msg)
    return {"ok": True}


@route("POST", "/api/sessions/([\\w-]+)/compact")
def compact_session(h, sid, query):
    """Resume a conversa agora (botão "Resumir")."""
    s = _session(h, sid)
    with s.lock:
        if s.runner is not None:
            if getattr(s.runner, "_force_compact", None) is not None:
                raise HttpError(409, "a conversa já está sendo compactada")
            s.runner.request_compact()
            return {"queued": True}
        runner = Runner(s, h.app.settings, h.app.processes)
        s.runner = runner
        s.live["running"] = True
    runner.start_compact()
    return {"ok": True}


@route("POST", "/api/sessions/([\\w-]+)/stop")
def stop_session(h, sid, query):
    s = _session(h, sid)
    if s.runner:
        s.runner.stop()
    return {"ok": True}


@route("POST", "/api/sessions/([\\w-]+)/approve")
def approve(h, sid, query):
    s = _session(h, sid)
    data = h.body()
    if data.get("decision") not in ("allow", "always", "deny"):
        raise HttpError(400, "decision deve ser allow, always ou deny")
    if not s.runner or not s.runner.resolve(data.get("approval_id"), data["decision"], data.get("feedback", "")):
        raise HttpError(404, "pedido de aprovação não está mais pendente")
    return {"ok": True}


@route("POST", "/api/sessions/([\\w-]+)/truncate")
def truncate(h, sid, query):
    """Apaga o histórico a partir de uma mensagem (para reenviar/editar)."""
    s = _session(h, sid)
    idx = int(h.body().get("index", -1))
    with s.lock:
        if s.runner:
            raise HttpError(409, "pare o agente antes")
        if not 0 <= idx <= len(s.messages):
            raise HttpError(400, "índice inválido")
        s.messages = s.messages[:idx]
        if s.summary and idx < s.summary["upto"] + 2:
            s.summary = None  # o resumo cobria mensagens que foram apagadas
        elif s.summary:
            s.summary["at"] = min(s.summary["at"], idx)
    s.save()
    return s.to_dict()


@route("GET", "/api/processes")
def processes(h, query):
    return {"processes": h.app.processes.describe()}


@route("POST", "/api/processes/(\\w+)/kill")
def kill_process(h, key, query):
    h.app.processes.kill(key)
    return {"ok": True}


@route("GET", "/api/sessions/([\\w-]+)/events")
def events(h, sid, query):
    s = _session(h, sid)
    q, snap = s.subscribe()
    try:
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Cache-Control", "no-cache")
        h.send_header("Connection", "keep-alive")
        h.send_header("X-Accel-Buffering", "no")
        h.end_headers()
        h.close_connection = True

        def send(ev):
            h.wfile.write(b"data: " + json.dumps(ev, ensure_ascii=False).encode() + b"\n\n")
            h.wfile.flush()

        send(dict(snap, type="snapshot"))
        while True:
            try:
                ev = q.get(timeout=15)
            except queue.Empty:
                h.wfile.write(b": ping\n\n")
                h.wfile.flush()
                continue
            send(ev)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass
    finally:
        s.unsubscribe(q)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(host, port, app=None):
    app = app or App()
    handler = type("BoundHandler", (Handler,), {"app": app})
    return Server((host, port), handler), app
