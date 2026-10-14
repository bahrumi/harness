"""E2E (E8): com um modelo que vê imagens, view_image e a conferência automática ficam ocultos como pesquisa, e a
resposta reescrita depois da conferência substitui a que mostrava a imagem errada (também ao recarregar)."""
import re
import struct
import unittest
from unittest import mock

import server
import web

from .fixture import E2ETestCase, requires_playwright


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 8


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


def with_describer(replies, described="Um gato laranja deitado num sofá."):
    """Roteiro do agente + a chamada isolada (sem tools) que descreve cada imagem vista."""
    replies = list(replies)

    def script(body):
        if "tools" not in body:
            return described
        return replies.pop(0) if replies else "(roteiro esgotado)"
    return script


FOUND = "1. [web] Gato laranja\nhttps://img.org/gato.png\n\n2. [web] Cachorro\nhttps://img.org/cao.png"


@requires_playwright
class VisionE2E(E2ETestCase):
    def setUp(self):
        super().setUp()
        web._image_cache.clear()
        server._describe_cache.clear()
        for name, value in (("_request", lambda url, *a, **k: ("image/png", "utf-8", _png(40, 30))),
                            ("search_images", lambda *a, **k: FOUND)):
            p = mock.patch.object(web, name, side_effect=value)
            p.start()
            self._closers.append(p.stop)

    def test_view_image_is_hidden_research_and_the_corrected_answer_replaces_the_wrong_one(self):
        self.start(with_describer([tool_call("search_images", query="gato"),
                                   "Aqui: ![cachorro](https://img.org/cao.png) primeira",          # sem olhar: escolheu errado
                                   tool_call("view_image", url="https://img.org/gato.png"),
                                   "Aqui está o gato: ![gato](https://img.org/gato.png)"]),
                   capabilities=("completion", "vision", "tools"))
        server.WEB = True                                    # o HarnessServer restaura no stop
        self.page.fill("#input", "mostra um gato")
        self.page.click("#send")
        self.page.wait_for_selector(".msg.assistant:has-text('Aqui está o gato')")
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")

        def check():
            for name in ("view_image", "review_images", "search_images"):
                blocks = self.page.locator("details.tool", has=self.page.locator("summary", has_text=re.compile("^" + name)))
                self.assertEqual(blocks.count(), 1, name)
                self.assertEqual(blocks.first.evaluate("e => getComputedStyle(e).display"), "none", name)
            wrong = self.page.locator(".chat-row", has_text="primeira")
            self.assertEqual(wrong.count(), 1)
            self.assertEqual(wrong.first.evaluate("e => getComputedStyle(e).display"), "none")
            self.assertTrue(self.page.locator(".chat-row", has_text="Aqui está o gato").first.is_visible())
            # o que o modelo de visão viu fica visível (com as pesquisas ocultas): conferência + view_image
            seen = self.page.locator("details.seen")
            self.assertEqual(seen.count(), 2)
            self.assertTrue(seen.first.is_visible())
            self.assertIn("Um gato laranja deitado num sofá.", seen.first.inner_text())
            self.assertEqual(seen.first.locator("summary").get_attribute("title"), "https://img.org/cao.png")

        check()
        reqs = [r for r in self.ollama.requests if "tools" in r]
        described = [r for r in self.ollama.requests if "tools" not in r]
        self.assertEqual(len(reqs), 4)
        self.assertEqual(len(described), 2)                                      # a conferência e o view_image
        self.assertTrue(all(m.get("images") for r in described for m in r["messages"]))
        self.assertFalse(any(m.get("images") for r in reqs for m in r["messages"]))   # o agente só recebe texto
        self.page.reload()
        self.page.wait_for_selector(".msg.assistant:has-text('Aqui está o gato')")
        check()
        # com "Mostrar pesquisas", a resposta trocada volta, apagada
        self.page.evaluate("document.body.classList.add('show-research')")
        self.assertTrue(self.page.locator(".chat-row.superseded", has_text="primeira").first.is_visible())

    def test_ok_after_review_keeps_the_answer_and_adds_no_bubble(self):
        self.start(with_describer(["Veja: ![gato](https://img.org/gato.png)", "OK"]), capabilities=("completion", "vision", "tools"))
        server.WEB = True
        self.page.fill("#input", "mostra https://img.org/gato.png")
        self.page.click("#send")
        self.page.wait_for_selector("details.tool:has-text('review_images')", state="attached")
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")
        self.assertEqual(self.page.locator(".chat-row").count(), 1)
        self.assertTrue(self.page.locator(".chat-row", has_text="Veja").first.is_visible())
        self.assertEqual(self.page.locator(".chat-row.superseded").count(), 0)


if __name__ == "__main__":
    unittest.main()
