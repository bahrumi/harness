"""Sessões: cada conversa vive no servidor, ligada a uma pasta de trabalho.

sessions/<id>/meta.json     {"id", "title", "folder", "created", "updated", "messages"}
sessions/<id>/history.json  lista de mensagens no formato do /api/chat: {"role", "content", "tool_calls"?, "tool_name"?}

`created` e `updated` são ISO 8601 em UTC com microssegundos (ex.: 2026-10-13T20:50:12.123456+00:00): comparar as
strings dá a mesma ordem que comparar as datas. `messages` é a contagem de mensagens do histórico (para a listagem
não precisar ler todos os históricos). O id (ex.: 20261013-205012-ab12cd) é a data-hora UTC da criação mais 6 hex
aleatórios: ordenável no tempo e sem caracteres perigosos. Apagar uma sessão apaga só sessions/<id>, NUNCA a pasta.
"""
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from context import trim_incomplete

ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
MAX_TITLE = 120
AUTO_TITLE = 60
MAX_IMPORT_BYTES = 2_000_000
MAX_FOLDER = 4096
ROLES = ("user", "assistant", "tool")


class SessionError(Exception):
    pass


class SessionNotFound(SessionError):
    pass


class SessionBusy(SessionError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _atomic_write(path: Path, data) -> None:
    """Grava num temporário da mesma pasta e troca com os.replace: quem lê vê o arquivo antigo ou o novo, nunca metade."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].rstrip("-")
    return slug or "sessao"


def clean_title(title) -> str:
    if title is None:
        return ""
    if not isinstance(title, str):
        raise SessionError("título inválido")
    title = title.strip()
    if len(title) > MAX_TITLE or any(ord(c) < 32 or ord(c) == 127 for c in title):
        raise SessionError(f"título inválido (uma linha, até {MAX_TITLE} caracteres)")
    return title


def auto_title(message: str) -> str:
    """Começo da primeira mensagem do usuário, numa linha só."""
    text = " ".join((message or "").split())
    return text if len(text) <= AUTO_TITLE else text[:AUTO_TITLE - 1].rstrip() + "…"


def clean_history(history) -> list:
    """Valida um histórico importado (a conversa antiga do navegador) e guarda só os campos conhecidos."""
    if history is None:
        return []
    if not isinstance(history, list):
        raise SessionError("histórico inválido: precisa ser uma lista de mensagens")
    if len(json.dumps(history, ensure_ascii=False).encode()) > MAX_IMPORT_BYTES:
        raise SessionError(f"histórico grande demais (máx. {MAX_IMPORT_BYTES // 1_000_000} MB)")
    out = []
    for m in history:
        if not isinstance(m, dict) or m.get("role") not in ROLES or not isinstance(m.get("content"), str):
            raise SessionError("histórico inválido: cada mensagem precisa de role (user, assistant ou tool) e content (texto)")
        msg = {"role": m["role"], "content": m["content"]}
        if m.get("tool_calls") is not None:
            if not isinstance(m["tool_calls"], list) or not all(isinstance(c, dict) for c in m["tool_calls"]):
                raise SessionError("histórico inválido: tool_calls precisa ser uma lista")
            msg["tool_calls"] = m["tool_calls"]
        if m.get("tool_name") is not None:
            if not isinstance(m["tool_name"], str):
                raise SessionError("histórico inválido: tool_name precisa ser texto")
            msg["tool_name"] = m["tool_name"]
        out.append(msg)
    return out


def settle(history: list, start: int, failed: bool) -> list:
    """Fecha um pedido: `start` é o índice da mensagem do usuário que o abriu. Remove do fim chamadas de tool sem
    todos os resultados; se o pedido deu erro sem nenhuma mensagem completa, a pergunta também sai do histórico
    (mesma regra do navegador: pergunta sem resposta não fica no contexto)."""
    turn = trim_incomplete(history[start + 1:])
    if failed and not turn:
        return history[:start]
    return history[:start + 1] + turn


class Turn:
    """Um pedido de chat em andamento numa sessão (segura a trava da sessão até finish)."""

    def __init__(self, store, sid, history, folder, lock):
        self.store, self.sid, self.history, self.folder, self._lock = store, sid, history, folder, lock
        self.start = len(history) - 1

    def record(self, message: dict) -> None:
        """Grava uma mensagem completa (chamado ANTES de ela ser enviada ao cliente)."""
        self.history.append(message)
        self.store._write_history(self.sid, self.history)

    def finish(self, failed: bool) -> None:
        try:
            self.history[:] = settle(self.history, self.start, failed)
            self.store._write_history(self.sid, self.history)
        finally:
            self._lock.release()


class Sessions:
    def __init__(self, root, workspace_root):
        self.root = Path(root).expanduser().resolve()
        self.workspace_root = Path(workspace_root).expanduser().resolve()
        self._guard = threading.Lock()      # protege o dicionário de travas
        self._locks = {}                     # id -> Lock: um pedido de chat por vez em cada sessão
        self._io = threading.RLock()         # leitura-modificação-escrita de meta/histórico

    # --- nomes e caminhos -------------------------------------------------------------------------------------
    def _dir(self, sid) -> Path:
        if not isinstance(sid, str) or not ID_RE.fullmatch(sid):
            raise SessionError("id de sessão inválido")
        d = (self.root / sid).resolve()
        if d.parent != self.root or d.name != sid:
            raise SessionError("id de sessão inválido")
        return d

    def _existing(self, sid) -> Path:
        d = self._dir(sid)
        if not (d / "meta.json").is_file():
            raise SessionNotFound("sessão não encontrada")
        return d

    def check_folder(self, folder) -> Path:
        """Pasta informada pelo usuário: absoluta (aceita ~), nem /, nem a home, nem dentro da raiz de sessões."""
        if not isinstance(folder, str) or not folder.strip() or len(folder) > MAX_FOLDER or "\x00" in folder:
            raise SessionError("pasta inválida")
        try:
            p = Path(folder.strip()).expanduser()
        except RuntimeError:                 # ~usuario que não existe
            raise SessionError("pasta inválida") from None
        if not p.is_absolute():
            raise SessionError("a pasta precisa ser um caminho absoluto (ex.: /home/voce/projeto ou ~/projeto)")
        p = p.resolve()
        if p == Path(p.anchor):
            raise SessionError("a raiz do sistema não pode ser a pasta de uma sessão")
        try:
            home = Path.home().resolve()
        except RuntimeError:
            home = None
        if p == home:
            raise SessionError("a sua pasta pessoal inteira não pode ser a pasta de uma sessão: escolha uma subpasta")
        if p == self.root or self.root in p.parents:
            raise SessionError("a pasta não pode ficar dentro da pasta de sessões")
        if p.exists() and not p.is_dir():
            raise SessionError("o caminho existe e não é uma pasta")
        return p

    def _new_folder(self, title: str) -> Path:
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        base, n = slugify(title), 1
        while True:
            p = self.workspace_root / (base if n == 1 else f"{base}-{n}")
            try:
                p.mkdir()                    # pasta nova de verdade: se já existe, tenta o próximo sufixo
                return p
            except FileExistsError:
                n += 1

    # --- leitura e escrita ------------------------------------------------------------------------------------
    def _read_meta(self, d: Path) -> dict:
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SessionNotFound("sessão não encontrada ou corrompida") from None
        if not isinstance(meta, dict):
            raise SessionNotFound("sessão corrompida")
        meta["id"] = d.name
        return meta

    def _read_history(self, d: Path) -> list:
        try:
            h = json.loads((d / "history.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            raise SessionError("histórico da sessão corrompido") from None
        if not isinstance(h, list):
            raise SessionError("histórico da sessão corrompido")
        return h

    def _write_history(self, sid, history, user_message=None):
        with self._io:
            d = self._existing(sid)
            meta = self._read_meta(d)
            _atomic_write(d / "history.json", history)
            meta["updated"] = _now()
            meta["messages"] = len(history)
            if user_message is not None and not meta.get("title"):
                meta["title"] = auto_title(user_message)
            _atomic_write(d / "meta.json", meta)
            return meta

    def _public(self, meta: dict) -> dict:
        return {**meta, "busy": self.busy(meta["id"])}

    # --- operações --------------------------------------------------------------------------------------------
    def list(self) -> list:
        if not self.root.is_dir():
            return []
        out = []
        for d in self.root.iterdir():
            if d.is_dir() and not d.is_symlink() and ID_RE.fullmatch(d.name):
                try:
                    meta = self._read_meta(d)
                    if "messages" not in meta:
                        meta["messages"] = len(self._read_history(d))
                except SessionError:
                    continue
                out.append(self._public(meta))
        out.sort(key=lambda m: (str(m.get("updated", "")), m["id"]), reverse=True)
        return out

    def create(self, title=None, folder=None, history=None) -> dict:
        title = clean_title(title)
        history = clean_history(history)
        try:
            path = self._new_folder(title) if folder in (None, "") else self.check_folder(folder)
            path.mkdir(parents=True, exist_ok=True)
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise SessionError(f"não consegui criar a pasta: {e}") from None
        while True:
            sid = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
            d = self._dir(sid)
            try:
                d.mkdir()
                break
            except FileExistsError:
                continue
        now = _now()
        meta = {"id": sid, "title": title, "folder": str(path), "created": now, "updated": now, "messages": len(history)}
        _atomic_write(d / "history.json", history)
        _atomic_write(d / "meta.json", meta)
        return self._public(meta)

    def get(self, sid) -> dict:
        with self._io:
            d = self._existing(sid)
            return {"meta": self._public(self._read_meta(d)), "history": self._read_history(d)}

    def folder(self, sid) -> Path:
        """Pasta de trabalho da sessão, revalidada (o meta.json pode ter sido editado à mão). Não cria a pasta."""
        with self._io:
            return self.check_folder(str(self._read_meta(self._existing(sid)).get("folder", "")))

    def rename(self, sid, title) -> dict:
        title = clean_title(title)
        with self._io:
            d = self._existing(sid)
            meta = self._read_meta(d)
            meta["title"] = title
            _atomic_write(d / "meta.json", meta)
            return self._public(meta)

    def _lock(self, sid):
        with self._guard:
            return self._locks.setdefault(sid, threading.Lock())

    def busy(self, sid) -> bool:
        with self._guard:
            lock = self._locks.get(sid)
        return bool(lock and lock.locked())

    def delete(self, sid) -> None:
        d = self._existing(sid)
        lock = self._lock(sid)
        if not lock.acquire(blocking=False):
            raise SessionBusy("há um pedido em andamento nesta sessão")
        try:
            with self._io:
                shutil.rmtree(d)             # só sessions/<id>: a pasta de trabalho fica onde está
        finally:
            with self._guard:
                self._locks.pop(sid, None)
            lock.release()

    def begin_turn(self, sid, message: str) -> Turn:
        """Abre um pedido de chat: trava a sessão (SessionBusy se já houver um), acrescenta e grava a mensagem do
        usuário. Quem chama precisa terminar com Turn.finish, que solta a trava."""
        self._existing(sid)
        lock = self._lock(sid)
        if not lock.acquire(blocking=False):
            raise SessionBusy("já há um pedido em andamento nesta sessão; espere terminar ou pare o anterior")
        try:
            with self._io:
                d = self._existing(sid)      # pode ter sido apagada entre a checagem e a trava
                meta = self._read_meta(d)
                folder = self.check_folder(str(meta.get("folder", "")))   # meta.json pode ter sido editado à mão
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    raise SessionError(f"não consegui criar a pasta da sessão: {e}") from None
                history = self._read_history(d)
                history.append({"role": "user", "content": message})
                self._write_history(sid, history, user_message=message)
            return Turn(self, sid, history, folder, lock)
        except BaseException:
            lock.release()
            raise
