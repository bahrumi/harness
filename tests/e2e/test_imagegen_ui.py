"""E2E (E12): o modelo chama generate_image, a figura aparece na conversa (servida pela rota da sessão, nunca pela
internet) e continua lá ao recarregar; o painel ⚙ testa a conexão com o ComfyUI, lista os checkpoints e grava."""
import json

import imagegen
import server

from .fixture import E2ETestCase, FakeComfy, requires_playwright, tiny_png

PROMPT = "an astronaut cat floating in space, digital painting, soft rim light, highly detailed"


def tool_call(name, content="", **args):
    return {"message": {"content": content, "tool_calls": [{"function": {"name": name, "arguments": args}}]}}


@requires_playwright
class ImageGenE2E(E2ETestCase):
    def start_with_comfy(self, script, enabled=True):
        self.comfy = FakeComfy(checkpoints=("sd_xl_base_1.0.safetensors", "juggernaut.safetensors"), image=tiny_png(96, 64)).start()
        self._closers.append(self.comfy.stop)
        page = self.start(script)
        imagegen.COMFYUI_URL = self.comfy.url                     # o HarnessServer restaura no stop
        server.SETTINGS.update({"imagegen": {"enabled": enabled, "checkpoint": "sd_xl_base_1.0.safetensors"}})
        return page

    def figure_ok(self):
        fig = self.page.locator("figure.chat-img.generated")
        self.assertEqual(fig.count(), 1)
        self.page.wait_for_function("() => { const i = document.querySelector('figure.chat-img.generated img');"
                                    " return i && i.complete && i.naturalWidth === 96; }")
        src = fig.locator("img").get_attribute("src")
        self.assertRegex(src, r"^/api/sessions/[^/]+/generated/\d{8}-\d{6}-an-astronaut-cat-floating-in-space\.png$")
        self.assertTrue(fig.is_visible())
        summary = fig.locator("summary")
        self.assertIn("imagens-geradas/", summary.inner_text())
        self.assertIn("96x64", summary.inner_text())
        self.assertFalse(fig.locator(".gen-prompt").is_visible())         # o prompt fica recolhido
        summary.click()
        self.assertEqual(fig.locator(".gen-prompt").inner_text(), PROMPT)
        # o bloco da tool é uma ação visível (não é pesquisa oculta)
        block = self.page.locator("details.tool", has=self.page.locator("summary", has_text="generate_image"))
        self.assertEqual(block.count(), 1)
        self.assertTrue(block.is_visible())
        self.assertNotIn("research", block.get_attribute("class"))

    def test_model_generates_and_the_figure_stays_after_reload(self):
        self.start_with_comfy([tool_call("generate_image", prompt=PROMPT), "Pronto: gerei o gato astronauta."])
        self.page.fill("#input", "desenhe um gato astronauta")
        self.page.click("#send")
        self.page.wait_for_selector(".msg.assistant:has-text('gato astronauta')")
        self.page.wait_for_function("document.querySelector('#send') && !document.querySelector('#send').disabled")
        self.figure_ok()
        self.assertEqual(self.comfy.prompts[0]["prompt"]["6"]["inputs"]["text"], PROMPT)
        self.page.reload()
        self.page.wait_for_selector(".msg.assistant:has-text('gato astronauta')")
        self.figure_ok()

    def test_settings_panel(self):
        self.start_with_comfy([], enabled=False)
        self.page.click("#cfgBtn")
        self.page.wait_for_selector("#cfgDlg[open]")
        self.page.wait_for_function("() => document.querySelector('#igWidth').value === '1024'")
        self.assertFalse(self.page.is_checked("#igEnabled"))
        self.assertEqual(self.page.text_content("#igUrl"), self.comfy.url)
        self.page.click("#igTest")
        self.page.wait_for_selector("#igMsg.ok")
        self.assertIn("2 checkpoint(s)", self.page.text_content("#igMsg"))
        options = self.page.eval_on_selector_all("#igCheckpoint option", "os => os.map(o => o.value)")
        self.assertEqual(options, ["", "juggernaut.safetensors", "sd_xl_base_1.0.safetensors"])
        self.assertEqual(self.page.input_value("#igCheckpoint"), "sd_xl_base_1.0.safetensors")
        self.page.check("#igEnabled")
        self.page.select_option("#igCheckpoint", "juggernaut.safetensors")
        self.page.fill("#igSteps", "30")
        self.page.fill("#igCfg", "5.5")
        self.page.click("#igSave")
        self.page.wait_for_selector("#igMsg.ok:has-text('Salvo.')")
        ig = server.SETTINGS.imagegen
        self.assertEqual((ig["enabled"], ig["checkpoint"], ig["steps"], ig["cfg"]), (True, "juggernaut.safetensors", 30, 5.5))
        self.assertEqual(json.loads(server.SETTINGS.path.read_text())["imagegen"]["checkpoint"], "juggernaut.safetensors")
        self.page.fill("#igWidth", "1000")                                   # o servidor valida (400 em português)
        self.page.click("#igSave")
        self.page.wait_for_selector("#igMsg.bad")
        self.assertIn("múltiplo de 64", self.page.text_content("#igMsg"))
        self.assertEqual(server.SETTINGS.imagegen["width"], 1024)
        imagegen.COMFYUI_URL = "http://10.0.0.5:8188"                         # fora do loopback: recusado
        self.page.click("#igTest")
        self.page.wait_for_selector("#igMsg.bad")
        self.assertIn("ComfyUI inacessível", self.page.text_content("#igMsg"))
