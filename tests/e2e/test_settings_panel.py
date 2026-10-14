"""E2E: o painel ⚙ (raciocínio, bypass, pesquisas e amostragem no servidor) e o cabeçalho enxuto em tela estreita."""
import json
import unittest

import server

from .fixture import E2ETestCase, requires_playwright

SAMP_KEYS = ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "repeat_penalty", "repeat_last_n")


@requires_playwright
class SettingsPanelE2E(E2ETestCase):
    def open_panel(self):
        self.page.click("#cfgBtn")
        self.page.wait_for_selector("#cfgDlg[open]")
        self.page.wait_for_function("() => document.querySelector('#samp_temperature') !== null")

    def values(self):
        return {k: self.page.input_value(f"#samp_{k}") for k in SAMP_KEYS}

    def test_gear_opens_panel_and_controls_left_the_header(self):
        self.start([])
        btn = self.page.locator("#cfgBtn")
        self.assertTrue(btn.get_attribute("title"))
        self.assertTrue(btn.get_attribute("aria-label"))
        for sel in ("#thinkMode", "#bypass", "#showResearch"):
            self.assertEqual(self.page.locator(f"header {sel}").count(), 0, sel)
            self.assertFalse(self.page.is_visible(sel))              # fechado, o diálogo esconde os controles
        self.open_panel()
        for sel in ("#thinkMode", "#bypass", "#showResearch", "#cfgDlg #sampGrid"):
            self.assertTrue(self.page.is_visible(sel), sel)
        self.page.keyboard.press("Escape")                           # Esc fecha
        self.page.wait_for_selector("#cfgDlg:not([open])", state="attached")
        self.open_panel()
        self.page.click("#cfgClose")
        self.page.wait_for_selector("#cfgDlg:not([open])", state="attached")

    def test_local_choices_persist_after_reload(self):
        self.start([])
        self.open_panel()
        self.page.select_option("#thinkMode", "off")
        self.page.check("#bypass")
        self.page.check("#showResearch")
        self.page.reload()
        self.page.click("#cfgBtn")
        self.page.wait_for_selector("#cfgDlg[open]")
        self.assertEqual(self.page.input_value("#thinkMode"), "off")
        self.assertTrue(self.page.is_checked("#bypass"))
        self.assertTrue(self.page.is_checked("#showResearch"))
        self.assertTrue(self.page.evaluate("document.body.classList.contains('show-research')"))

    def test_sampling_flow(self):
        self.start(["ok", "ok2"])
        self.open_panel()
        self.assertEqual(set(self.values().values()), {""})
        self.page.click("#sampThink")                                # atalho Qwen3 com raciocínio
        self.assertEqual(self.values()["temperature"], "0.6")
        self.assertEqual(self.values()["top_p"], "0.95")
        self.assertEqual(self.values()["top_k"], "20")
        self.assertEqual(self.values()["repeat_penalty"], "")
        self.page.click("#sampNoThink")
        self.assertEqual(self.values()["temperature"], "0.7")
        self.page.fill("#samp_presence_penalty", "0.5")
        self.page.click("#sampSave")
        self.page.wait_for_selector("#cfgMsg.ok")
        self.assertEqual(self.page.text_content("#cfgMsg"), "Salvo.")
        expected = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0, "presence_penalty": 0.5}
        self.assertEqual(server.SETTINGS.sampling, expected)
        self.assertEqual(json.loads(server.SETTINGS.path.read_text())["sampling"], expected)
        with self.page.expect_response("**/api/settings") as r:
            self.page.evaluate("fetch('/api/settings')")
        self.assertEqual(r.value.json()["sampling"], expected)

        self.page.reload()                                           # recarrega do servidor ao abrir
        self.open_panel()
        self.page.wait_for_function("() => document.querySelector('#samp_top_k').value === '20'")
        self.assertEqual(self.values()["presence_penalty"], "0.5")

        self.page.click("#cfgClose")                                 # chega ao Ollama no próximo chat
        self.page.fill("#input", "oi")
        self.page.click("#send")
        self.page.wait_for_function("document.querySelector('#send').textContent === 'Enviar'")
        opts = self.ollama.requests[-1]["options"]
        for k, v in expected.items():
            self.assertEqual(opts[k], v)

    def test_server_error_is_shown_and_clear_saves_empty(self):
        self.start([])
        self.open_panel()
        self.page.fill("#samp_temperature", "1.5")
        self.page.click("#sampSave")
        self.page.wait_for_selector("#cfgMsg.ok")
        self.assertEqual(server.SETTINGS.sampling, {"temperature": 1.5})
        self.page.evaluate("document.querySelector('#samp_top_p').removeAttribute('max')")
        self.page.fill("#samp_top_p", "7")                           # fora da faixa: o servidor recusa com 400
        self.page.click("#sampSave")
        self.page.wait_for_selector("#cfgMsg.bad")
        self.assertIn("top_p", self.page.text_content("#cfgMsg"))
        self.assertEqual(server.SETTINGS.sampling, {"temperature": 1.5})   # nada mudou
        self.page.click("#sampClear")
        self.assertEqual(set(self.values().values()), {""})
        self.page.click("#sampSave")
        self.page.wait_for_selector("#cfgMsg.ok")
        self.assertEqual(server.SETTINGS.sampling, {})
        self.assertEqual(json.loads(server.SETTINGS.path.read_text())["sampling"], {})

    def test_header_stays_within_two_lines_on_narrow_screens(self):
        self.start([])
        self.page.set_viewport_size({"width": 1280, "height": 800})
        head = lambda: self.page.evaluate("document.querySelector('header').getBoundingClientRect().height")
        one_line = head()
        self.assertEqual(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"), True)
        for width in (375, 600):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.assertLessEqual(head(), one_line * 2 + 1, f"cabeçalho com mais de 2 linhas em {width}px")
            self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width)
        self.page.set_viewport_size({"width": 1280, "height": 800})
        self.assertAlmostEqual(head(), one_line, delta=1)


if __name__ == "__main__":
    unittest.main()
