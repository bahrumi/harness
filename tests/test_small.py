"""Ajudas para modelos pequenos: conserto de chamadas, loops, raciocínio sem fim, sintaxe e contexto."""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import small as S  # noqa: E402
from harness import tools as T  # noqa: E402
from harness.agent import Runner, build_messages, parse_text_tool_calls  # noqa: E402
from harness.server import App  # noqa: E402
from tests.fake_ollama import FakeOllama  # noqa: E402


class RepairTests(unittest.TestCase):
    def test_names(self):
        known = T.TOOLS_BY_NAME
        self.assertEqual(S.fix_name("read_file", known), "read_file")
        self.assertEqual(S.fix_name("functions.Read-File", known), "read_file")
        self.assertEqual(S.fix_name("run_command", known), "bash")
        self.assertEqual(S.fix_name("edit_files", known), "edit_file")
        self.assertIsNone(S.fix_name("enviar_email", known))

    def test_args(self):
        call = {"function": {"name": "str_replace", "arguments": {
            "file_path": "a.py", "old_str": "x", "new_str": "y", "replace_all": "true"}}}
        self.assertTrue(S.repair_call(call, T.TOOLS_BY_NAME))
        self.assertEqual(call["function"], {"name": "edit_file", "arguments": {
            "path": "a.py", "old_string": "x", "new_string": "y", "replace_all": True}})
        ok = {"function": {"name": "read_file", "arguments": {"path": "a.py", "offset": 3}}}
        self.assertFalse(S.repair_call(ok, T.TOOLS_BY_NAME))

    def test_broken_json(self):
        call = {"function": {"name": "read_file", "arguments": {"_raw": "{'path': 'a.py', 'limit': '20',}"}}}
        S.repair_call(call, T.TOOLS_BY_NAME)
        self.assertEqual(call["function"]["arguments"], {"path": "a.py", "limit": 20})
        call = {"function": {"name": "bash", "arguments": {"_raw": "ls -la"}}}
        S.repair_call(call, T.TOOLS_BY_NAME)
        self.assertEqual(call["function"]["arguments"], {"command": "ls -la"})

    def test_call_written_as_json(self):
        calls, rest = parse_text_tool_calls('```json\n{"name": "shell", "arguments": {"command": "ls"}}\n```', T.TOOLS_BY_NAME)
        self.assertEqual(calls[0]["function"], {"name": "bash", "arguments": {"command": "ls"}})
        self.assertEqual(rest, "")
        calls, rest = parse_text_tool_calls('{"nome": "Ana", "idade": 3}', T.TOOLS_BY_NAME)
        self.assertEqual(calls, [])


class PathTests(unittest.TestCase):
    def test_workdir_treated_as_root(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d).resolve()
            (work / "src").mkdir()
            (work / "src" / "a.py").write_text("x")
            ctx = type("C", (), {"workdir": work})
            self.assertEqual(T.resolve_path(ctx, "/novo.py"), work / "novo.py")
            self.assertEqual(T.resolve_path(ctx, "/src/a.py"), work / "src" / "a.py")
            self.assertEqual(T.resolve_path(ctx, "/pasta_que_nao_existe/b.py"), work / "pasta_que_nao_existe" / "b.py")
            self.assertEqual(T.resolve_path(ctx, str(work / "src" / "a.py")), work / "src" / "a.py")
            self.assertEqual(T.resolve_path(ctx, "/tmp/harness-novo-arquivo.txt"), Path("/tmp/harness-novo-arquivo.txt").resolve())


class GuardTests(unittest.TestCase):
    def test_same_call_same_result(self):
        g = S.LoopGuard()
        args = {"path": "a.py"}
        for _ in range(2):
            self.assertIsNone(g.check("read_file", args))
            g.record("read_file", args, "conteúdo", False)
        self.assertIn("repetida", g.check("read_file", args))
        self.assertIsNone(g.check("read_file", {"path": "b.py"}))

    def test_result_changed_is_fine(self):
        g = S.LoopGuard()
        for i in range(5):
            self.assertIsNone(g.check("bash", {"command": "pytest"}))
            g.record("bash", {"command": "pytest"}, f"{i} falhas", False)

    def test_alternating(self):
        g = S.LoopGuard()
        for _ in range(2):
            g.record("bash", {"command": "pytest"}, "1 falha", False)
            g.record("read_file", {"path": "a.py"}, "x = 1", False)
        self.assertIn("círculo", g.check("bash", {"command": "pytest"}))

    def test_edit_hint(self):
        g = S.LoopGuard()
        fail = "Erro: old_string não encontrado no arquivo."
        self.assertEqual(g.record("edit_file", {"path": "a.py", "old_string": "1"}, fail, True), "")
        self.assertEqual(g.record("edit_file", {"path": "a.py", "old_string": "1"}, "Erro: arquivo não existe", True), "")
        self.assertIn("read_file", g.record("edit_file", {"path": "a.py", "old_string": "2"}, fail, True))

    def test_repeating_text(self):
        self.assertTrue(S.is_repeating("início. " + "Vou verificar o arquivo de configuração mais uma vez para ter certeza. " * 6))
        self.assertFalse(S.is_repeating("".join(f"linha {i} do relatório com conteúdo diferente\n" for i in range(200))))


class SyntaxTests(unittest.TestCase):
    def test_check(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "ok.py").write_text("x = 1\n")
            (d / "bad.py").write_text("def f(:\n    pass\n")
            (d / "bad.json").write_text("{'a': 1}")
            (d / "nota.txt").write_text("def f(:")
            self.assertEqual(S.syntax_check(d / "ok.py"), "")
            self.assertIn("linha 1", S.syntax_check(d / "bad.py"))
            self.assertIn("ERRO DE SINTAXE", S.syntax_check(d / "bad.json"))
            self.assertEqual(S.syntax_check(d / "nota.txt"), "")


class _FakeSession:
    summary = None

    def __init__(self, messages):
        self.messages = messages
        self.dir = Path(".")


def _read(cid, path, **extra):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "function": {"name": "read_file", "arguments": dict(path=path, **extra)}}]}


def _result(cid, text):
    return {"role": "tool", "tool_name": "read_file", "tool_call_id": cid, "content": text}


class ContextTests(unittest.TestCase):
    def test_stale_reads_leave_context(self):
        msgs = [{"role": "user", "content": "oi"},
                _read("c1", "a.py"), _result("c1", "VERSAO-1"),
                _read("c2", "b.py"), _result("c2", "OUTRO"),
                _read("c3", "a.py", offset=1, limit=5), _result("c3", "PEDACO"),
                _read("c4", "a.py"), _result("c4", "VERSAO-2")]
        self.assertEqual(S.stale_reads(msgs), {2, 6})
        sent = build_messages(_FakeSession(msgs), "SYS", {"num_ctx": 32768}, False)
        text = "\n".join(m["content"] for m in sent)
        self.assertNotIn("VERSAO-1", text)
        self.assertNotIn("PEDACO", text)
        self.assertIn("VERSAO-2", text)
        self.assertIn("OUTRO", text)
        self.assertEqual(msgs[2]["content"], "VERSAO-1")  # o histórico salvo não muda


class AgentTests(unittest.TestCase):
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

    def test_endless_thinking_is_cut(self):
        self.app.settings.update({"think_budget": 100})
        s = self.run_agent([{"thinking": "hmm, deixa eu pensar melhor nisso. " * 40, "content": "nunca chega aqui"},
                            {"content": "Resposta direta."}])
        self.assertEqual([m["role"] for m in s.messages], ["user", "assistant"])
        self.assertEqual(s.messages[1]["content"], "Resposta direta.")
        self.assertTrue(self.fake.requests[0]["think"])
        self.assertFalse(self.fake.requests[1]["think"])

    def test_short_thinking_is_kept(self):
        s = self.run_agent([{"thinking": "simples", "content": "Feito."}])
        self.assertEqual(s.messages[1]["_thinking"], "simples")
        self.assertEqual(len(self.fake.requests), 1)

    def test_repeated_call_is_not_run_again(self):
        (self.work / "a.txt").write_text("oi")
        call = {"tool_calls": [("read", {"file": "a.txt"})]}  # nome e argumento errados: consertados
        s = self.run_agent([call, call, call, {"content": "O arquivo diz oi."}])
        tools = [m for m in s.messages if m["role"] == "tool"]
        self.assertEqual(s.messages[1]["tool_calls"][0]["function"], {"name": "read_file", "arguments": {"path": "a.txt"}})
        self.assertIn("oi", tools[0]["content"])
        self.assertFalse(tools[1].get("_error"))
        self.assertTrue(tools[2]["_error"])
        self.assertIn("repetida", tools[2]["content"])

    def test_syntax_error_reported_after_edit(self):
        s = self.run_agent([{"tool_calls": [("write_file", {"path": "m.py", "content": "def f(:\n    pass\n"})]},
                            {"content": "Escrevi."}])
        self.assertIn("ERRO DE SINTAXE", s.messages[2]["content"])

    def test_edit_without_path(self):
        (self.work / "a.py").write_text("x = 1\n")
        s = self.run_agent([{"tool_calls": [("edit_file", {"old_string": "x = 1", "new_string": "x = 2"})]},
                            {"tool_calls": [("read_file", {"path": "a.py"})]},
                            {"tool_calls": [("edit_file", {"old_string": "x = 1", "new_string": "x = 2"})]},
                            {"content": "Feito."}])
        tools = [m for m in s.messages if m["role"] == "tool"]
        self.assertIn("faltou o argumento obrigatório 'path'", tools[0]["content"])  # ainda não dá para adivinhar
        self.assertFalse(tools[2].get("_error"))  # depois de ler o arquivo, o path é completado
        self.assertEqual((self.work / "a.py").read_text(), "x = 2\n")

    def test_workdir_listing_in_prompt(self):
        (self.work / "calc.py").write_text("")
        (self.work / "src").mkdir()
        self.run_agent([{"content": "Olá."}])
        self.assertIn("src/, calc.py", self.fake.requests[0]["messages"][0]["content"])

    def test_big_output_is_capped(self):
        self.app.settings.update({"num_ctx": 4096})
        (self.work / "big.txt").write_text("\n".join(f"linha {i}" for i in range(5000)))
        s = self.run_agent([{"tool_calls": [("read_file", {"path": "big.txt"})]}, {"content": "Li."}])
        self.assertLess(len(s.messages[2]["content"]), 4600)
        self.assertIn("saída cortada", s.messages[2]["content"])

    def test_process_tools_hidden_until_needed(self):
        self.run_agent([{"content": "Olá."}])
        names = [t["function"]["name"] for t in self.fake.requests[0]["tools"]]
        self.assertIn("bash", names)
        self.assertNotIn("process_output", names)
        self.assertIn("process_output", [t.name for t in T.available_tools(True, True, "auto")])


if __name__ == "__main__":
    unittest.main()
