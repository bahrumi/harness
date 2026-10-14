"""Ferramentas de código (E5): edit_file, read_file por linhas, search e list_dir com depth."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import context


def tc(name, **args):
    return {"function": {"name": name, "arguments": args}}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        self._old = agent.protected_paths
        self.addCleanup(setattr, agent, "protected_paths", self._old)

    def put(self, rel, content, binary=False):
        p = self.ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content if binary else content.encode())
        return p

    def run_t(self, name, **args):
        return agent.run_tool(self.ws, name, args)


class EditFileTests(Base):
    def test_single_replacement_keeps_the_rest_and_reports_lines(self):
        p = self.put("a.cpp", "int main() {\n  return 0;\n}\n")
        out = self.run_t("edit_file", path="a.cpp", old="  return 0;", new="  puts(\"oi\");\n  return 0;")
        self.assertEqual(out, "Editado a.cpp: linhas 2–3")
        self.assertEqual(p.read_text(), 'int main() {\n  puts("oi");\n  return 0;\n}\n')

    def test_not_found_lists_similar_lines_with_numbers(self):
        self.put("a.py", "def soma(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
        out = self.run_t("edit_file", path="a.py", old="def soma(x, y):\n    return x + y", new="pass")
        self.assertTrue(out.startswith("Erro: trecho não encontrado em a.py."))
        self.assertIn("    1| def soma(a, b):", out)
        self.assertIn("(a, b)", out)
        self.assertIn("Erro:", out.splitlines()[0])

    def test_not_found_flags_copied_line_numbers(self):
        self.put("a.py", "x = 1\n")
        out = self.run_t("edit_file", path="a.py", old="    1| x = 1", new="x = 2")
        self.assertIn("numeração", out)

    def test_multiple_occurrences_cite_lines(self):
        p = self.put("a.txt", "foo\nbar\nfoo\n")
        out = self.run_t("edit_file", path="a.txt", old="foo", new="baz")
        self.assertIn("Erro: o trecho aparece 2 vezes em a.txt: inclua mais linhas ao redor para ele ficar único.", out)
        self.assertIn("1, 3", out)
        self.assertEqual(p.read_text(), "foo\nbar\nfoo\n")

    def test_empty_old_equal_missing_and_binary_are_refused(self):
        self.put("a.txt", "abc\n")
        self.assertIn("write_file", self.run_t("edit_file", path="a.txt", old="", new="x"))
        self.assertIn("iguais", self.run_t("edit_file", path="a.txt", old="abc", new="abc"))
        out = self.run_t("edit_file", path="nao.txt", old="a", new="b")
        self.assertTrue(out.startswith("Erro: arquivo não encontrado: nao.txt"))
        self.put("b.bin", b"ab\x00cd", binary=True)
        self.assertIn("binário", self.run_t("edit_file", path="b.bin", old="ab", new="x"))
        self.assertEqual((self.ws / "b.bin").read_bytes(), b"ab\x00cd")
        self.assertIn("argumentos inválidos", agent.run_tool(self.ws, "edit_file", {"path": "a.txt", "old": "a"}))

    def test_crlf_and_missing_final_newline_are_preserved(self):
        p = self.put("w.txt", "a\r\nb\r\nc", binary=False)
        self.run_t("edit_file", path="w.txt", old="b\nc", new="B\nC\nD")
        self.assertEqual(p.read_bytes(), b"a\r\nB\r\nC\r\nD")
        q = self.put("u.txt", "um\ndois")
        self.run_t("edit_file", path="u.txt", old="dois", new="tres")
        self.assertEqual(q.read_bytes(), b"um\ntres")

    def test_deleting_with_empty_new(self):
        p = self.put("a.txt", "a\nb\nc\n")
        self.assertIn("removido na linha 2", self.run_t("edit_file", path="a.txt", old="b\n", new=""))
        self.assertEqual(p.read_text(), "a\nc\n")

    def test_write_is_atomic(self):
        p = self.put("a.txt", "original\n")
        with mock.patch.object(agent.os, "replace", side_effect=OSError("disco cheio")):
            out = self.run_t("edit_file", path="a.txt", old="original", new="novo")
        self.assertTrue(out.startswith("Erro:"))
        self.assertEqual(p.read_text(), "original\n")
        self.assertEqual(os.listdir(self.ws), ["a.txt"])            # sem temporário sobrando

    def test_keeps_file_mode(self):
        p = self.put("run.sh", "echo a\n")
        p.chmod(0o755)
        self.run_t("edit_file", path="run.sh", old="a", new="b")
        self.assertEqual(p.stat().st_mode & 0o777, 0o755)

    def test_outside_folder_and_protected_are_refused(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside))
        (outside / "x.txt").write_text("fora")
        self.assertIn("fora do workspace", self.run_t("edit_file", path="../" + outside.name + "/x.txt", old="fora", new="y"))
        self.assertIn("fora do workspace", self.run_t("edit_file", path=str(outside / "x.txt"), old="fora", new="y"))
        self.put("sessions/s/history.json", "segredo")
        agent.protected_paths = lambda: [self.ws / "sessions"]
        self.assertIn("dado privado do harness", self.run_t("edit_file", path="sessions/s/history.json", old="segredo", new="y"))
        self.assertEqual((self.ws / "sessions/s/history.json").read_text(), "segredo")
        self.assertEqual((outside / "x.txt").read_text(), "fora")

    def test_is_never_a_text_call_and_needs_no_approval(self):
        self.assertNotIn("edit_file", agent.TEXT_CALL_TOOLS)
        self.assertNotIn("write_file", agent.TEXT_CALL_TOOLS)
        self.assertNotIn("edit_file", agent.NEEDS_APPROVAL)
        text = '<tool_call>{"name": "edit_file", "arguments": {"path": "a", "old": "x", "new": "y"}}</tool_call>'
        self.assertEqual(agent.extract_text_calls(text, {"edit_file"})[1], [])
        self.assertEqual(len(agent.extract_text_calls(text.replace("edit_file", "search"), {"search"})[1]), 1)


class ReadFileTests(Base):
    def setUp(self):
        super().setUp()
        self.put("n.txt", "".join(f"linha {i}\n" for i in range(1, 241)))

    def test_range_is_numbered_with_warning(self):
        out = self.run_t("read_file", path="n.txt", start_line=10, end_line=12)
        self.assertEqual(out.splitlines(), [
            '[Linhas 10–12 de 240 de n.txt. A numeração "N| " não faz parte do arquivo: não a copie para edit_file.]',
            "   10| linha 10", "   11| linha 11", "   12| linha 12"])

    def test_only_start_or_only_end_and_string_numbers(self):
        self.assertIn("[Linhas 239–240 de 240", self.run_t("read_file", path="n.txt", start_line="239"))
        out = self.run_t("read_file", path="n.txt", end_line=2)
        self.assertIn("[Linhas 1–2 de 240", out)
        self.assertIn("    1| linha 1", out)
        self.assertIn("[Linhas 238–240 de 240", self.run_t("read_file", path="n.txt", start_line=238, end_line=999))

    def test_invalid_ranges(self):
        for kw in ({"start_line": 5, "end_line": 2}, {"start_line": 0}, {"start_line": 241}, {"start_line": "x"}, {"end_line": -1}):
            self.assertTrue(self.run_t("read_file", path="n.txt", **kw).startswith("Erro:"), kw)

    def test_without_range_nothing_changes_and_truncation_points_to_lines(self):
        self.assertEqual(self.run_t("read_file", path="n.txt")[:8], "linha 1\n")
        self.put("big.txt", "x" * 100 + "\n" + "y\n" * 6000)
        out = self.run_t("read_file", path="big.txt")
        self.assertIn("caracteres cortados", out)
        self.assertIn("6001 linhas", out)
        self.assertIn("start_line", out)
        self.assertEqual(self.run_t("read_file", path="n.txt")[:2], "li")      # sem numeração

    def test_huge_range_is_cut_and_says_where_to_continue(self):
        self.put("big.txt", "x" * 100 + "\n" + "y\n" * 6000)
        out = self.run_t("read_file", path="big.txt", start_line=1, end_line=6001)
        self.assertIn("continue com start_line=", out)

    def test_crlf_lines_have_no_cr_in_numbered_output(self):
        self.put("w.txt", "a\r\nb\r\n")
        self.assertNotIn("\r", self.run_t("read_file", path="w.txt", start_line=1))

    def test_protected_and_outside_still_refused(self):
        self.put("sessions/h.json", "x")
        agent.protected_paths = lambda: [self.ws / "sessions"]
        self.assertIn("dado privado", self.run_t("read_file", path="sessions/h.json", start_line=1))
        self.assertIn("fora do workspace", self.run_t("read_file", path="../x", start_line=1))


class SearchTests(Base):
    def setUp(self):
        super().setUp()
        self.put("a.py", "# TODO um\nx = 1\n# todo dois\n")
        self.put("src/b.cpp", "int x; // TODO tres\n")
        self.put("src/deep/c.cpp", "// TODO quatro\n")
        self.put("src/notes.txt", "TODO texto\n")

    def test_format_and_case(self):
        out = self.run_t("search", pattern="TODO").splitlines()
        self.assertIn("a.py:1: # TODO um", out)
        self.assertIn("src/b.cpp:1: int x; // TODO tres", out)
        self.assertNotIn("a.py:3: # todo dois", out)
        self.assertIn("a.py:3: # todo dois", self.run_t("search", pattern="TODO", ignore_case=True).splitlines())

    def test_glob_and_path(self):
        out = self.run_t("search", pattern="TODO", glob="*.py")
        self.assertEqual({ln.split(":")[0] for ln in out.splitlines()}, {"a.py"})
        out = self.run_t("search", pattern="TODO", glob="src/**/*.cpp")
        self.assertEqual({ln.split(":")[0] for ln in out.splitlines()}, {"src/b.cpp", "src/deep/c.cpp"})
        out = self.run_t("search", pattern="TODO", path="src/deep")
        self.assertEqual(out, "src/deep/c.cpp:1: // TODO quatro")
        self.assertIn("src/b.cpp:1", self.run_t("search", pattern="TODO", path="src/b.cpp"))

    def test_no_results_and_invalid_regex_and_empty_pattern(self):
        self.assertEqual(self.run_t("search", pattern="zzzz"), "Nenhum resultado.")
        self.assertIn("expressão regular inválida", self.run_t("search", pattern="(abc"))
        self.assertTrue(self.run_t("search", pattern="").startswith("Erro:"))
        self.assertTrue(self.run_t("search", pattern="a", path="nao").startswith("Erro:"))

    def test_limit_of_50_and_long_lines_cut(self):
        self.put("m.txt", "".join(f"achei {i}\n" for i in range(80)) + "achei " + "z" * 500 + "\n")
        lines = self.run_t("search", pattern="achei", glob="m.txt").splitlines()
        self.assertEqual(len([ln for ln in lines if ln.startswith("m.txt:")]), 50)
        self.assertIn("mais resultados", lines[-1])
        self.put("l.txt", "achei " + "z" * 500 + "\n")
        row = self.run_t("search", pattern="achei", glob="l.txt")
        self.assertLess(len(row), 230)
        self.assertTrue(row.endswith("…"))

    def test_ignored_dirs_binary_and_large_files(self):
        for d in (".git", "node_modules", "__pycache__", ".venv", "venv"):
            self.put(f"{d}/x.txt", "TODO escondido\n")
        self.put("img.bin", b"TODO\x00\x01", binary=True)
        self.put("grande.txt", "TODO\n" + "a" * 1_100_000)
        out = self.run_t("search", pattern="TODO")
        for bad in (".git", "node_modules", "__pycache__", "venv", "img.bin", "grande.txt"):
            self.assertNotIn(bad, out)
        self.assertIn("a.py:1", out)

    def test_protected_paths_never_appear(self):
        self.put("sessions/s1/history.json", "TODO segredo\n")
        self.put("settings.json", "TODO segredo\n")
        self.put("sessions_ok/y.txt", "TODO publico\n")
        agent.protected_paths = lambda: [self.ws / "sessions", self.ws / "settings.json"]
        out = self.run_t("search", pattern="TODO")
        self.assertNotIn("segredo", out)
        self.assertNotIn("sessions/", out)
        self.assertNotIn("settings.json", out)
        self.assertIn("sessions_ok/y.txt:1", out)
        self.assertNotIn("segredo", self.run_t("search", pattern="segredo"))
        self.assertIn("dado privado", self.run_t("search", pattern="TODO", path="sessions"))
        self.assertNotIn("segredo", self.run_t("search", pattern="TODO", glob="*.json"))

    def test_symlinks_out_of_the_folder_are_not_followed(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside))
        (outside / "s.txt").write_text("TODO fora\n")
        os.symlink(outside, self.ws / "ln_dir")
        os.symlink(outside / "s.txt", self.ws / "ln_file.txt")
        out = self.run_t("search", pattern="TODO")
        self.assertNotIn("fora", out)
        self.assertNotIn("ln_", out)
        self.assertIn("fora do workspace", self.run_t("search", pattern="TODO", path="ln_dir"))

    def test_internal_symlink_to_a_file_is_reported_under_its_real_name(self):
        os.symlink(self.ws / "a.py", self.ws / "alias.py")
        out = self.run_t("search", pattern="TODO um")
        self.assertIn("a.py:1", out)

    def test_file_count_limit(self):
        for i in range(6):
            self.put(f"many/f{i}.txt", "nada\n")
        with mock.patch.object(agent, "MAX_SEARCH_FILES", 3):
            out = self.run_t("search", pattern="zzz", path="many")
        self.assertIn("busca incompleta", out)


class CatastrophicRegexTests(Base):
    def test_backtracking_bombs_are_refused_fast_and_normal_patterns_work(self):
        import time
        (self.ws / "a.txt").write_text("a" * 1999 + "!\nTODO aqui\n")
        for bomb in (r"(a+)+$", r"(.*)*x", r"(\w+\s?)*$", r"(x{1,})+", r"(a*b*)*c"):
            start = time.time()
            out = agent.run_tool(self.ws, "search", {"pattern": bomb})
            self.assertIn("quantificador aninhado", out, bomb)
            self.assertLess(time.time() - start, 1)
        self.assertIn("longa demais", agent.run_tool(self.ws, "search", {"pattern": "a" * 301}))
        for ok in (r"TODO|FIXME", r"(foo|bar)+", r"\(a+\)+", r"(\d{3})-(\d{4})"):
            self.assertNotIn("Erro", agent.run_tool(self.ws, "search", {"pattern": ok}), ok)
        self.assertIn("a.txt:2: TODO aqui", agent.run_tool(self.ws, "search", {"pattern": "TODO"}))


class ListDirTests(Base):
    def setUp(self):
        super().setUp()
        self.put("a.txt", "")
        self.put("src/b.py", "")
        self.put("src/deep/c.py", "")
        self.put("src/deep/more/d.py", "")
        self.put(".git/config", "")
        self.put("node_modules/x/y.js", "")

    def test_depth_one_is_flat_like_before(self):
        self.assertEqual(self.run_t("list_dir").splitlines(), ["src/", "a.txt"])

    def test_depth_tree_and_cap_at_four(self):
        out = self.run_t("list_dir", depth=2).splitlines()
        self.assertEqual(out, ["src/", "  deep/", "  b.py", "a.txt"])
        out = self.run_t("list_dir", depth=3)
        self.assertIn("    c.py", out)
        self.assertNotIn("d.py", out)
        self.assertIn("      d.py", self.run_t("list_dir", depth="4"))
        self.assertTrue(self.run_t("list_dir", depth=0).startswith("Erro:"))
        self.assertTrue(self.run_t("list_dir", depth=5).startswith("Erro:"))

    def test_ignored_dirs_hidden_but_explicit_path_works(self):
        out = self.run_t("list_dir", depth=3)
        self.assertNotIn(".git", out)
        self.assertNotIn("node_modules", out)
        self.assertIn("x/", self.run_t("list_dir", path="node_modules"))

    def test_protected_hidden(self):
        self.put("sessions/s/h.json", "")
        self.put("system_prompt.md", "")
        agent.protected_paths = lambda: [self.ws / "sessions", self.ws / "system_prompt.md"]
        out = self.run_t("list_dir", depth=3)
        self.assertNotIn("sessions", out)
        self.assertNotIn("system_prompt", out)
        self.assertNotIn("sessions", self.run_t("list_dir"))
        self.assertIn("dado privado", self.run_t("list_dir", path="sessions"))

    def test_symlink_outside_is_not_listed_or_entered(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside))
        (outside / "s.txt").write_text("")
        os.symlink(outside, self.ws / "ln")
        self.assertNotIn("ln", self.run_t("list_dir", depth=3))

    def test_entry_limit_with_note(self):
        for i in range(10):
            self.put(f"many/f{i}.txt", "")
        with mock.patch.object(agent, "MAX_LIST_ENTRIES", 5):
            out = self.run_t("list_dir", path="many", depth=2).splitlines()
        self.assertEqual(len(out), 6)
        self.assertIn("lista cortada", out[-1])

    def test_empty(self):
        (self.ws / "vazia").mkdir()
        self.assertEqual(self.run_t("list_dir", path="vazia"), "(vazio)")


class LabelTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(context.action_label(tc("edit_file", path="a.cpp", old="x", new="y")), "edit_file a.cpp")
        self.assertEqual(context.action_label(tc("search", pattern="TODO", glob="*.py")), 'search "TODO" *.py')
        self.assertEqual(context.action_label(tc("search", pattern="TODO", path="src", glob="*.py")), 'search "TODO" src *.py')
        self.assertEqual(context.action_label(tc("search", pattern="x")), 'search "x"')
        self.assertEqual(context.action_label(tc("read_file", path="a.cpp", start_line=10, end_line=60)), "read_file a.cpp:10-60")
        self.assertEqual(context.action_label(tc("read_file", path="a.cpp", start_line=10)), "read_file a.cpp:10-")
        self.assertEqual(context.action_label(tc("read_file", path="a.cpp")), "read_file a.cpp")
        self.assertEqual(context.action_label(tc("list_dir", path="src", depth=2)), "list_dir src (depth 2)")
        self.assertEqual(context.action_label(tc("list_dir")), "list_dir")

    def test_outcome_of_new_tool_errors_is_failure(self):
        ok, detail = context.action_outcome("Erro: trecho não encontrado em a.py.\nLinhas mais parecidas")
        self.assertFalse(ok)
        self.assertEqual(detail, "trecho não encontrado em a.py.")
        self.assertTrue(context.action_outcome("Editado a.py: linhas 2–3")[0])


class RunTurnEditTests(Base):
    def test_read_lines_then_edit_changes_the_file(self):
        p = self.put("a.cpp", "#include <stdio.h>\nint main() {\n  printf(\"oi\\n\");\n  return 0;\n}\n")
        sent, events = [], []
        script = iter([
            {"message": {"tool_calls": [tc("read_file", path="a.cpp", start_line=2, end_line=4)]}},
            {"message": {"tool_calls": [tc("edit_file", path="a.cpp", old='printf("oi\\n");', new='printf("ola\\n");')]}},
            {"message": {"content": "pronto"}},
        ])

        def stream(msgs, tools):
            sent.append([dict(m) for m in msgs])
            self.assertIn("edit_file", [t["function"]["name"] for t in tools])
            return iter([next(script)])
        agent.run_turn([{"role": "user", "content": "troque oi por ola"}], stream, events.append,
                       lambda n, a: self.fail("não pede aprovação"), self.ws)
        self.assertEqual(p.read_text(), '#include <stdio.h>\nint main() {\n  printf("ola\\n");\n  return 0;\n}\n')
        results = [e["message"]["content"] for e in events if e["type"] == "message" and e["message"]["role"] == "tool"]
        self.assertIn("   3|   printf", results[0])
        self.assertEqual(results[1], "Editado a.cpp: linhas 3–3")
        self.assertIn("2. edit_file a.cpp → ok", sent[-1][-1]["content"])         # nota de estado no último resultado

    def test_prompt_tells_to_edit_instead_of_rewrite(self):
        self.assertIn("edit_file", agent.DEFAULT_SYSTEM_PROMPT)
        self.assertIn("search", agent.DEFAULT_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
