"""Testes: python -m unittest discover -s tests"""
import base64
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import tools as T  # noqa: E402
from harness.agent import build_messages, parse_text_tool_calls  # noqa: E402
from harness.server import App, make_server  # noqa: E402
from tests.fake_ollama import FakeOllama  # noqa: E402

PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def ctx_for(workdir, session_dir=None, vision=True):
    return T.ToolContext(workdir=Path(workdir), session_dir=Path(session_dir or workdir) / ".sess",
                         settings={"command_timeout": 20, "internet": False, "max_image_side": 1568},
                         vision=vision, stop_event=threading.Event(), processes=T.ProcessRegistry())


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ctx = ctx_for(self.dir)

    def tearDown(self):
        self.ctx.processes.kill_all()
        self.tmp.cleanup()

    def test_write_read_edit(self):
        r = T.t_write_file(self.ctx, {"path": "a/b.py", "content": "x = 1\ny = 2\n"})
        self.assertIn("criado", r.text)
        self.assertIn("+x = 1", r.diff)
        r = T.t_read_file(self.ctx, {"path": "a/b.py"})
        self.assertIn("     1\tx = 1", r.text)
        r = T.t_edit_file(self.ctx, {"path": "a/b.py", "old_string": "y = 2", "new_string": "y = 3"})
        self.assertEqual((self.dir / "a/b.py").read_text(), "x = 1\ny = 3\n")
        self.assertIn("-y = 2", r.diff)

    def test_edit_errors(self):
        (self.dir / "f.txt").write_text("a\na\n")
        with self.assertRaises(T.ToolError):
            T.t_edit_file(self.ctx, {"path": "f.txt", "old_string": "a", "new_string": "b"})
        with self.assertRaises(T.ToolError):
            T.t_edit_file(self.ctx, {"path": "f.txt", "old_string": "zzz", "new_string": "b"})
        T.t_edit_file(self.ctx, {"path": "f.txt", "old_string": "a", "new_string": "b", "replace_all": True})
        self.assertEqual((self.dir / "f.txt").read_text(), "b\nb\n")

    def test_edit_crlf(self):
        (self.dir / "w.txt").write_bytes(b"one\r\ntwo\r\n")
        T.t_edit_file(self.ctx, {"path": "w.txt", "old_string": "one\ntwo", "new_string": "1\n2"})
        self.assertEqual((self.dir / "w.txt").read_bytes(), b"1\r\n2\r\n")

    def test_bash_and_timeout(self):
        r = T.t_bash(self.ctx, {"command": "echo hello && exit 3"})
        self.assertIn("hello", r.text)
        self.assertIn("código de saída: 3", r.text)
        self.assertTrue(r.error)
        r = T.t_bash(self.ctx, {"command": "sleep 5", "timeout": 1})
        self.assertIn("interrompido", r.text)

    def test_ansi_stripped(self):
        r = T.t_bash(self.ctx, {"command": "printf '\\033[31mvermelho\\033[0m ok\\n'"})
        self.assertIn("vermelho ok", r.text)
        self.assertNotIn("\x1b", r.text)

    def test_command_leaving_child_running(self):
        import io
        import contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            t0 = time.time()
            r = T.t_bash(self.ctx, {"command": "(sleep 4; echo tarde) & echo pronto"})
            self.assertLess(time.time() - t0, 3.5)
            self.assertIn("pronto", r.text)
            self.assertIn("segundo plano", r.text)
            time.sleep(3)  # o filho escreve depois que o comando voltou: não pode dar erro
        self.assertNotIn("closed file", err.getvalue())

    def test_background_process(self):
        r = T.t_bash(self.ctx, {"command": "echo started; sleep 30", "background": True})
        key = r.text.split("id=")[1].split()[0]
        self.assertIn("started", r.text)
        self.assertIn("rodando", T.t_process_list(self.ctx, {}).text)
        T.t_process_kill(self.ctx, {"id": key})
        self.assertIn("terminou", T.t_process_output(self.ctx, {"id": key}).text)

    def test_grep_glob_list(self):
        (self.dir / "src").mkdir()
        (self.dir / "src/main.py").write_text("def hello():\n    return 42\n")
        (self.dir / "node_modules").mkdir()
        (self.dir / "node_modules/x.py").write_text("def hello(): pass\n")
        self.assertIn("src/main.py:1:def hello", T.t_grep(self.ctx, {"pattern": "def hello"}).text)
        self.assertNotIn("node_modules", T.t_grep(self.ctx, {"pattern": "def hello"}).text)
        self.assertIn("src/main.py", T.t_glob(self.ctx, {"pattern": "**/*.py"}).text)
        self.assertNotIn("x.py", T.t_glob(self.ctx, {"pattern": "**/*.py"}).text)
        self.assertIn("main.py", T.t_list_dir(self.ctx, {}).text)

    def test_view_image(self):
        (self.dir / "p.png").write_bytes(PNG_1PX)
        r = T.t_read_file(self.ctx, {"path": "p.png"})
        self.assertEqual(len(r.images), 1)
        self.assertTrue(Path(r.images[0]).exists())
        with self.assertRaises(T.ToolError):
            T.t_view_image(ctx_for(self.dir, vision=False), {"path": "p.png"})

    def test_internet_off(self):
        with self.assertRaises(T.ToolError):
            T.t_web_fetch(self.ctx, {"url": "https://example.com"})

    def test_permissions(self):
        bash, edit, read = T.TOOLS_BY_NAME["bash"], T.TOOLS_BY_NAME["edit_file"], T.TOOLS_BY_NAME["read_file"]
        wd = self.dir
        self.assertIsNone(T.needs_approval(read, {"path": "x"}, "ask", wd, set()))
        self.assertEqual(T.needs_approval(bash, {"command": "ls"}, "ask", wd, set()), "ask")
        self.assertEqual(T.needs_approval(bash, {"command": "ls"}, "edits", wd, set()), "ask")
        self.assertIsNone(T.needs_approval(bash, {"command": "ls"}, "auto", wd, set()))
        self.assertEqual(T.needs_approval(bash, {"command": "rm -rf /"}, "auto", wd, set()), "ask")
        self.assertEqual(T.needs_approval(bash, {"command": "sudo apt install x"}, "auto", wd, {"bash"}), "ask")
        self.assertIsNone(T.needs_approval(bash, {"command": "ls"}, "ask", wd, {"bash"}))
        self.assertIsNone(T.needs_approval(edit, {"path": "a.py"}, "edits", wd, set()))
        self.assertEqual(T.needs_approval(edit, {"path": "/etc/passwd"}, "edits", wd, set()), "ask")
        self.assertEqual(T.needs_approval(edit, {"path": "a.py"}, "readonly", wd, set()), "deny")
        names = {t.name for t in T.available_tools(False, False, "readonly")}
        self.assertNotIn("bash", names)
        self.assertNotIn("screenshot", names)
        self.assertNotIn("web_fetch", names)


class ParsingTests(unittest.TestCase):
    def test_text_tool_calls(self):
        calls, rest = parse_text_tool_calls('ok <tool_call>{"name": "bash", "arguments": {"command": "ls"}}</tool_call>', {"bash"})
        self.assertEqual(calls[0]["function"], {"name": "bash", "arguments": {"command": "ls"}})
        self.assertEqual(rest, "ok")
        xml = "<tool_call>\n<function=read_file>\n<parameter=path>\na.py\n</parameter>\n<parameter=limit>\n10\n</parameter>\n</function>\n</tool_call>"
        calls, rest = parse_text_tool_calls(xml, {"read_file"})
        self.assertEqual(calls[0]["function"]["arguments"], {"path": "a.py", "limit": 10})
        self.assertEqual(rest, "")


class _FakeSession:
    def __init__(self, d, messages):
        self.dir = Path(d)
        self.messages = messages


class ContextTests(unittest.TestCase):
    def test_trimming_and_images(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "i.png").write_bytes(PNG_1PX)
            msgs = []
            for i in range(30):
                msgs += [{"role": "user", "content": f"pedido {i}"},
                         {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "bash", "arguments": {}}}]},
                         {"role": "tool", "tool_name": "bash", "tool_call_id": "c", "content": "x" * 5000, "_images": ["i.png"]},
                         {"role": "assistant", "content": "feito"}]
            out = build_messages(_FakeSession(d, msgs), "SYS", {"num_ctx": 16384, "keep_images": 2}, True)
            self.assertEqual(out[0]["role"], "system")
            self.assertIn("trimmed", out[1]["content"])
            self.assertEqual(out[-1]["content"], "feito")
            self.assertIn("pedido 29", [m["content"] for m in out])
            self.assertLessEqual(sum(len(m.get("images", [])) for m in out), 2)
            # a imagem da ferramenta vem numa mensagem de usuário logo depois dos resultados
            idx = [i for i, m in enumerate(out) if m.get("images")]
            self.assertTrue(idx and out[idx[-1] - 1]["role"] == "tool")


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "work"
        self.work.mkdir()
        self.fake = FakeOllama()
        self.app = App(Path(self.tmp.name) / "data", legacy_dir=None)
        self.app.settings.update({"backend": "ollama", "ollama_url": self.fake.url, "model": "fake:latest", "workdir": str(self.work)})
        self.server, _ = make_server("127.0.0.1", 0, self.app)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.fake.close()
        self.app.processes.kill_all()
        self.tmp.cleanup()

    def call(self, path, body=None, method=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     method=method or ("POST" if body is not None else "GET"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            return json.load(r)

    def wait_idle(self, sid, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            s = self.app.store.get(sid)
            if s.runner is None and not s.live["running"]:
                return s
            time.sleep(0.05)
        self.fail("o agente não terminou")

    def test_full_loop_auto(self):
        self.app.settings.update({"mode": "auto"})
        self.fake.script = [
            {"thinking": "vou criar", "tool_calls": [("write_file", {"path": "hello.py", "content": "print('oi')\n"})]},
            {"tool_calls": [("bash", {"command": "python3 hello.py"})]},
            {"content": "Pronto: **hello.py** imprime `oi`."},
        ]
        state = self.call("/api/state")
        self.assertEqual(state["models"][0]["name"], "fake:latest")
        sid = self.call("/api/sessions", {})["id"]
        self.call(f"/api/sessions/{sid}/message", {"text": "crie hello.py", "images": [
            "data:image/png;base64," + base64.b64encode(PNG_1PX).decode()]})
        s = self.wait_idle(sid)
        roles = [m["role"] for m in s.messages]
        self.assertEqual(roles, ["user", "assistant", "tool", "assistant", "tool", "assistant"])
        self.assertEqual((self.work / "hello.py").read_text(), "print('oi')\n")
        self.assertIn("oi", s.messages[4]["content"])
        self.assertEqual(s.messages[1]["_thinking"], "vou criar")
        self.assertEqual(s.title, "crie hello.py")
        first = self.fake.requests[0]
        self.assertEqual(first["messages"][0]["role"], "system")
        self.assertTrue(first["messages"][1]["images"])  # imagem do usuário foi enviada
        self.assertTrue(first["think"])
        self.assertEqual(first["options"]["num_ctx"], 32768)
        self.assertIn("bash", [t["function"]["name"] for t in first["tools"]])
        last = self.fake.requests[-1]["messages"]
        self.assertEqual(last[-1]["role"], "tool")
        self.assertEqual(last[-1]["tool_name"], "bash")
        # persistiu em disco
        saved = json.loads((self.app.store.root / sid / "session.json").read_text())
        self.assertEqual(len(saved["messages"]), 6)
        # arquivo de imagem servido
        img = s.messages[0]["_images"][0]
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{self.base}/api/sessions/{sid}/files/{img}") as r:
            self.assertEqual(r.read()[:4], b"\x89PNG")

    def test_approval_deny_and_allow(self):
        self.app.settings.update({"mode": "ask"})
        self.fake.script = [
            {"tool_calls": [("bash", {"command": "echo NEGADO > x.txt"})]},
            {"tool_calls": [("bash", {"command": "echo ok > y.txt"})]},
            {"content": "feito"},
        ]
        sid = self.call("/api/sessions", {})["id"]
        s = self.app.store.get(sid)
        self.call(f"/api/sessions/{sid}/message", {"text": "rode"})
        for decision in ("deny", "allow"):
            end = time.time() + 10
            while not s.live["approvals"] and time.time() < end:
                time.sleep(0.05)
            ap = next(iter(s.live["approvals"].values()))
            self.call(f"/api/sessions/{sid}/approve", {"approval_id": ap["approval_id"], "decision": decision,
                                                       "feedback": "não quero" if decision == "deny" else ""})
            end = time.time() + 10
            while ap["approval_id"] in s.live["approvals"] and time.time() < end:
                time.sleep(0.05)
        self.wait_idle(sid)
        self.assertFalse((self.work / "x.txt").exists())
        self.assertTrue((self.work / "y.txt").exists())
        denied = [m for m in s.messages if m["role"] == "tool"][0]
        self.assertIn("NEGOU", denied["content"])
        self.assertIn("não quero", denied["content"])

    def test_stop(self):
        self.app.settings.update({"mode": "auto"})
        self.fake.script = [{"tool_calls": [("bash", {"command": "sleep 30"})]}]
        sid = self.call("/api/sessions", {})["id"]
        self.call(f"/api/sessions/{sid}/message", {"text": "durma"})
        s = self.app.store.get(sid)
        end = time.time() + 10
        while "c" not in "".join(m["role"] for m in s.messages) and len(s.messages) < 2 and time.time() < end:
            time.sleep(0.05)
        time.sleep(0.5)
        t0 = time.time()
        self.call(f"/api/sessions/{sid}/stop", {})
        self.wait_idle(sid, 10)
        self.assertLess(time.time() - t0, 8)
        self.assertIn("interrompido", s.messages[-1]["content"])

    def test_sse_snapshot(self):
        sid = self.call("/api/sessions", {})["id"]
        req = urllib.request.Request(f"{self.base}/api/sessions/{sid}/events")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5) as r:
            line = r.readline()
        ev = json.loads(line[len(b"data: "):])
        self.assertEqual(ev["type"], "snapshot")
        self.assertEqual(ev["session"]["id"], sid)

    def test_rejects_foreign_origin(self):
        req = urllib.request.Request(self.base + "/api/sessions", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "Origin": "https://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
