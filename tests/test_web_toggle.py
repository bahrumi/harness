"""Botão 🌐: a internet do agente pode ser desligada pela interface (settings.json `web`)."""
import http.client
import json
import unittest
from unittest import mock

import server
import web

from tests.e2e.fixture import FakeOllama, HarnessServer, E2ETestCase, requires_playwright

WEB_TOOLS = {"web_search", "fetch_url", "search_images", "show_image", "view_image"}


class RequestGuardTests(unittest.TestCase):
    def test_nothing_leaves_when_off(self):
        with mock.patch.object(web, "internet_enabled", lambda: False), \
                mock.patch.object(web._opener, "open") as direct, mock.patch.object(web._tor_opener, "open") as tor:
            for force_tor in (False, True):
                with self.assertRaisesRegex(web.WebError, "internet do agente está desligada"):
                    web._request("https://example.org/", "text/html", force_tor=force_tor)
            direct.assert_not_called()
            tor.assert_not_called()


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.ollama = FakeOllama(lambda body: "Oi.").start()
        self.addCleanup(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url).start()
        self.addCleanup(self.srv.stop)
        server.WEB = True                                   # o HarnessServer restaura no stop
        self.port = int(self.srv.url.rsplit(":", 1)[1])

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw

    def tools(self):
        return {t["function"]["name"] for t in self.ollama.requests[-1]["tools"]}

    def test_toggle(self):
        sid = json.loads(self.req("POST", "/api/sessions", {})[1])["id"]
        self.req("POST", f"/api/sessions/{sid}/chat", {"message": "oi"})
        self.assertTrue(WEB_TOOLS & self.tools())
        status, raw = self.req("PUT", "/api/settings", {"web": False})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)["web"])
        self.req("POST", f"/api/sessions/{sid}/chat", {"message": "oi de novo"})
        self.assertFalse(WEB_TOOLS & self.tools())
        self.assertEqual(self.req("GET", "/api/image?u=https%3A%2F%2Fexample.org%2Fa.png")[0], 403)
        self.assertEqual(self.req("PUT", "/api/settings", {"web": "nao"})[0], 400)
        self.req("PUT", "/api/settings", {"web": True})
        self.req("POST", f"/api/sessions/{sid}/chat", {"message": "e agora"})
        self.assertTrue(WEB_TOOLS & self.tools())


@requires_playwright
class ButtonE2E(E2ETestCase):
    def test_button_toggles_and_persists(self):
        page = self.start(["Oi"])
        server.WEB = True                                   # o fixture desliga; o HarnessServer restaura no stop
        page.reload()
        page.wait_for_selector("#webBtn.on")
        page.click("#webBtn")
        page.wait_for_selector("#webBtn.off")
        self.assertFalse(server.SETTINGS.web)
        self.assertEqual(page.get_attribute("#webBtn", "aria-pressed"), "false")
        page.reload()
        page.wait_for_selector("#webBtn.off")
        page.click("#webBtn")
        page.wait_for_selector("#webBtn.on")
        self.assertTrue(server.SETTINGS.web)


if __name__ == "__main__":
    unittest.main()
