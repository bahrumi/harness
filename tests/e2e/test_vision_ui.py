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


FOUND = "1. [web] Gato laranja\nhttps://img.org/gato.png\n\n2. [web] Cachorro\nhttps://img.org/cao.png"


@requires_playwright
class VisionE2E(E2ETestCase):
    def setUp(self):
        super().setUp()
        web._image_cache.clear()
        for name, value in (("_request", lambda url, *a, **k: ("image/png", "utf-8", _png(40, 30))),
                            ("search_images", lambda *a, **k: FOUND)):
            p = mock.patch.object(web, name, side_effect=value)
            p.start()
            self._closers.append(p.stop)

    def test_view_image_is_hidden_research_and_the_corrected_answer_replaces_the_wrong_one(self):
        self.start([tool_call("search_images", query="gato"),
                    "Aqui: ![cachorro](https://img.org/cao.png) primeira",          # sem olhar: escolheu errado
                    tool_call("view_image", url="https://img.org/gato.png"),
                    "Aqui está o gato: ![gato](https://img.org/gato.png)"],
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

        check()
        reqs = self.ollama.requests
        self.assertEqual(len(reqs), 4)
        self.assertTrue(any(m.get("images") for m in reqs[2]["messages"]))       # a conferência anexou a imagem
        self.assertTrue(any(m.get("images") for m in reqs[3]["messages"]))       # e o view_image também
        self.page.reload()
        self.page.wait_for_selector(".msg.assistant:has-text('Aqui está o gato')")
        check()
        # com "Mostrar pesquisas", a resposta trocada volta, apagada
        self.page.evaluate("document.body.classList.add('show-research')")
        self.assertTrue(self.page.locator(".chat-row.superseded", has_text="primeira").first.is_visible())

    def test_ok_after_review_keeps_the_answer_and_adds_no_bubble(self):
        self.start(["Veja: ![gato](https://img.org/gato.png)", "OK"], capabilities=("completion", "vision", "tools"))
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
