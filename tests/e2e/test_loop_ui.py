"""E2E da E10 (robustez do loop): o modelo anuncia uma ação sem chamar a ferramenta e o harness o faz continuar; o
limite de passos termina com uma resposta (o resumo) e um aviso, sem erro."""
import unittest

import agent

from .fixture import E2ETestCase, requires_playwright


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


@requires_playwright
class LoopE2E(E2ETestCase):
    def send(self, text):
        self.page.fill("#input", text)
        self.page.click("#send")

    def wait_idle(self):
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")

    def test_announce_without_action_gets_a_note_then_the_tool_then_the_answer(self):
        self.start(["Vou listar os arquivos da pasta.", tool_call("list_dir"), "A pasta está vazia."])
        self.send("o que tem na pasta?")
        self.page.wait_for_selector(".msg.assistant:has-text('A pasta está vazia.')")
        self.wait_idle()
        reqs = self.ollama.requests
        self.assertEqual(len(reqs), 3)
        self.assertTrue(reqs[1]["messages"][-1]["content"].startswith(agent.ANNOUNCE_NUDGE))   # o modelo viu o lembrete
        self.assertEqual(reqs[0]["messages"][0], reqs[2]["messages"][0])                    # prompt idêntico (P1)
        note = self.page.locator("details.tool", has_text="system_note")
        self.assertEqual(note.count(), 1)
        self.assertEqual(note.first.evaluate("e => getComputedStyle(e).display"), "none")   # oculto, como as pesquisas
        announce = self.page.locator(".chat-row", has_text="Vou listar os arquivos da pasta.")
        self.assertEqual(announce.first.evaluate("e => getComputedStyle(e).display"), "none")   # trocado pela resposta
        self.page.reload()                                                                  # o histórico gravado desenha igual
        self.page.wait_for_selector(".msg.assistant:has-text('A pasta está vazia.')")
        self.assertEqual(self.page.locator(".msg.error").count(), 0)

    def test_step_limit_ends_with_a_summary_and_a_notice(self):
        def model(body):
            if not body.get("tools"):                                   # a chamada final, sem tools
                return "Fiz 25 buscas e não achei a função. Falta: procurar em outra pasta. Próximo passo: me diga onde está."
            return tool_call("search", pattern=f"funcao{len(self.ollama.requests)}")
        self.start(model)
        self.send("ache a função")
        self.page.wait_for_selector(".msg.assistant:has-text('Fiz 25 buscas')", timeout=60000)
        self.page.wait_for_selector(".msg.note:has-text('Limite de 25 passos atingido')")
        self.wait_idle()
        self.assertEqual(len(self.ollama.requests), 26)                 # max_steps + 1
        self.assertEqual(self.ollama.requests[-1]["tools"], [])
        self.assertEqual(self.page.locator(".msg.error").count(), 0)
        self.assertEqual(self.page.locator(".msg.note:has-text('terminou sem escrever')").count(), 0)


if __name__ == "__main__":
    unittest.main()
