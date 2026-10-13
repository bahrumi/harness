"""E2E: AGENTS.md (botão no cabeçalho, diálogo de edição, tool project_notes, memória por pasta)."""
import time
import unittest
from pathlib import Path

from .fixture import E2ETestCase, requires_playwright


def notes_call(section, text):
    return {"content": "", "tool_calls": [{"function": {"name": "project_notes", "arguments": {"section": section, "text": text}}}]}


@requires_playwright
class AgentsMdE2E(E2ETestCase):
    def send(self, text, page=None):
        page = page or self.page
        page.fill("#input", text)
        page.click("#send")
        page.wait_for_function("document.querySelector('#send').textContent === 'Enviar'")

    def active(self, page=None):
        page = page or self.page
        page.wait_for_selector(".sess-item.active", state="attached")
        return page.get_attribute(".sess-item.active", "data-id")

    def folder(self, page=None):
        return Path(self.page.text_content("#sessFolder"))

    def new_session(self, folder=None):
        before = self.active()
        self.page.click("#newSess")
        self.page.wait_for_selector("#sessDlg[open]")
        if folder is not None:
            self.page.check("#sessFolderPick")
            self.page.fill("#sessFolderIn", str(folder))
        self.page.click("#sessCreate")
        self.page.wait_for_function("id => { const a = document.querySelector('.sess-item.active'); return a && a.dataset.id !== id; }", arg=before)
        self.page.wait_for_selector("#sessDlg:not([open])", state="attached")
        return self.active()

    def test_model_writes_notes_and_next_message_receives_them(self):
        self.start([notes_call("Como rodar e testar", "python3 -m unittest"), "anotei", "segunda"])
        self.active()
        folder = self.folder()
        self.page.wait_for_function("document.querySelector('#agentsBtn') && !document.querySelector('#agentsBtn').hidden")
        self.assertEqual(self.page.text_content("#agentsBtn").strip(), "AGENTS.md")
        self.send("anote como testar")
        self.assertIn("- python3 -m unittest", (folder / "AGENTS.md").read_text())
        self.page.wait_for_function("document.querySelector('#agentsBtn').textContent.includes('•')")
        # o bloco da tool fica visível (não é pesquisa)
        tool = self.page.locator("details.tool", has_text="project_notes")
        self.assertEqual(tool.count(), 1)
        self.assertTrue(tool.is_visible())
        # já no passo seguinte do mesmo turno, e na mensagem seguinte, o prompt de sistema traz o conteúdo
        system = lambda i: self.ollama.requests[i]["messages"][0]["content"]
        self.assertNotIn("AGENTS.md do projeto", system(0))
        self.assertIn("- python3 -m unittest", system(1))
        self.send("e agora?")
        sys2 = system(2)
        self.assertIn("## AGENTS.md do projeto", sys2)
        self.assertIn("- python3 -m unittest", sys2)

    def test_dialog_opens_edits_and_saves(self):
        self.start(lambda body: "ok")
        self.active()
        folder = self.folder()
        self.page.wait_for_function("!document.querySelector('#agentsBtn').hidden")
        self.page.click("#agentsBtn")
        self.page.wait_for_selector("#agentsDlg[open]")
        self.assertEqual(self.page.input_value("#agentsText"), "")
        self.assertIn("## Pendências", self.page.get_attribute("#agentsText", "placeholder"))
        self.assertEqual(self.page.text_content("#agentsPath"), str(folder / "AGENTS.md"))
        self.assertIn("todas as sessões que usam a mesma pasta", self.page.text_content("#agentsDlg"))
        self.page.screenshot(path=str(Path(self.srv.tmp.name) / "agents-dialog.png"))
        self.page.fill("#agentsText", "# AGENTS.md\n- <b>não é html</b>\n")
        self.page.click("#agentsSave")
        self.page.wait_for_selector("#agentsDlg:not([open])", state="attached")
        self.assertEqual((folder / "AGENTS.md").read_text(), "# AGENTS.md\n- <b>não é html</b>\n")
        self.assertIn("•", self.page.text_content("#agentsBtn"))
        # reabrir mostra o salvo; cancelar não grava
        self.page.click("#agentsBtn")
        self.page.wait_for_selector("#agentsDlg[open]")
        self.assertEqual(self.page.input_value("#agentsText"), "# AGENTS.md\n- <b>não é html</b>\n")
        self.page.fill("#agentsText", "mudei")
        self.page.click("#agentsCancel")
        self.assertEqual((folder / "AGENTS.md").read_text(), "# AGENTS.md\n- <b>não é html</b>\n")
        # esvaziar apaga o arquivo e o indicador some
        self.page.click("#agentsBtn")
        self.page.wait_for_selector("#agentsDlg[open]")
        self.page.fill("#agentsText", "")
        self.page.click("#agentsSave")
        self.page.wait_for_selector("#agentsDlg:not([open])", state="attached")
        self.assertFalse((folder / "AGENTS.md").exists())
        self.assertEqual(self.page.text_content("#agentsBtn").strip(), "AGENTS.md")

    def test_save_error_shows_in_dialog(self):
        self.start(lambda body: "ok")
        self.active()
        self.page.wait_for_function("!document.querySelector('#agentsBtn').hidden")
        self.page.click("#agentsBtn")
        self.page.wait_for_selector("#agentsDlg[open]")
        self.page.evaluate("document.querySelector('#agentsText').removeAttribute('maxlength')")
        self.page.fill("#agentsText", "x" * 50_001)
        self.page.click("#agentsSave")
        self.page.wait_for_function("document.querySelector('#agentsMsg').textContent.includes('grande demais')")
        self.assertTrue(self.page.is_visible("#agentsDlg"))

    def test_same_folder_shares_and_other_folder_does_not(self):
        self.start(lambda body: "ok")
        a = self.active()
        folder = self.folder()
        (folder / "AGENTS.md").write_text("# AGENTS.md\n- compartilhado\n")
        b = self.new_session(folder)                       # mesma pasta
        self.assertEqual(self.folder(), folder)
        self.page.wait_for_function("document.querySelector('#agentsBtn').textContent.includes('•')")
        self.page.click("#agentsBtn")
        self.page.wait_for_selector("#agentsDlg[open]")
        self.assertIn("- compartilhado", self.page.input_value("#agentsText"))
        self.page.click("#agentsCancel")
        self.send("oi")
        self.assertIn("- compartilhado", self.ollama.requests[-1]["messages"][0]["content"])
        c = self.new_session()                             # pasta nova: não vê
        self.assertNotEqual(self.folder(), folder)
        self.page.wait_for_function("document.querySelector('#agentsBtn').textContent.trim() === 'AGENTS.md'")
        self.send("oi")
        self.assertNotIn("compartilhado", self.ollama.requests[-1]["messages"][0]["content"])
        # voltar para a primeira sessão: o indicador acompanha
        self.page.click(f'.sess-item[data-id="{a}"] .sess-open')
        self.page.wait_for_function("document.querySelector('#agentsBtn').textContent.includes('•')")
        self.page.click(f'.sess-item[data-id="{c}"] .sess-open')
        self.page.wait_for_function("document.querySelector('#agentsBtn').textContent.trim() === 'AGENTS.md'")


if __name__ == "__main__":
    unittest.main()
