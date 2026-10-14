"""E2E (E8): no diálogo de perfis, o seletor do modelo do agente só lista modelos com tools e o do modelo de imagem só
os com visão; um modelo já salvo fora do filtro aparece marcado, e o servidor recusa o que não serve."""
import unittest

import server

from .fixture import E2ETestCase, requires_playwright

MODELS = ["agente:1", "olho:1", "visto:1", "embed:1", "estranho:1"]
CAPS = {"agente:1": ["completion", "tools"], "olho:1": ["completion", "vision"], "visto:1": ["completion", "tools", "vision"],
        "embed:1": ["embedding"], "estranho:1": None}


@requires_playwright
class ProfileModelsE2E(E2ETestCase):
    def options(self, sel):
        return self.page.eval_on_selector_all(f"{sel} option", "os => os.map(o => [o.value, o.textContent])")

    def open_editor(self, name):
        self.page.click("#profBtn")
        self.page.locator(".prof-item", has_text=name).locator("button", has_text="Editar").click()
        self.page.wait_for_function("document.querySelectorAll('#profVision option').length > 2")

    def test_selectors_filter_by_capability_and_keep_saved_models(self):
        self.start(["Oi"], models=MODELS, model_caps=CAPS)
        server.PROFILES.save("Luna", model="embed:1", vision_model="sumiu:1")   # gravado à mão: fora dos filtros
        self.open_editor("Luna")
        agent_opts = dict(self.options("#profModel"))
        self.assertEqual(set(agent_opts), {"", "agente:1", "visto:1", "estranho:1", "embed:1"})
        self.assertEqual(agent_opts["visto:1"], "visto:1 · vê imagens")
        self.assertEqual(agent_opts["estranho:1"], "estranho:1 (capacidades desconhecidas)")
        self.assertEqual(agent_opts["embed:1"], "embed:1 (sem tools)")
        vision_opts = dict(self.options("#profVision"))
        self.assertEqual(set(vision_opts), {"", "olho:1", "visto:1", "estranho:1", "sumiu:1"})
        self.assertEqual(vision_opts[""], "Nenhum (o agente vê, se puder)")
        self.assertEqual(vision_opts["sumiu:1"], "sumiu:1 (não instalado)")
        self.assertEqual(self.page.input_value("#profModel"), "embed:1")
        self.assertEqual(self.page.input_value("#profVision"), "sumiu:1")
        self.assertIn("não aceita ferramentas", self.page.text_content("#profModelHint"))
        self.assertIn("não está instalado", self.page.text_content("#profVisionHint"))

        # salvar com o modelo sem tools: o servidor recusa e a mensagem aparece
        self.page.select_option("#profVision", "olho:1")
        self.page.click("#profSave")
        self.page.wait_for_selector("#profMsg:has-text('não aceita ferramentas')")
        self.assertEqual(server.PROFILES.model("Luna"), "embed:1")

        self.page.select_option("#profModel", "agente:1")
        self.assertIn("8 GB de VRAM", self.page.text_content("#profVisionHint"))
        self.page.click("#profSave")
        self.page.wait_for_selector("#profList:not([hidden])")
        self.assertEqual((server.PROFILES.model("Luna"), server.PROFILES.vision_model("Luna")), ("agente:1", "olho:1"))
        self.assertIn("imagens: olho:1", self.page.text_content(".prof-item"))

        # "Nenhum" apaga o modelo de imagem
        self.page.locator(".prof-item", has_text="Luna").locator("button", has_text="Editar").click()
        self.page.wait_for_function("document.querySelector('#profVision').value === 'olho:1'")
        self.page.select_option("#profVision", "")
        self.page.click("#profSave")
        self.page.wait_for_selector("#profList:not([hidden])")
        self.assertEqual(server.PROFILES.vision_model("Luna"), "")


if __name__ == "__main__":
    unittest.main()
