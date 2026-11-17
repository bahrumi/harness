"""Sessões de conversa: histórico em disco + eventos ao vivo para a interface (SSE)."""
import base64
import json
import queue
import shutil
import threading
import time
import uuid
from pathlib import Path


class Session:
    def __init__(self, store, data):
        self.store = store
        self.id = data["id"]
        self.title = data.get("title", "Nova conversa")
        self.workdir = data.get("workdir")
        self.created = data.get("created", time.time())
        self.updated = data.get("updated", self.created)
        self.messages = data.get("messages", [])
        self.todos = data.get("todos", [])
        self.always_allowed = set(data.get("always_allowed", []))
        self.usage = data.get("usage", {})
        self.summary = data.get("summary")  # {"text", "upto", "at", "ts"}: resumo da parte antiga
        self.lock = threading.RLock()
        self._subs = []
        # estado ao vivo (não persiste): o que está acontecendo agora
        self.live = {"running": False, "partial": None, "outputs": {}, "approvals": {}, "status": ""}
        self.runner = None
        self.deleted = False  # apagada: um runner que ainda termina não pode recriar a pasta

    @property
    def dir(self):
        return self.store.root / self.id

    def to_dict(self, full=True):
        d = {"id": self.id, "title": self.title, "workdir": self.workdir, "created": self.created,
             "updated": self.updated, "running": self.live["running"]}
        if full:
            d.update(messages=self.messages, todos=self.todos, always_allowed=sorted(self.always_allowed),
                     usage=self.usage, summary=self.summary)
        return d

    def save(self):
        with self.lock:
            if self.deleted:
                return
            self.updated = time.time()
            data = self.to_dict()
            data.pop("running", None)
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "session.json.tmp"
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.dir / "session.json")

    def save_keep_time(self):
        with self.lock:
            if self.deleted:
                return
            data = self.to_dict()
            data.pop("running", None)
            (self.dir / "session.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # ---------- eventos
    def subscribe(self):
        """Devolve (fila, snapshot) de forma atômica: nenhum evento se perde entre os dois."""
        q = queue.Queue()
        with self.lock:
            self._subs.append(q)
            snap = json.loads(json.dumps({"session": self.to_dict(), "live": self.live}))
        return q, snap

    def unsubscribe(self, q):
        with self.lock:
            if q in self._subs:
                self._subs.remove(q)

    def emit(self, type_, **data):
        with self.lock:
            self._apply_live(type_, data)
            event = dict(data, type=type_)
            for q in self._subs:
                q.put(event)

    def _apply_live(self, t, d):
        live = self.live
        if t == "status":
            live["running"] = d.get("running", live["running"])
            live["status"] = d.get("text", "")
        elif t == "assistant_start":
            live["partial"] = {"content": "", "thinking": ""}
        elif t == "delta":
            p = live["partial"] or {"content": "", "thinking": ""}
            p[d["field"]] = p.get(d["field"], "") + d["text"]
            live["partial"] = p
        elif t == "message":
            if d["message"].get("role") == "assistant":
                live["partial"] = None
        elif t == "tool_output":
            live["outputs"][d["call_id"]] = (live["outputs"].get(d["call_id"], "") + d["text"])[-20000:]
        elif t == "approval":
            live["approvals"][d["approval_id"]] = d
        elif t == "approval_resolved":
            live["approvals"].pop(d["approval_id"], None)
        elif t == "done":
            live.update(running=False, partial=None, outputs={}, approvals={}, status="")


class SessionStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._sessions = {}
        self._lock = threading.Lock()
        for f in self.root.glob("*/session.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                self._sessions[data["id"]] = Session(self, data)
            except (OSError, ValueError, KeyError):
                continue

    def import_legacy(self, legacy_root):
        """Importa as conversas do harness antigo (sessions/<id>/meta.json + history.json).
        Não altera nem apaga nada do original; conversas já importadas são puladas."""
        legacy_root = Path(legacy_root)
        if not legacy_root.is_dir() or legacy_root.resolve() == self.root.resolve():
            return []
        imported = []
        for meta_path in sorted(legacy_root.glob("*/meta.json")):
            hist_path = meta_path.parent / "history.json"
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                history = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.is_file() else []
            except (OSError, ValueError):
                continue
            sid = str(meta.get("id") or meta_path.parent.name)
            if not sid.replace("-", "").isalnum() or self.get(sid) or (self.root / sid).exists():
                continue
            s = Session(self, {"id": sid, "title": meta.get("title") or "Conversa importada",
                               "workdir": meta.get("folder") or meta.get("workdir"),
                               "created": _ts(meta.get("created")), "updated": _ts(meta.get("updated"))})
            s.messages = _convert_legacy(history, s.dir)
            s.dir.mkdir(parents=True, exist_ok=True)
            updated = s.updated
            s.save()
            s.updated = updated  # mantém a data original na listagem
            s.save_keep_time()
            with self._lock:
                self._sessions[sid] = s
            imported.append(sid)
        return imported

    def create(self, workdir):
        sid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        s = Session(self, {"id": sid, "workdir": workdir})
        with self._lock:
            self._sessions[sid] = s
        s.save()
        return s

    def get(self, sid):
        with self._lock:
            return self._sessions.get(sid)

    def list(self):
        with self._lock:
            items = list(self._sessions.values())
        return sorted((s.to_dict(full=False) for s in items), key=lambda d: d["updated"], reverse=True)

    def delete(self, sid):
        with self._lock:
            s = self._sessions.pop(sid, None)
        if s:
            with s.lock:
                s.deleted = True
                runner = s.runner
            if runner:
                runner.stop()
            shutil.rmtree(s.dir, ignore_errors=True)
        return s is not None


def _ts(value):
    """ISO 8601 (formato antigo) ou número -> timestamp."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        from datetime import datetime
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return time.time()


def _convert_legacy(history, session_dir):
    """Mensagens no formato do /api/chat -> formato do harness (ids ligando chamadas e resultados, imagens em arquivo)."""
    out, pending = [], []
    for n, m in enumerate(history):
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "tool"):
            continue
        msg = {"role": m["role"], "content": m.get("content") if isinstance(m.get("content"), str) else ""}
        imgs = []
        for k, b64 in enumerate(m.get("images") or []):
            try:
                raw = base64.b64decode(b64)
            except (ValueError, TypeError):
                continue
            rel = f"images/legacy_{n}_{k}.png"
            (session_dir / "images").mkdir(parents=True, exist_ok=True)
            (session_dir / rel).write_bytes(raw)
            imgs.append(rel)
        if m["role"] == "assistant" and m.get("tool_calls"):
            calls = []
            for c in m["tool_calls"]:
                if not isinstance(c, dict):
                    continue
                fn = c.get("function") or {}
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {"_raw": args}
                calls.append({"id": c.get("id") or "call_" + uuid.uuid4().hex[:10],
                              "function": {"name": fn.get("name", ""), "arguments": args}})
            msg["tool_calls"] = calls
            pending = [(c["id"], c["function"]["name"]) for c in calls]
        elif m["role"] == "tool":
            name = m.get("tool_name") or ""
            idx = next((i for i, (_, nm) in enumerate(pending) if nm == name), 0 if pending else None)
            if idx is not None:
                cid, pname = pending.pop(idx)
                msg["tool_call_id"] = cid
                name = name or pname
            msg["tool_name"] = name
        if imgs:
            msg["_images"] = imgs
        out.append(msg)
    return out
