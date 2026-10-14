"""E2E (E8/E9): com um modelo que vê imagens, view_image e a conferência ficam ocultos como pesquisa; o juiz reprova
a imagem errada, o modelo busca outra, a resposta nova substitui a anterior e a figura reprovada some (também ao
recarregar); o bloco "O modelo viu" mostra o checklist ✓/✗ com a evidência, as perguntas e a avaliação; o texto que o modelo escreve junto de uma pesquisa fica oculto."""
import base64
import re
import struct
import unittest
from unittest import mock

import server
import web

from .fixture import E2ETestCase, requires_playwright


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 8


def tool_call(name, content="", **args):
    return {"message": {"content": content, "tool_calls": [{"function": {"name": name, "arguments": args}}]}}


PICS = {"https://img.org/gato.png": (_png(40, 30), "Um gato laranja deitado num sofá."),
        "https://img.org/cao.png": (_png(41, 30), "Um cachorro marrom num jardim.")}
BY_DATA = {base64.b64encode(data).decode(): desc for data, desc in PICS.values()}
FOUND = "1. [ddg] Gato laranja\nhttps://img.org/gato.png\n\n2. [ddg] Gato fofo\nhttps://img.org/cao.png"


def with_describer(replies):
    """Roteiro do agente + a chamada isolada (sem tools) que descreve cada imagem (pela imagem recebida)."""
    replies = list(replies)

    def script(body):
        if "tools" not in body:
            return BY_DATA.get(body["messages"][0]["images"][0], "Uma imagem.")
        return replies.pop(0) if replies else "(roteiro esgotado)"
    return script


DOG = base64.b64encode(PICS["https://img.org/cao.png"][0]).decode()


def judge(body):
    """As chamadas estruturadas com a imagem: o juiz (E11: olha a imagem e devolve o checklist; reprova o cachorro num
    pedido de gato) e as respostas às perguntas do view_image."""
    if body["format"] == server.ASK_SCHEMA:
        return {"respostas": ["Sim, um gato laranja deitado."]}
    if body["messages"][0]["images"] == [DOG]:
        return {"itens": [{"item": "um gato", "presente": False, "evidencia": "é um cachorro marrom"},
                          {"item": "foto", "presente": True, "evidencia": "fotografia de jardim"}]}
    return {"itens": [{"item": "um gato", "presente": True, "evidencia": "gato laranja no sofá"}]}


@requires_playwright
class VisionE2E(E2ETestCase):
    def setUp(self):
        super().setUp()
        web._image_cache.clear()
        server._describe_cache.clear()
        server._judge_cache.clear()
        server._ask_cache.clear()
        for name, value in (("_request", lambda url, *a, **k: ("image/png", "utf-8", PICS.get(url, (_png(9, 9),))[0])),
                            ("search_images", lambda *a, **k: FOUND)):
            p = mock.patch.object(web, name, side_effect=value)
            p.start()
            self._closers.append(p.stop)

    def send(self, text, wait_for):
        self.page.fill("#input", text)
        self.page.click("#send")
        self.page.wait_for_selector(f".msg.assistant:has-text('{wait_for}')")
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")

    def hidden(self, locator):
        return locator.evaluate("e => getComputedStyle(e).display") == "none"

    def test_the_judge_rejects_the_first_image_and_the_model_finds_another(self):
        self.start(with_describer([tool_call("search_images", query="gato"),
                                   tool_call("show_image", url="https://img.org/cao.png"),     # sem olhar: escolheu errado
                                   "Pronto, aí está o gato. primeira",
                                   tool_call("search_images", query="orange cat"),
                                   tool_call("view_image", url="https://img.org/gato.png", perguntas=["tem um gato?"]),
                                   "Aqui está o gato: ![gato](https://img.org/gato.png)"]),
                   capabilities=("completion", "vision", "tools"))
        self.ollama.structured_reply = judge
        server.WEB = True                                    # o HarnessServer restaura no stop
        self.send("mostra um gato", "Aqui está o gato")

        def check():
            for name, n in (("view_image", 1), ("review_images", 1), ("search_images", 2), ("show_image", 1)):
                blocks = self.page.locator("details.tool", has=self.page.locator("summary", has_text=re.compile("^" + name)))
                self.assertEqual(blocks.count(), n, name)
                self.assertTrue(self.hidden(blocks.first), name)
            wrong = self.page.locator(".chat-row", has_text="primeira")
            self.assertEqual(wrong.count(), 1)
            self.assertTrue(self.hidden(wrong.first))
            figs = self.page.locator("figure.chat-img")
            self.assertEqual(figs.count(), 1)                                    # a figura do show_image reprovado
            self.assertEqual(figs.first.get_attribute("data-url"), "https://img.org/cao.png")
            self.assertTrue(self.hidden(figs.first))
            final = self.page.locator(".chat-row", has_text="Aqui está o gato").first
            self.assertTrue(final.is_visible())
            visible_rows = self.page.locator(".chat-row:not(.superseded):not(.narration)")
            self.assertEqual(visible_rows.count(), 1)                            # só a resposta final, com o gato
            # o que o modelo de visão viu, com a avaliação, fica visível (com as pesquisas ocultas)
            seen = self.page.locator("details.seen")
            self.assertEqual(seen.count(), 2)                                    # a conferência e o view_image
            bad, good = seen.nth(0), seen.nth(1)
            self.assertTrue(bad.is_visible())
            self.assertEqual(bad.locator("summary").get_attribute("title"), "https://img.org/cao.png")
            self.assertIn("Um cachorro marrom num jardim.", bad.inner_text())
            self.assertEqual(bad.locator("p.verdict.bad").inner_text(),
                             "✗ Não combina com o pedido: falta: um gato (é um cachorro marrom).")
            # o checklist do juiz, item a item, com a evidência vista na imagem (E11)
            items = bad.locator("ul.checks li")
            self.assertEqual(items.all_inner_texts(), ["✗ um gato — é um cachorro marrom", "✓ foto — fotografia de jardim"])
            self.assertEqual([items.nth(i).get_attribute("class") for i in range(2)], ["bad", "ok"])
            self.assertEqual(good.locator("ul.checks li.ok").inner_text(), "✓ um gato — gato laranja no sofá")
            self.assertEqual(good.locator("dl.seen-qa").inner_text().split("\n"), ["P: tem um gato?", "R: Sim, um gato laranja deitado."])
            self.assertEqual(bad.locator("dl.seen-qa").count(), 0)
            self.assertNotIn("Checklist do sistema", good.inner_text())        # os cabeçalhos não aparecem como texto
            self.assertNotIn("Perguntas sobre", good.inner_text())
            self.assertTrue(bad.locator("summary").inner_text().startswith("👁 ✗ O modelo viu: Um cachorro"))
            self.assertEqual(good.locator("p.verdict.ok").inner_text(), "✓ Combina com o pedido")
            self.assertNotIn("O usuário NÃO vê", good.inner_text())

        check()
        agent_reqs = [r for r in self.ollama.requests if "tools" in r]
        self.assertEqual(len(agent_reqs), 6)
        self.assertFalse(any(m.get("images") for r in agent_reqs for m in r["messages"]))   # o agente só recebe texto
        self.assertEqual(len(self.ollama.structured), 3)                         # o juiz (conferência e view_image) e a pergunta
        self.assertTrue(all(b["messages"][0]["images"] for b in self.ollama.structured))   # todos olham a imagem
        self.page.reload()
        self.page.wait_for_selector(".msg.assistant:has-text('Aqui está o gato')")
        check()
        # com "Mostrar pesquisas", a resposta trocada e a figura reprovada voltam, apagadas
        self.page.evaluate("document.body.classList.add('show-research')")
        self.assertTrue(self.page.locator(".chat-row.superseded", has_text="primeira").first.is_visible())
        self.assertTrue(self.page.locator("figure.chat-img.rejected").first.is_visible())

    def test_accepted_images_show_what_the_model_saw_without_another_bubble(self):
        self.start(with_describer(["Veja: ![gato](https://img.org/gato.png)"]), capabilities=("completion", "vision", "tools"))
        self.ollama.structured_reply = judge
        server.WEB = True
        self.send("mostra um gato como https://img.org/gato.png", "Veja")
        self.assertEqual(self.page.locator(".chat-row").count(), 1)
        self.assertEqual(self.page.locator(".chat-row.superseded").count(), 0)
        self.assertEqual(len([r for r in self.ollama.requests if "tools" in r]), 1)   # sem rodada extra
        # a URL veio do próprio usuário: descrita, mas não julgada
        self.assertEqual(self.page.locator("details.seen").count(), 1)
        self.assertEqual(self.page.locator("details.seen p.verdict").count(), 0)

    def test_research_narration_is_hidden_but_command_text_is_not(self):
        self.start([tool_call("run_command", content="Vou listar os arquivos.", command="ls"),
                    tool_call("search_images", content="Oops, a primeira veio errada; vou buscar outra.", query="gato"),
                    "Aqui: ![g](https://img.org/gato.png)"], auto_approve=True)
        server.WEB = True
        self.send("lista os arquivos e mostra um gato", "Aqui:")

        def check():
            narration = self.page.locator(".chat-row", has_text="vou buscar outra")
            self.assertEqual(narration.count(), 1)
            self.assertTrue(self.hidden(narration.first))
            self.assertIn("narration", narration.first.get_attribute("class"))
            self.assertTrue(self.page.locator(".chat-row", has_text="Vou listar os arquivos").first.is_visible())
            self.assertTrue(self.page.locator(".chat-row", has_text="Aqui:").first.is_visible())

        check()
        self.page.reload()
        self.page.wait_for_selector(".msg.assistant:has-text('Aqui:')")
        check()
        self.page.evaluate("document.body.classList.add('show-research')")
        self.assertTrue(self.page.locator(".chat-row.narration").first.is_visible())


if __name__ == "__main__":
    unittest.main()
