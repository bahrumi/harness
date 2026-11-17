"""Continuação automática quando o modelo para no meio da tarefa."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.agent import Runner, continue_reason  # noqa: E402
from harness.server import App  # noqa: E402
from tests.fake_ollama import FakeOllama  # noqa: E402


class ReasonTests(unittest.TestCase):
    def test_reasons(self):
        self.assertEqual(continue_reason({"content": ""}, []), "empty")
        self.assertEqual(continue_reason({"content": "Agora vou criar o arquivo main.py."}, []), "intent")
        self.assertEqual(continue_reason({"content": "Next, I'll run the tests."}, []), "intent")
        self.assertIsNone(continue_reason({"content": "Quer que eu crie o arquivo?"}, []))
        self.assertIsNone(continue_reason({"content": "Pronto: o site está funcionando e os testes passam."}, []))
        self.assertEqual(continue_reason({"content": "Fiz a parte 1."}, [{"content": "parte 2", "status": "pending"}]), "todos")
        self.assertIsNone(continue_reason({"content": "Tudo feito."}, [{"content": "x", "status": "completed"}]))
        self.assertEqual(continue_reason({"content": "abc", "_cut": "length"}, []), "length")


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "w"
        self.work.mkdir()
        self.fake = FakeOllama()
        self.app = App(Path(self.tmp.name) / "data", legacy_dir=None)
        self.app.settings.update({"backend": "ollama", "ollama_url": self.fake.url, "model": "fake:latest", "workdir": str(self.work), "mode": "auto"})

    def tearDown(self):
        self.fake.close()
        self.tmp.cleanup()

    def run_agent(self, script, text="faça"):
        self.fake.script = script
        s = self.app.store.create(str(self.work))
        r = Runner(s, self.app.settings, self.app.processes)
        s.runner = r
        r.start({"role": "user", "content": text})
        end = time.time() + 15
        while s.runner is not None and time.time() < end:
            time.sleep(0.05)
        return s

    def autos(self, s):
        return [m["_auto"] for m in s.messages if m.get("_auto")]

    def test_intent_then_tool(self):
        s = self.run_agent([
            {"content": "Agora vou criar o arquivo a.txt."},
            {"tool_calls": [("write_file", {"path": "a.txt", "content": "oi"})]},
            {"content": "Pronto, criei a.txt."},
        ])
        self.assertTrue((self.work / "a.txt").exists())
        self.assertEqual(len(self.autos(s)), 1)
        self.assertEqual(s.messages[-1]["content"], "Pronto, criei a.txt.")
        # o modelo recebeu o empurrão como mensagem do usuário
        self.assertTrue(self.fake.requests[1]["messages"][-1]["content"].startswith("[harness]"))

    def test_cut_and_connection_drop(self):
        s = self.run_agent([
            {"content": "Escrevendo um texto enor", "done_reason": "length"},
            {"content": "me", "no_done": True},
            {"content": "Concluído."},
        ])
        self.assertEqual(len(self.autos(s)), 2)
        self.assertIn("cortada", self.autos(s)[0])
        self.assertIn("conexão", self.autos(s)[1])
        self.assertEqual(s.messages[-1]["content"], "Concluído.")

    def test_tool_call_inside_thinking(self):
        s = self.run_agent([
            {"thinking": 'preciso listar <tool_call>{"name": "list_dir", "arguments": {}}</tool_call>'},
            {"content": "A pasta está vazia."},
        ])
        self.assertEqual(s.messages[1]["tool_calls"][0]["function"]["name"], "list_dir")
        self.assertEqual(self.autos(s), [])

    def test_limit_and_question(self):
        s = self.run_agent([{"content": ""}] * 10)
        self.assertEqual(len(self.autos(s)), 3)  # padrão: 3 seguidas, depois desiste
        self.assertEqual(len(self.fake.requests), 4)
        s = self.run_agent([{"content": "Qual linguagem você prefere?"}])
        self.assertEqual(self.autos(s), [])

    def test_disabled(self):
        self.app.settings.update({"auto_continue": 0})
        s = self.run_agent([{"content": "Agora vou rodar os testes."}, {"content": "não deveria chegar aqui"}])
        self.assertEqual(self.autos(s), [])
        self.assertEqual(len(self.fake.requests), 1)


if __name__ == "__main__":
    unittest.main()
