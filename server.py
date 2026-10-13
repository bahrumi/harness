"""Servidor do agente: serve a UI e roda o loop de agente contra o Ollama (/api/chat).

Sem dependências externas. Configuração por variáveis de ambiente:
  OLLAMA_URL    base da API            (padrão: http://localhost:11434)
  MODEL         modelo                 (padrão: qwen3:8b)
  NUM_CTX       janela de contexto     (padrão: 8192) 
  THINK         0 desliga o raciocínio por padrão; a UI manda o escolhido a cada mensagem (padrão: 1)
  WORKSPACE     pasta das tools        (padrão: ./workspace)
  AUTO_APPROVE  1 executa comandos sem pedir confirmação (padrão: 0)
  VALIDATOR_MODEL modelo do modo bypass e do revisor de português (padrão: o mesmo de MODEL)
  WEB           0 desliga as tools de internet (padrão: 1)
  SEARXNG_URL   usa uma instância SearXNG na busca, em vez do DuckDuckGo
  PROFILES_DIR  pasta dos perfis       (padrão: ./profiles)
  SYSTEM_PROMPT_FILE  prompt de sistema personalizado (padrão: ./system_prompt.md; sem o arquivo vale o padrão do projeto)
  HOST / PORT   onde servir            (padrão: 127.0.0.1:8000)
"""
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import web
from agent import DEFAULT_SYSTEM_PROMPT, available_tools, run_turn, uses_sudo
from reviewer import review_text
from systemprompt import SystemPrompt, SystemPromptError
from profiles import KEEP, Profiles, ProfileError
from validator import validate_command

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
MODEL = os.environ.get("MODEL", "qwen3:8b")
NUM_CTX = int(os.environ.get("NUM_CTX", "8192"))
THINK = os.environ.get("THINK", "1") != "0"
WORKSPACE = Path(os.environ.get("WORKSPACE", Path(__file__).parent / "workspace")).resolve()
AUTO_APPROVE = os.environ.get("AUTO_APPROVE", "0") == "1"
VALIDATOR_MODEL = os.environ.get("VALIDATOR_MODEL") or MODEL     # só vale como padrão; veja side_model()
VALIDATOR_MODEL_ENV = os.environ.get("VALIDATOR_MODEL", "")
WEB = os.environ.get("WEB", "1") != "0"
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
INDEX = Path(__file__).parent / "static" / "index.html"
PROFILES = Profiles(os.environ.get("PROFILES_DIR") or Path(__file__).parent / "profiles")
SYSTEM_PROMPT = SystemPrompt(os.environ.get("SYSTEM_PROMPT_FILE") or Path(__file__).parent / "system_prompt.md")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
APPROVAL_TIMEOUT = 300

pending = {}  # id -> {"event": Event, "allow": bool}


def ollama_stream(model, think=None):
    def stream(messages, tools):
        body = {"model": model, "messages": messages, "tools": tools, "stream": True,
                "options": {"num_ctx": NUM_CTX}}
        body["think"] = THINK if think is None else bool(think)
        req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                for line in resp:
                    if line.strip():
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            raise RuntimeError(chunk["error"])
                        yield chunk
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            try:
                detail = json.loads(detail).get("error", detail)
            except ValueError:
                pass
            raise RuntimeError(detail) from None
        except OSError as e:
            raise RuntimeError(f"Não consegui falar com o Ollama em {OLLAMA_URL}: {e}") from None
    return stream


def side_model(chat_model: str) -> str:
    """Modelo do revisor e do validador: o do chat (senão o Ollama trocaria de modelo a cada chamada, e com 8 GB de
    VRAM não cabem dois), a menos que VALIDATOR_MODEL tenha sido definido de propósito."""
    return VALIDATOR_MODEL_ENV or chat_model


def validator_chat(messages, schema, model=None):
    """Chamada isolada ao modelo: sem tools, sem histórico, temperatura 0, saída JSON."""
    body = {"model": model or VALIDATOR_MODEL, "messages": messages, "stream": False, "format": schema,
            "think": False, "options": {"num_ctx": NUM_CTX, "temperature": 0}}
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)["message"]["content"]


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, ctype="application/json", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))

    def _allowed(self):
        """Só aceita requisições feitas pela própria página: barra outros sites abertos no seu navegador
        (que poderiam mandar POST/PUT/DELETE para localhost) e DNS rebinding."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        ok = not (HOST in LOOPBACK and (urllib.parse.urlsplit("//" + host).hostname or "") not in LOOPBACK)
        if origin is not None and urllib.parse.urlsplit(origin).netloc != host:
            ok = False
        if not ok:
            self._send(403, b'{"error":"origem nao permitida"}')
        return ok

    def _profile_path(self):
        """/api/profiles[/<id>[/avatar|/original]] -> (id, sub) ou None."""
        parts = urllib.parse.urlsplit(self.path).path.split("/")
        if parts[:3] != ["", "api", "profiles"] or len(parts) > 5:
            return None
        pid = urllib.parse.unquote(parts[3]) if len(parts) > 3 else ""
        return pid, (parts[4] if len(parts) > 4 else "")

    def _profile_get(self, pid, sub):
        try:
            if not pid:
                return self._send(200, json.dumps({"profiles": PROFILES.list()}).encode())
            if sub in ("avatar", "original"):
                f = (PROFILES.avatar_file if sub == "avatar" else PROFILES.original_file)(pid)
                if not f:
                    return self._send(404, b'{"error":"sem imagem"}')
                ctype = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}.get(f.suffix[1:], "application/octet-stream")
                return self._send(200, f.read_bytes(), ctype, [("Cache-Control", "no-cache"), ("X-Content-Type-Options", "nosniff"),
                                                              ("Content-Security-Policy", "default-src 'none'; sandbox")])
            prof = None if sub else PROFILES.get(pid)
            return self._send(200, json.dumps(prof).encode()) if prof else self._send(404, b'{"error":"perfil nao encontrado"}')
        except ProfileError as e:
            self._send(400, json.dumps({"error": str(e)}).encode())

    def do_GET(self):
        if not self._allowed():
            return
        route = self._profile_path()
        if route:
            self._profile_get(*route)
        elif self.path in ("/", "/index.html"):
            self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/markdown.js":
            self._send(200, (INDEX.parent / "markdown.js").read_bytes(), "application/javascript; charset=utf-8")
        elif self.path.startswith("/api/image?"):
            self._image()
        elif self.path == "/api/models":
            self._models()
        elif self.path == "/api/system-prompt":
            self._send(200, self._system_prompt_json())
        elif self.path == "/api/config":
            self._send(200, json.dumps({"model": MODEL, "workspace": str(WORKSPACE), "profiles_dir": str(PROFILES.root)}).encode())
        else:
            self._send(404, b'{"error":"not found"}')

    def do_PUT(self):
        if not self._allowed():
            return
        if self.path == "/api/system-prompt":
            try:
                SYSTEM_PROMPT.save(self._json_body().get("prompt"), DEFAULT_SYSTEM_PROMPT)
                return self._send(200, self._system_prompt_json())
            except (ValueError, AttributeError):
                return self._send(400, b'{"error":"corpo invalido"}')
            except SystemPromptError as e:
                return self._send(400, json.dumps({"error": str(e)}).encode())
        route = self._profile_path()
        if not route or not route[0] or route[1]:
            return self._send(404, b'{"error":"not found"}')
        try:
            data = self._json_body()
            PROFILES.save(route[0],
                          personality=data["personality"] if "personality" in data else KEEP,
                          avatar=data["avatar"] if "avatar" in data else KEEP,
                          original=data["avatar_original"] if "avatar_original" in data else KEEP,
                          model=data["model"] if "model" in data else KEEP)
            self._send(200, json.dumps(PROFILES.get(route[0])).encode())
        except (ValueError, TypeError):
            self._send(400, b'{"error":"corpo invalido"}')
        except ProfileError as e:
            self._send(400, json.dumps({"error": str(e)}).encode())

    def do_DELETE(self):
        if not self._allowed():
            return
        route = self._profile_path()
        if not route or not route[0] or route[1]:
            return self._send(404, b'{"error":"not found"}')
        try:
            PROFILES.delete(route[0])
            self._send(200, b"{}")
        except ProfileError as e:
            self._send(400, json.dumps({"error": str(e)}).encode())

    def _system_prompt_json(self):
        custom = SYSTEM_PROMPT.custom()
        return json.dumps({"prompt": custom if custom is not None else DEFAULT_SYSTEM_PROMPT, "default": DEFAULT_SYSTEM_PROMPT,
                           "custom": custom is not None, "path": str(SYSTEM_PROMPT.path)}).encode()

    def _models(self):
        """Modelos instalados no Ollama (para escolher o modelo de um perfil)."""
        try:
            with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=10) as resp:
                names = sorted(m["name"] for m in json.load(resp).get("models", []))
            self._send(200, json.dumps({"models": names, "default": MODEL}).encode())
        except (OSError, ValueError, KeyError) as e:
            self._send(200, json.dumps({"models": [], "default": MODEL, "error": f"não consegui listar os modelos do Ollama: {e}"}).encode())

    def _image(self):
        """Proxy de imagens: o navegador nunca fala direto com a internet; vale a mesma proteção do fetch_url."""
        if not WEB:
            return self._send(403, "tools de internet desligadas (WEB=0)".encode(), "text/plain; charset=utf-8")
        url = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("u", [""])[0]
        try:
            img = web.fetch_image(url)
        except web.WebError as e:
            return self._send(502, str(e).encode(), "text/plain; charset=utf-8")
        self._send(200, img.data, img.ctype, [("Cache-Control", "max-age=3600"), ("X-Content-Type-Options", "nosniff"),
                                              ("Content-Security-Policy", "default-src 'none'; sandbox")])

    def do_POST(self):
        if not self._allowed():
            return
        try:
            data = self._json_body()
        except ValueError:
            return self._send(400, b'{"error":"corpo invalido"}')
        if self.path == "/api/approve":
            entry = pending.get(data.get("id"))
            if entry:
                entry["allow"] = bool(data.get("allow"))
                entry["password"] = str(data.get("password", ""))[:1000] if "password" in data else None
                entry["event"].set()
            return self._send(200, b"{}")
        if self.path == "/api/chat" and isinstance(data.get("messages"), list):
            return self._chat(data)
        self._send(404, b'{"error":"not found"}')

    def _chat(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        profile = data.get("profile")
        model = PROFILES.model(profile) or data.get("model") or MODEL          # o modelo do perfil vence
        side = side_model(model)

        def emit(event):
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()

        def approve(name, args):
            sudo = uses_sudo(name, args)  # sudo nunca é automático: sempre passa por você
            if AUTO_APPROVE and not sudo:
                return True, "", None
            verdict, reason = None, ""
            if data.get("bypass") and not sudo:
                verdict, reason = validate_command(lambda m, sc: validator_chat(m, sc, side), str(args.get("command", "")), str(WORKSPACE))
                emit({"type": "validation", "verdict": verdict, "reason": reason})
                if verdict == "safe":
                    return True, "", None
                # 'unsafe' ou 'unsure': quem decide é você, abaixo
            aid = uuid.uuid4().hex
            entry = pending[aid] = {"event": threading.Event(), "allow": False, "password": None}
            try:
                emit({"type": "approval", "id": aid, "name": name, "arguments": args, "needs_password": sudo,
                      "verdict": verdict})
                entry["event"].wait(APPROVAL_TIMEOUT)
                note = "O usuário negou a execução."
                if verdict == "unsafe":
                    note += f" O validador de segurança também recusou: {reason}"
                return entry["allow"], note, entry["password"] if sudo else None
            finally:
                pending.pop(aid, None)

        WORKSPACE.mkdir(parents=True, exist_ok=True)
        try:
            run_turn(data["messages"], ollama_stream(model, data.get("think")), emit, approve, WORKSPACE,
                     tools=available_tools(WEB), personality=PROFILES.personality(data.get("profile")), num_ctx=NUM_CTX,
                     system_template=SYSTEM_PROMPT.custom(),
                     reviewer=(lambda text: review_text(lambda m, sc: validator_chat(m, sc, side), text)) if data.get("review") else None)
        except (BrokenPipeError, ConnectionResetError):
            return  # navegador cancelou
        except Exception as e:
            try:
                emit({"type": "error", "message": str(e)})
            except OSError:
                return
        try:
            emit({"type": "done"})
        except OSError:
            pass

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"Agente em http://{HOST}:{PORT}  ->  {OLLAMA_URL}  (modelo {MODEL}, ctx {NUM_CTX})")
    print(f"Workspace: {WORKSPACE}  |  confirmação de comandos: {'desligada' if AUTO_APPROVE else 'ligada'}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
