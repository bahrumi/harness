"""Resumo automático, contexto máximo do modelo e importação das conversas do harness antigo."""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import compact as C  # noqa: E402
from harness.agent import build_messages, estimate_stored  # noqa: E402
from harness.server import App, make_server  # noqa: E402
from tests.fake_ollama import FakeOllama  # noqa: E402


def long_history(n, size=3000):
    msgs = [{"role": "user", "content": "construa o projeto grande"}]
    for i in range(n):
        cid = f"c{i}"
        msgs.append({"role": "assistant", "content": f"passo {i}",
                     "tool_calls": [{"id": cid, "function": {"name": "bash", "arguments": {"command": f"echo {i}"}}}]})
        msgs.append({"role": "tool", "tool_name": "bash", "tool_call_id": cid, "content": f"saida {i} " + "x" * size})
    return msgs


def is_summary_request(body):
    return body["messages"][0]["content"].startswith("You compress")


class ChooseCutTests(unittest.TestCase):
    def test_never_starts_on_tool_result(self):
        msgs = long_history(20)
        cut = C.choose_cut(msgs, 0, 3000, estimate_stored)
        self.assertIsNotNone(cut)
        self.assertNotEqual(msgs[cut]["role"], "tool")
        self.assertGreater(cut, 2)

    def test_nothing_to_summarize(self):
        self.assertIsNone(C.choose_cut(long_history(1, 10), 0, 100000, estimate_stored))

    def test_request_fits_budget(self):
        req = C.build_request(long_history(200, 20000), "resumo anterior", 8192, 3.2)
        total = sum(len(m["content"]) for m in req)
        self.assertLess(total, 8192 * 3.2)
        self.assertIn("resumo anterior", req[1]["content"])


class _S:
    def __init__(self, d, messages, summary=None):
        self.dir, self.messages, self.summary = Path(d), messages, summary


class SummaryInContextTests(unittest.TestCase):
    def test_summary_replaces_old_messages(self):
        msgs = long_history(10, 100)
        s = _S("/tmp", msgs, {"text": "RESUMO-XYZ", "upto": 15, "at": 21})
        out = build_messages(s, "SYS", {"num_ctx": 32768}, False)
        joined = json.dumps(out)
        self.assertIn("RESUMO-XYZ", joined)
        self.assertNotIn("passo 1\"", joined)
        self.assertIn("passo 9", joined)
        self.assertEqual(out[1]["role"], "user")


class Base(unittest.TestCase):
    legacy = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.work = root / "work"
        self.work.mkdir()
        self.legacy_dir = root / "old_sessions"
        if self.legacy:
            self.make_legacy()
        self.fake = FakeOllama(context_length=16384)
        self.app = App(root / "data", legacy_dir=self.legacy_dir if self.legacy else None)
        self.app.settings.update({"backend": "ollama", "ollama_url": self.fake.url, "model": "fake:latest", "workdir": str(self.work),
                                  "mode": "auto", "num_ctx": 65536})
        self.server, _ = make_server("127.0.0.1", 0, self.app)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def make_legacy(self):
        d = self.legacy_dir / "20261001-120000-abcdef"
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({
            "id": "20261001-120000-abcdef", "title": "Projeto antigo", "folder": str(self.work),
            "created": "2026-10-01T12:00:00.000000+00:00", "updated": "2026-10-02T12:00:00.000000+00:00", "messages": 0}))
        hist = [{"role": "user", "content": "faça o jogo"}]
        for i in range(40):
            hist.append({"role": "assistant", "content": "",
                         "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": f"f{i}.py"}}}]})
            hist.append({"role": "tool", "tool_name": "read_file", "content": "y" * 4000})
        hist.append({"role": "assistant", "content": "continuando"})
        (d / "history.json").write_text(json.dumps(hist))

    def tearDown(self):
        self.server.shutdown()
        self.fake.close()
        self.app.processes.kill_all()
        self.tmp.cleanup()

    def wait_idle(self, s, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if s.runner is None:
                return
            time.sleep(0.05)
        self.fail("não terminou")


class AutoCompactTests(Base):
    def test_compacts_mid_task_and_clamps_context(self):
        s = self.app.store.create(str(self.work))
        s.messages = long_history(30)  # ~30k tokens estimados; modelo aguenta 16k
        script = [lambda body: {"content": "## Resumo\nFiz 30 passos."} if is_summary_request(body) else {"content": "?"},
                  {"content": "terminei"}]
        self.fake.script = script
        from harness.agent import Runner
        r = Runner(s, self.app.settings, self.app.processes)
        s.runner = r
        r.start({"role": "user", "content": "continue"})
        self.wait_idle(s)
        self.assertIsNotNone(s.summary)
        self.assertIn("Fiz 30 passos", s.summary["text"])
        summary_req, agent_req = self.fake.requests[0], self.fake.requests[1]
        self.assertTrue(is_summary_request(summary_req))
        self.assertEqual(agent_req["options"]["num_ctx"], 16384)  # limitado ao máximo do modelo
        self.assertIn("Fiz 30 passos", json.dumps(agent_req["messages"]))
        self.assertEqual(s.messages[-1]["content"], "terminei")
        self.assertEqual(len(s.messages), 61 + 2)  # histórico completo continua salvo

    def test_compact_button_while_running(self):
        s = self.app.store.create(str(self.work))
        s.messages = long_history(6, 200)  # pequena: não resumiria sozinha
        self.fake.script = [
            {"tool_calls": [("bash", {"command": "sleep 1"})]},
            lambda body: {"content": "RESUMO-MANUAL"} if is_summary_request(body) else {"content": "errado"},
            {"content": "pronto"},
        ]
        import urllib.request
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post(path):
            req = urllib.request.Request(base + path, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=5) as r:
                return json.load(r)
        post_msg = urllib.request.Request(base + f"/api/sessions/{s.id}/message", data=json.dumps({"text": "vai"}).encode(),
                                          method="POST", headers={"Content-Type": "application/json"})
        opener.open(post_msg, timeout=5).read()
        time.sleep(0.4)  # o bash está rodando
        self.assertEqual(post(f"/api/sessions/{s.id}/compact"), {"queued": True})
        self.wait_idle(s)
        self.assertEqual(s.summary["text"], "RESUMO-MANUAL")
        self.assertEqual(s.messages[-1]["content"], "pronto")
        self.assertEqual(s.messages[-1]["content"], "pronto")
        self.assertIn("RESUMO-MANUAL", json.dumps(self.fake.requests[-1]["messages"]))

    def test_disabled(self):
        self.app.settings.update({"auto_compact": False})
        s = self.app.store.create(str(self.work))
        s.messages = long_history(30)
        self.fake.script = [{"content": "ok"}]
        from harness.agent import Runner
        r = Runner(s, self.app.settings, self.app.processes)
        s.runner = r
        r.start({"role": "user", "content": "continue"})
        self.wait_idle(s)
        self.assertIsNone(s.summary)
        self.assertFalse(is_summary_request(self.fake.requests[0]))


class LegacyImportTests(Base):
    legacy = True

    def test_import_and_compact_on_start(self):
        self.assertEqual(self.app.imported, ["20261001-120000-abcdef"])
        s = self.app.store.get("20261001-120000-abcdef")
        self.assertEqual(s.title, "Projeto antigo")
        self.assertEqual(s.workdir, str(self.work))
        self.assertEqual(len(s.messages), 82)
        call_id = s.messages[1]["tool_calls"][0]["id"]
        self.assertEqual(s.messages[2]["tool_call_id"], call_id)  # resultado ligado à chamada
        self.assertTrue((self.legacy_dir / "20261001-120000-abcdef" / "history.json").exists())  # original intacto

        self.fake.script = [{"content": "Resumo do jogo"}]
        self.app.compact_on_start(wait=True)
        self.assertEqual(s.summary["text"], "Resumo do jogo")
        self.assertTrue(s.usage["estimated"])
        self.assertLess(s.usage["context"], 16384 * 0.75)  # a barrinha reflete o contexto já compactado
        self.assertTrue(is_summary_request(self.fake.requests[0]))
        self.assertIsNone(s.runner)

        # reiniciar não importa de novo nem perde o resumo
        app2 = App(Path(self.tmp.name) / "data", legacy_dir=self.legacy_dir)
        self.assertEqual(app2.imported, [])
        self.assertEqual(app2.store.get("20261001-120000-abcdef").summary["text"], "Resumo do jogo")

    def test_small_conversation_not_compacted_on_start(self):
        small = self.app.store.create(str(self.work))
        small.messages = [{"role": "user", "content": "oi"}, {"role": "assistant", "content": "olá"}]
        small.save()
        before = small.updated
        self.fake.script = [{"content": "Resumo do jogo"}]
        self.app.compact_on_start(wait=True)
        self.assertIsNone(small.summary)
        self.assertEqual(small.updated, before)
        self.assertEqual(len([r for r in self.fake.requests if is_summary_request(r)]), 1)  # só a grande


if __name__ == "__main__":
    unittest.main()
