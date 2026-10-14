"""E2E: o modelo roda uma ferramenta e termina sem escrever nada, mesmo depois do empurrão: a interface mostra uma
nota discreta, que não vai para o histórico."""
import unittest

from .fixture import E2ETestCase, requires_playwright

NOTE = "O modelo terminou sem escrever uma resposta"


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


@requires_playwright
class EmptyAnswerE2E(E2ETestCase):
    def send(self, text):
        self.page.fill("#input", text)
        self.page.click("#send")
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")

    def test_note_when_the_model_never_answers(self):
        self.start([tool_call("list_dir"), "", ""])
        self.send("liste")
        self.page.wait_for_selector(f".msg.note:has-text('{NOTE}')")
        self.assertEqual(len(self.ollama.requests), 3)                    # pediu, foi empurrado uma vez, parou
        notes = self.page.locator("details.tool", has_text="system_note")
        self.assertEqual(notes.first.evaluate("e => getComputedStyle(e).display"), "none")
        self.page.reload()
        self.page.wait_for_selector("details.tool", state="attached")
        self.assertEqual(self.page.locator(".msg.note").count(), 0)         # não foi gravada

    def test_no_note_when_the_nudge_works(self):
        self.start([tool_call("list_dir"), "", "Pasta vazia."])
        self.send("liste")
        self.page.wait_for_selector(".msg.assistant:has-text('Pasta vazia.')")
        self.assertEqual(self.page.locator(".msg.note").count(), 0)


if __name__ == "__main__":
    unittest.main()
