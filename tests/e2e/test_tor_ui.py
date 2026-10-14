"""E2E: o botão 🧅 mostra o estado do Tor (desligado, inacessível, ligado) e o diálogo grava a configuração no servidor."""
import unittest

import server

from .fixture import E2ETestCase, FakeSocks, requires_playwright


@requires_playwright
class TorButtonE2E(E2ETestCase):
    def state(self, expected):
        self.page.wait_for_selector(f"#torBtn[data-state='{expected}']")
        return self.page.get_attribute("#torBtn", "title")

    def test_button_shows_the_state_and_the_dialog_saves_on_the_server(self):
        self.start([])                                            # Tor desligado e SOCKS numa porta fechada
        self.assertIn("desligado", self.state("off"))
        self.page.click("#torBtn")
        self.page.wait_for_selector("#torDlg[open]")
        self.assertTrue(self.page.is_disabled("#torCmds"))        # comandos via Tor só com o Tor ligado

        self.page.check("#torOn")                                 # liga, mas o Tor não está rodando
        self.assertIn("inacessível", self.state("down"))
        self.assertTrue(server.SETTINGS.tor)
        self.assertIn("não está acessível", self.page.text_content("#torState"))

        socks = FakeSocks().start()                               # um "Tor" que responde na porta SOCKS
        self._closers.append(socks.stop)
        server.SETTINGS.socks = socks.addr
        self.page.click("#torClose")
        self.page.click("#torBtn")
        self.assertIn("ligado", self.state("on"))
        self.assertIn(socks.addr, self.page.text_content("#torSocks"))

        self.page.check("#torCmds")
        self.page.wait_for_function("() => !document.querySelector('#torCmds').disabled && document.querySelector('#torCmds').checked")
        self.page.wait_for_timeout(200)
        self.assertTrue(server.SETTINGS.tor_commands)

        self.page.click("#torCheck")                              # o SOCKS falso recusa o CONNECT: a verificação falha
        self.page.wait_for_selector("#torMsg.bad")
        self.assertIn("✗", self.page.text_content("#torMsg"))
        self.assertTrue(any(e.get("host") == "check.torproject.org" for e in socks.log))

        self.page.uncheck("#torOn")
        self.assertIn("desligado", self.state("off"))
        self.assertFalse(server.SETTINGS.tor)
        self.assertTrue(self.page.is_disabled("#torCmds"))

        self.page.reload()                                        # o estado vem do servidor, não do navegador
        self.assertIn("desligado", self.state("off"))


if __name__ == "__main__":
    unittest.main()
