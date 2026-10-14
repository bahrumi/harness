"""E2E: rolar para cima enquanto o agente pensa ou responde não é desfeito pela rolagem automática."""
import time
import unittest

from .fixture import E2ETestCase, requires_playwright

LONG = "\n\n".join(f"Parágrafo {i} da primeira resposta." for i in range(80))


@requires_playwright
class ScrollE2E(E2ETestCase):
    def send(self, text):
        self.page.fill("#input", text)
        self.page.click("#send")

    def at_bottom(self):
        return self.page.evaluate("(() => { const l = document.getElementById('log');"
                                  " return l.scrollHeight - l.scrollTop - l.clientHeight < 80; })()")

    def test_scrolling_up_during_a_reply_sticks(self):
        calls = []

        def script(body):
            calls.append(1)
            if len(calls) > 1:
                time.sleep(3)                              # o modelo "pensando": a linha de status é redesenhada
                return "Segunda resposta."
            return LONG
        self.start(script)
        self.send("primeira")
        self.page.wait_for_selector(".msg.assistant:has-text('Parágrafo 79')")
        self.page.wait_for_function("!document.querySelector('#send').disabled")

        self.send("segunda")
        self.page.wait_for_selector(".msg.user:has-text('segunda')")
        self.page.wait_for_selector(".status")             # o modelo "pensando"
        self.assertTrue(self.at_bottom())                  # quem envia vai para o fim
        self.page.evaluate("document.getElementById('log').scrollTop = 0")
        time.sleep(1.5)
        self.assertEqual(self.page.evaluate("document.getElementById('log').scrollTop"), 0)
        self.page.wait_for_selector(".msg.assistant:has-text('Segunda resposta')")
        self.assertEqual(self.page.evaluate("document.getElementById('log').scrollTop"), 0)

        # de volta ao fim, a rolagem automática volta a acompanhar
        self.page.evaluate("(() => { const l = document.getElementById('log'); l.scrollTop = l.scrollHeight; })()")
        self.send("terceira")
        self.page.wait_for_selector(".msg.assistant:has-text('Segunda resposta') >> nth=1")
        self.assertTrue(self.at_bottom())


if __name__ == "__main__":
    unittest.main()
