import base64
import http.client
import json
import struct
import tempfile
import threading
import unittest
from unittest import mock
from http.server import ThreadingHTTPServer
from pathlib import Path

import profiles
import server


def png_data_url(w=8, h=8):
    raw = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 8
    return "data:image/png;base64," + base64.b64encode(raw).decode()


class ProfilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = profiles.Profiles(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_names_cannot_escape_the_profiles_folder(self):
        for bad in ("", "..", ".", "../x", "a/b", "a\\b", "x" * 41, "nome.", ".oculto", "a\x00b", None, 5):
            with self.assertRaises(profiles.ProfileError, msg=repr(bad)):
                self.p.save(bad, personality="x")
        self.assertEqual(self.p.personality("../../etc/passwd"), "")
        self.p.save("  Padded  ", personality="x")                                     # espaços nas pontas são removidos
        self.assertEqual([p["id"] for p in self.p.list()], ["Padded"])
        self.assertEqual(list(Path(self.tmp.name).parent.glob("x")), [])

    def test_two_separate_files_and_only_personality_goes_to_the_model(self):
        self.p.save("Luna", personality="  Fale como pirata.\n", avatar=png_data_url())
        d = Path(self.tmp.name) / "Luna"
        self.assertEqual(sorted(f.name for f in d.iterdir()), ["avatar.png", "personality.md"])
        self.assertEqual(self.p.personality("Luna"), "Fale como pirata.")
        self.assertEqual(self.p.list()[0]["avatar"], True)
        (d / "personality.md").write_text("Editado à mão.", encoding="utf-8")       # o arquivo pode ser editado fora da UI
        self.assertEqual(self.p.personality("Luna"), "Editado à mão.")

    def test_save_keeps_what_is_not_sent_and_none_removes(self):
        self.p.save("Luna", personality="a", avatar=png_data_url(), original=png_data_url(20, 10))
        self.p.save("Luna", personality="b")                                          # avatar e original ficam
        got = self.p.get("Luna")
        self.assertEqual((got["personality"], got["avatar"], got["original"]), ("b", True, True))
        self.p.save("Luna", avatar=None)
        got = self.p.get("Luna")
        self.assertEqual((got["personality"], got["avatar"], got["original"]), ("b", False, True))

    def test_images_are_validated_by_content(self):
        html = "data:image/png;base64," + base64.b64encode(b"<html><script>alert(1)</script></html>").decode()
        big = "data:image/png;base64," + base64.b64encode(png_data_url().encode() * 100000).decode()
        for bad in (html, big, "http://x/a.png", "data:image/gif;base64,R0lGOD", "data:text/html;base64,PGI+", "", 5, [], {}):
            with self.assertRaises(profiles.ProfileError, msg=str(bad)[:30]):
                self.p.save("Luna", avatar=bad)
        self.assertIsNone(self.p.get("Luna"))                                         # nada foi criado pela falha

    def test_new_profile_gets_an_empty_personality_file_and_delete_works(self):
        self.p.save("Zé")
        self.assertEqual(self.p.get("Zé")["personality"], "")
        with self.assertRaises(profiles.ProfileError):
            self.p.save("Zé", personality="x" * (profiles.MAX_PERSONALITY + 1))
        self.p.delete("Zé")
        self.assertEqual(self.p.list(), [])
        with self.assertRaises(profiles.ProfileError):
            self.p.delete("Zé")


class OllamaThinkParamTests(unittest.TestCase):
    def sent_think(self, think):
        captured = {}

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def __iter__(self): return iter([b'{"message":{"content":"x"}}\n'])

        def fake_urlopen(req, timeout=None):
            captured["body"] = json.loads(req.data)
            return Resp()
        with mock.patch.object(server.urllib.request, "urlopen", fake_urlopen):
            list(server.ollama_stream("m", think)([{"role": "user", "content": "x"}], []))
        return captured["body"]["think"]

    def test_think_is_decided_per_request_and_falls_back_to_the_env_default(self):
        self.assertIs(self.sent_think(True), True)
        self.assertIs(self.sent_think(False), False)          # "desligado" na UI: manda false de verdade
        self.assertIs(self.sent_think(None), server.THINK)


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = server.PROFILES
        server.PROFILES = profiles.Profiles(cls.tmp.name)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        server.PROFILES = cls.old
        cls.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        h = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        c.putrequest(method, path, skip_host="Host" in h)
        for k, v in h.items():
            c.putheader(k, v)
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        return r.status, r.getheader("Content-Type"), r.read()

    def test_profile_crud_over_http(self):
        self.assertEqual(self.req("PUT", "/api/profiles/Luna", {"personality": "Seja gentil.", "avatar": png_data_url()})[0], 200)
        status, _, body = self.req("GET", "/api/profiles")
        self.assertEqual([p["id"] for p in json.loads(body)["profiles"]], ["Luna"])
        status, ctype, body = self.req("GET", "/api/profiles/Luna/avatar")
        self.assertEqual((status, ctype), (200, "image/png"))
        self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertEqual(json.loads(self.req("GET", "/api/profiles/Luna")[2])["personality"], "Seja gentil.")
        self.assertEqual(self.req("PUT", "/api/profiles/..%2Fx", {"personality": "x"})[0], 400)
        self.assertEqual(self.req("PUT", "/api/profiles/Luna", {"avatar": "data:image/png;base64,AAAA"})[0], 400)
        self.assertEqual(self.req("GET", "/api/profiles/Nao")[0], 404)
        self.assertEqual(self.req("DELETE", "/api/profiles/Luna")[0], 200)
        self.assertEqual(self.req("GET", "/api/profiles/Luna/avatar")[0], 404)

    def test_other_sites_and_dns_rebinding_are_rejected(self):
        host = f"127.0.0.1:{self.port}"
        self.assertEqual(self.req("GET", "/api/config")[0], 200)
        self.assertEqual(self.req("GET", "/api/config", headers={"Origin": f"http://{host}"})[0], 200)
        for origin in ("http://evil.example", "null", "http://127.0.0.1:1"):
            self.assertEqual(self.req("PUT", "/api/profiles/X", {"personality": "x"}, {"Origin": origin})[0], 403, origin)
            self.assertEqual(self.req("POST", "/api/chat", {"messages": []}, {"Origin": origin})[0], 403, origin)
            self.assertEqual(self.req("DELETE", "/api/profiles/X", headers={"Origin": origin})[0], 403, origin)
        self.assertEqual(self.req("GET", "/api/config", headers={"Host": f"evil.example:{self.port}"})[0], 403)   # DNS rebinding
        self.assertEqual(self.req("GET", "/api/profiles/X", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.req("GET", "/api/config", headers={"Host": f"localhost:{self.port}"})[0], 200)
        self.assertEqual(self.req("GET", "/api/profiles")[0], 200)


if __name__ == "__main__":
    unittest.main()
