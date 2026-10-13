import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import web

DDG_SAMPLE = """
<div class="result"><h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&rut=x">Exemplo <b>A</b></a></h2>
<a class="result__snippet" href="x">Um trecho <b>com</b> negrito</a></div>
<div class="result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Anuncio</a></div>
<div class="result"><a class="result__a" href="https://example.org/b">Exemplo B</a>
<a class="result__snippet">Outro trecho</a></div>
"""


class WebTests(unittest.TestCase):
    def test_html_to_text_drops_scripts_and_keeps_structure(self):
        html = "<html><head><title>T</title><style>a{}</style></head><body><h1>Oi</h1><script>x()</script><p>um  <b>dois</b></p></body></html>"
        self.assertEqual(web.html_to_text(html), "T\nOi\n\num dois")

    def test_parse_ddg_unwraps_urls_and_skips_ads(self):
        r = web.parse_ddg(DDG_SAMPLE)
        self.assertEqual([x["url"] for x in r], ["https://example.com/a", "https://example.org/b"])
        self.assertEqual(r[0]["title"], "Exemplo A")
        self.assertEqual(r[0]["snippet"], "Um trecho com negrito")

    def test_private_addresses_are_blocked(self):
        for url in ("http://127.0.0.1:11434/", "http://localhost/", "http://192.168.0.1/", "http://169.254.169.254/",
                    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "ftp://example.com/"):
            with self.assertRaises(web.WebError, msg=url):
                web.check_url(url)

    def test_tool_wraps_untrusted_content(self):
        with mock.patch.object(web, "fetch", return_value="conteudo"):
            out = agent.run_tool(Path("."), "fetch_url", {"url": "https://x"})
        self.assertIn("não confiável", out)
        self.assertTrue(out.endswith("conteudo"))


class EnvironmentTests(unittest.TestCase):
    def test_parse_os_release(self):
        text = 'NAME="Arch Linux"\nPRETTY_NAME="Arch Linux"\nID=arch\n'
        self.assertEqual(agent.parse_os_release(text), "Arch Linux")
        self.assertEqual(agent.parse_os_release("ID=x"), "")

    def test_prompt_names_real_system_and_package_manager(self):
        agent.environment_info.cache_clear()
        text = 'PRETTY_NAME="Arch Linux"\n'
        with mock.patch.object(Path, "read_text", return_value=text), \
             mock.patch.object(agent.shutil, "which", side_effect=lambda n: "/usr/bin/" + n if n in ("pacman", "gcc") else None):
            prompt = agent.system_prompt(Path("/w"))
        agent.environment_info.cache_clear()
        self.assertIn("Arch Linux", prompt)
        self.assertIn("pacman -S --noconfirm", prompt)
        self.assertNotIn("apt-get install", prompt)
        self.assertIn("gcc", prompt)
        self.assertIn("Nunca devolva uma lista de comandos", prompt)


class OneToolPerStepTests(unittest.TestCase):
    def test_only_first_call_runs_and_model_is_told(self):
        def call(cmd):
            return {"function": {"name": "run_command", "arguments": {"command": cmd}}}
        seen = []

        def stream(msgs, tools):
            seen.append(msgs)
            if msgs[-1]["role"] == "user":
                yield {"message": {"tool_calls": [call("echo compilou"), call("echo executou")]}}
            else:
                yield {"message": {"content": "feito"}}
        events = []
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": "x"}], stream, events.append,
                           lambda n, a: (True, "", None), Path(d))
        msgs = [e["message"] for e in events if e["type"] == "message"]
        self.assertEqual(len(msgs[0]["tool_calls"]), 1)            # histórico só guarda a chamada executada
        tool_results = [m["content"] for m in msgs if m["role"] == "tool"]
        self.assertEqual(len(tool_results), 1)
        self.assertIn("compilou", tool_results[0])
        self.assertNotIn("executou", " ".join(tool_results))
        self.assertIn("só esta foi executada", tool_results[0])
        self.assertEqual(msgs[-1]["content"], "feito")


class CustomPromptTests(unittest.TestCase):
    def test_custom_template_is_filled_and_braces_in_user_text_are_safe(self):
        out = agent.system_prompt(Path("/w"), "Seja breve. Pasta: {workspace}. JSON: {\"a\": 1}. {environment}")
        self.assertIn("Pasta: /w.", out)
        self.assertIn('{"a": 1}', out)
        self.assertIn("Sistema:", out)
        self.assertNotIn("{environment}", out)

    def test_blank_template_falls_back_to_default(self):
        self.assertEqual(agent.system_prompt(Path("/w"), "  "), agent.system_prompt(Path("/w")))


class SudoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # "sudo" falso que só confere a senha recebida no stdin, para não depender do sudo real
        fake = Path(self.tmp.name) / "fake" / "sudo"
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\nread pw\n[ "$pw" = "segredo123" ] && echo "ok: $*" || { echo "senha errada" >&2; exit 1; }\n')
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{fake.parent}:{self.old_path}"
        self.ws = Path(self.tmp.name)

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        self.tmp.cleanup()

    def test_detects_sudo(self):
        self.assertTrue(agent.uses_sudo("run_command", {"command": "ls && sudo pacman -S x"}))
        self.assertFalse(agent.uses_sudo("run_command", {"command": "echo pseudosudo"}))
        self.assertFalse(agent.uses_sudo("run_command", {"command": "ls"}))
        self.assertFalse(agent.uses_sudo("read_file", {"command": "sudo"}))

    def test_password_reaches_each_sudo_call(self):
        out = agent.run_tool(self.ws, "run_command", {"command": "sudo a && sudo b"}, sudo_password="segredo123")
        self.assertIn("[exit 0]", out)
        self.assertIn("-S -p  a", out)  # o shim chamou o sudo real com -S
        self.assertIn("-S -p  b", out)

    def test_wrong_password_fails(self):
        out = agent.run_tool(self.ws, "run_command", {"command": "sudo a"}, sudo_password="chuteerrado")
        self.assertIn("senha errada", out)
        self.assertIn("[exit 1]", out)

    def test_password_is_scrubbed_from_output(self):
        out = agent.run_tool(self.ws, "run_command", {"command": "sudo a; echo $HARNESS_PW_FD >/dev/null; sudo -n true"},
                             sudo_password="segredo123")
        self.assertNotIn("segredo123", out)
        out = agent.run_tool(self.ws, "run_command", {"command": "read -r l <&$HARNESS_PW_FD; echo $l"},
                             sudo_password="segredo123")
        self.assertNotIn("segredo123", out)
        self.assertIn("***", out)

    def test_no_password_means_no_shim(self):
        out = agent.run_tool(self.ws, "run_command", {"command": 'echo "fd=[$HARNESS_PW_FD]"'})
        self.assertIn("fd=[]", out)


if __name__ == "__main__":
    unittest.main()
