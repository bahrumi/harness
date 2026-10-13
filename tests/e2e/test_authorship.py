"""E2E: o modelo falha, devolve o comando ao usuário e o harness o faz continuar sozinho."""
import unittest

from .fixture import E2ETestCase, requires_playwright

BASH_REPLY = "Deu erro. Você pode rodar este comando:\n\n```bash\nls -la\n```\n"


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


@requires_playwright
class AuthorshipE2E(E2ETestCase):
    def send(self, text):
        self.page.fill("#input", text)
        self.page.click("#send")

    def test_failed_command_given_back_makes_the_harness_continue(self):
        self.start([tool_call("run_command", command="ls arquivo_que_nao_existe"),
                    BASH_REPLY,
                    tool_call("run_command", command="ls -la"),
                    "Pronto"])
        self.send("liste o arquivo")
        for _ in range(2):                                 # duas aprovações de run_command
            self.page.locator("button.allow").first.click()
        self.page.wait_for_selector(".msg.assistant:has-text('Pronto')")

        # o bloco system_note existe, mas fica oculto como as pesquisas
        notes = self.page.locator("details.tool", has_text="system_note")
        self.assertEqual(notes.count(), 1)
        self.assertEqual(notes.first.evaluate("e => getComputedStyle(e).display"), "none")

        reqs = self.ollama.requests
        self.assertEqual(len(reqs), 4)
        # o modelo viu a autoria no resultado que falhou, e o lembrete depois da resposta que devolveu o comando
        tool_msgs = [m["content"] for m in reqs[1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("VOCÊ (o assistente)", tool_msgs[0])
        self.assertIn("run_command que VOCÊ (o assistente) executou: ls arquivo_que_nao_existe]", tool_msgs[0])
        self.assertIn("[exit ", tool_msgs[0])
        last_tool = [m["content"] for m in reqs[2]["messages"] if m["role"] == "tool"][-1]
        self.assertTrue(last_tool.startswith("Lembrete do sistema:"))
        self.assertNotIn("VOCÊ (o assistente)", last_tool)

    def test_bash_block_without_a_failure_does_not_trigger_the_reminder(self):
        self.start([BASH_REPLY])
        self.send("como listo arquivos?")
        self.page.wait_for_selector(".msg.assistant:has-text('Você pode rodar')")
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")
        self.assertEqual(len(self.ollama.requests), 1)
        self.assertEqual(self.page.locator("details.tool").count(), 0)


if __name__ == "__main__":
    unittest.main()
