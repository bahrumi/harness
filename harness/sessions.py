"""Sessões de conversa: histórico em disco + eventos ao vivo para a interface (SSE)."""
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
        self.lock = threading.RLock()
        self._subs = []
        # estado ao vivo (não persiste): o que está acontecendo agora
        self.live = {"running": False, "partial": None, "outputs": {}, "approvals": {}, "status": ""}
        self.runner = None

    @property
    def dir(self):
        return self.store.root / self.id

    def to_dict(self, full=True):
        d = {"id": self.id, "title": self.title, "workdir": self.workdir, "created": self.created,
             "updated": self.updated, "running": self.live["running"]}
        if full:
            d.update(messages=self.messages, todos=self.todos, always_allowed=sorted(self.always_allowed),
                     usage=self.usage)
        return d

    def save(self):
        with self.lock:
            self.updated = time.time()
            data = self.to_dict()
            data.pop("running", None)
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / "session.json.tmp"
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.dir / "session.json")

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
            if s.runner:
                s.runner.stop()
            shutil.rmtree(s.dir, ignore_errors=True)
        return s is not None
