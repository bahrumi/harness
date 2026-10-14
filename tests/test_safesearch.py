"""Busca segura (SafeSearch): configuração no settings.json e parâmetros mandados ao DuckDuckGo e ao Bing."""
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import web
from settings import Settings, SettingsError

DDG_JSON = json.dumps({"results": [{"image": "https://a.org/x.jpg", "thumbnail": "https://t.org/x.jpg",
                                     "title": "X", "width": 800, "height": 600, "url": "https://a.org/p"}]})


class SettingTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "settings.json"
        self.s = Settings(self.path)

    def test_default_on_and_toggle(self):
        self.assertTrue(self.s.safe_search)
        self.assertTrue(self.s.get()["safe_search"])
        self.assertFalse(self.s.update({"safe_search": False})["safe_search"])
        self.assertFalse(self.s.safe_search)
        self.assertFalse(json.loads(self.path.read_text())["safe_search"])
        self.assertTrue(self.s.tor)                                   # as outras chaves ficam como estavam

    def test_invalid_value_is_refused(self):
        with self.assertRaises(SettingsError):
            self.s.update({"safe_search": "off"})
        self.path.write_text('{"safe_search": "nao"}')                # editado à mão: inválido vale o padrão
        self.assertTrue(self.s.safe_search)


class ParamTests(unittest.TestCase):
    def run_with(self, safe, fn):
        urls, posts = [], []

        def fake_get(url, accept="", data=None, **kw):
            urls.append(url)
            posts.append(data)
            if "i.js" in url:
                return "application/json", DDG_JSON
            if "duckduckgo.com/?" in url:
                return "text/html", 'vqd="4-123"'
            return "text/html", ""
        with mock.patch.object(web, "safe_search", lambda: safe), mock.patch.object(web, "_get", side_effect=fake_get):
            try:
                fn()
            except web.WebError:
                pass
        return [urllib.parse.parse_qs(urllib.parse.urlsplit(u).query) for u in urls], posts

    def test_ddg_images(self):
        for safe, page_kp, p in ((True, "-1", "1"), (False, "-2", "-1")):
            qs, _ = self.run_with(safe, lambda: web._ddg_images("gato", 3))
            self.assertEqual(qs[0]["kp"], [page_kp])
            self.assertEqual(qs[1]["p"], [p])

    def test_bing_images(self):
        for safe, adlt in ((True, "moderate"), (False, "off")):
            qs, _ = self.run_with(safe, lambda: web._web_images("gato", 3))
            self.assertEqual(qs[0]["adlt"], [adlt])

    def test_ddg_text_search(self):
        for safe, kp in ((True, "-1"), (False, "-2")):
            _, posts = self.run_with(safe, lambda: web.search("gato"))
            self.assertEqual(posts[0]["kp"], kp)


if __name__ == "__main__":
    unittest.main()
