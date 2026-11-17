"""Foco no objetivo (lembretes, verificação, resumo final, pedido fixado) e correções de bugs."""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import focus as F  # noqa: E402
from harness import tools as T  # noqa: E402
from harness.agent import Runner, build_messages  # noqa: E402
from harness.config import Settings  # noqa: E402
from harness.server import App, _hostname  # noqa: E402
from tests.fake_ollama import FakeOllama  # noqa: E402


class ProgressTests(unittest.TestCase):
    def test_error_streak(self):
        p = F.Progress(100)
        for _ in range(3):
            p.record("read_file", "read", {"path": "x"}, True)
        key, text = p.reminder(2, "conserte o login", [])
        self.assertEqual(key, "errors")
        self.assertIn("conserte o login", text)
        self.assertIsNone(p.reminder(3, "g", []))  # zerou depois de avisar

    def test_idle_and_progress(self):
        p = F.Progress(100)
        for _ in range(F.IDLE_STEPS):
            p.record("grep", "read", {"pattern": "x"}, False)
            p.end_step()
        self.assertEqual(p.reminder(12, "g", [])[0], "idle")
        p.record("edit_file", "edit", {"path": "a.py"}, False)
        p.end_step()
        self.assertEqual(p.idle_steps, 0)

    def test_completed_todo_is_progress(self):
        p = F.Progress(100)
        p.record("todo_write", "read", {}, False, [{"content": "a", "status": "completed"}])
        p.end_step()
        self.assertEqual(p.idle_steps, 0)

    def test_budget_once(self):
        p = F.Progress(20)
        self.assertIsNone(p.reminder(10, "g", []))
        self.assertEqual(p.reminder(18, "g", [])[0], "budget")
        self.assertIsNone(p.reminder(19, "g", []))

    def test_verification(self):
        p = F.Progress(100)
        p.record("write_file", "edit", {"path": "notes.md"}, False)
        self.assertFalse(p.needs_verification())  # texto não precisa de teste
        p.record("edit_file", "edit", {"path": "src/app.py"}, False)
        self.assertTrue(p.needs_verification())
        p.record("bash", "exec", {"command": "pytest"}, True)  # falhar também conta como verificado
        self.assertFalse(p.needs_verification())

    def test_goal_text_skips_harness_notes(self):
        msgs = [{"role": "user", "content": "crie um jogo da velha"},
                {"role": "assistant", "content": "ok"},
                {"role": "user", "content": "[harness] continue", "_auto": "x"}]
        self.assertEqual(F.goal_text(msgs), "crie um jogo da velha")


class PinnedGoalTests(unittest.TestCase):
    def test_goal_survives_trimming(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        class S:  # sessão mínima
            dir = Path(tmp.name)
            summary = None
            messages = [{"role": "user", "content": "OBJETIVO: migrar o banco para SQLite"}]

        for i in range(40):
            S.messages += [
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c{i}", "function": {"name": "bash", "arguments": {"command": "ls"}}}]},
                {"role": "tool", "tool_call_id": f"c{i}", "tool_name": "bash", "content": "x" * 3000},
                {"role": "user", "content": "[harness] continue", "_auto": "x"},
            ]
        msgs = build_messages(S, "sys", {"num_ctx": 8192}, vision=False)
        self.assertNotIn("OBJETIVO", msgs[1]["content"].split("kept by the harness")[0])  # a original saiu...
        self.assertIn("OBJETIVO: migrar o banco para SQLite", msgs[1]["content"])  # ...mas o pedido foi fixado
        self.assertEqual(msgs[2], {"role": "assistant", "content": "Understood."})


class LoopFocusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "w"
        self.work.mkdir()
        self.fake = FakeOllama()
        self.app = App(Path(self.tmp.name) / "data", legacy_dir=None)
        self.app.settings.update({"backend": "ollama", "ollama_url": self.fake.url, "model": "fake:latest", "workdir": str(self.work),
                                  "mode": "auto"})

    def tearDown(self):
        self.app.processes.kill_all()
        self.fake.close()
        self.tmp.cleanup()

    def run_agent(self, script, text="faça"):
        self.fake.script = list(script)
        s = self.app.store.create(str(self.work))
        r = Runner(s, self.app.settings, self.app.processes)
        s.runner = r
        r.start({"role": "user", "content": text})
        end = time.time() + 20
        while s.runner is not None and time.time() < end:
            time.sleep(0.05)
        return s

    def autos(self, s):
        return [m["_auto"] for m in s.messages if m.get("_auto")]

    def test_verify_before_done(self):
        s = self.run_agent([
            {"tool_calls": [("write_file", {"path": "a.py", "content": "print(1)\n"})]},
            {"content": "Pronto."},
            {"tool_calls": [("bash", {"command": "python3 a.py"})]},
            {"content": "Pronto, testado."},
        ])
        self.assertEqual(self.autos(s), [F.LABELS["verify"]])
        self.assertEqual(s.messages[-1]["content"], "Pronto, testado.")

    def test_verify_only_once(self):
        s = self.run_agent([
            {"tool_calls": [("write_file", {"path": "a.py", "content": "print(1)\n"})]},
            {"content": "Pronto."},
            {"content": "Não dá para testar aqui."},
        ])
        self.assertEqual(self.autos(s), [F.LABELS["verify"]])
        self.assertEqual(len(self.fake.requests), 3)

    def test_error_reminder(self):
        missing = ("read_file", {"path": "nao_existe.txt"})
        s = self.run_agent([{"tool_calls": [missing]}, {"tool_calls": [("read_file", {"path": "b.txt"})]},
                            {"tool_calls": [("read_file", {"path": "c.txt"})]}, {"content": "Os arquivos não existem."}],
                           text="leia os arquivos")
        self.assertIn(F.LABELS["errors"], self.autos(s))
        note = next(m for m in s.messages if m.get("_auto") == F.LABELS["errors"])
        self.assertIn("leia os arquivos", note["content"])

    def test_final_answer_at_step_limit(self):
        self.app.settings.update({"max_steps": 2})
        s = self.run_agent([{"tool_calls": [("list_dir", {})]}, {"tool_calls": [("glob", {"pattern": "*"})]},
                            {"content": "Resumo: listei a pasta; nada mais foi feito."}])
        last = self.fake.requests[-1]
        self.assertNotIn("tools", last)  # a última chamada vai sem ferramentas
        self.assertEqual(s.messages[-1]["content"], "Resumo: listei a pasta; nada mais foi feito.")

    def test_mode_change_mid_task_updates_tools(self):
        self.app.settings.update({"mode": "readonly"})

        def switch(body):
            self.app.settings.update({"mode": "auto"})
            return {"tool_calls": [("list_dir", {})]}

        self.run_agent([switch, {"content": "ok"}])
        first = {t["function"]["name"] for t in self.fake.requests[0]["tools"]}
        second = {t["function"]["name"] for t in self.fake.requests[1]["tools"]}
        self.assertNotIn("bash", first)
        self.assertIn("bash", second)


class BugFixTests(unittest.TestCase):
    def test_unread_body_does_not_break_next_request(self):
        """Rotas que ignoram o corpo (Instalar, Parar) deixavam o corpo na conexão e o pedido seguinte dava 501."""
        import http.client
        import threading
        from harness.server import make_server
        with tempfile.TemporaryDirectory() as d:
            server, _ = make_server("127.0.0.1", 0, App(Path(d) / "data", legacy_dir=None))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
                for path in ("/api/local/stop", "/api/local/cancel", "/api/local/stop"):
                    c.request("POST", path, body="{}", headers={"Content-Type": "application/json"})
                    r = c.getresponse()
                    r.read()
                    self.assertEqual(r.status, 200, path)
            finally:
                server.shutdown()
                server.server_close()

    def test_readonly_allows_internet(self):
        tool = T.TOOLS_BY_NAME["web_fetch"]
        self.assertIsNone(T.needs_approval(tool, {"url": "https://x"}, "readonly", "/tmp", set()))
        self.assertEqual(T.needs_approval(T.TOOLS_BY_NAME["bash"], {"command": "ls"}, "readonly", "/tmp", set()), "deny")

    def test_ipv6_host(self):
        self.assertEqual(_hostname("[::1]:8765"), "::1")
        self.assertEqual(_hostname("localhost:8765"), "localhost")
        self.assertEqual(_hostname("evil.com"), "evil.com")

    def test_settings_bool_strings(self):
        with tempfile.TemporaryDirectory() as d:
            st = Settings(Path(d) / "s.json")
            self.assertFalse(st.update({"think": "false"})["think"])
            self.assertTrue(st.update({"think": "true"})["think"])

    def test_deleted_session_not_recreated(self):
        with tempfile.TemporaryDirectory() as d:
            app = App(Path(d) / "data", legacy_dir=None)
            s = app.store.create(d)
            app.store.delete(s.id)
            s.save()  # um runner terminando depois da exclusão
            self.assertFalse(s.dir.exists())

    def test_processes_are_per_session(self):
        reg = T.ProcessRegistry()
        with tempfile.TemporaryDirectory() as d:
            key = reg.start("echo oi", Path(d), Path(d) / "logs", owner="A")
            try:
                self.assertEqual(reg.keys("A"), [key])
                self.assertEqual(reg.keys("B"), [])
                with self.assertRaises(T.ToolError):
                    reg.output(key, owner="B")
            finally:
                reg.kill_all()

    def test_read_past_end(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("1\n2\n")
            ctx = T.ToolContext(workdir=Path(d), session_dir=Path(d), settings={}, vision=False, stop_event=None)
            with self.assertRaises(T.ToolError):
                T.t_read_file(ctx, {"path": "a.txt", "offset": 10})


if __name__ == "__main__":
    unittest.main()
