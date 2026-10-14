import base64
import http.client
import json
import struct
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import profiles
import server
import settings
import systemprompt
from agent import DEFAULT_SYSTEM_PROMPT


def png_data_url(w=8, h=8):
    raw = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 8
    return "data:image/png;base64," + base64.b64encode(raw).decode()


class FakeOllama(BaseHTTPRequestHandler):
    seen = []    # (modelo, foi_chamada_estruturada)
    systems = []  # prompt de sistema de cada chamada de chat

    def do_GET(self):
        body = json.dumps({"models": [{"name": "qwen3:8b"}, {"name": "hf.co/x/y:Q4_K_M"}]}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":                     # detecção de visão (E8): não é uma chamada de chat
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps({"capabilities": ["completion", "tools"]}).encode())
            return
        FakeOllama.seen.append((d["model"], "format" in d))
        if "format" not in d:
            FakeOllama.systems.append(d["messages"][0]["content"])
        content = '{"safe": true, "reason": "ok"}' if "format" in d else "Uma resposta qualquer."
        self.send_response(200); self.end_headers(); self.wfile.write((json.dumps({"message": {"content": content}}) + "\n").encode())

    def log_message(self, *a):
        pass


class SystemPromptFileTests(unittest.TestCase):
    def test_file_roundtrip_and_hand_editing(self):
        with tempfile.TemporaryDirectory() as d:
            sp = systemprompt.SystemPrompt(Path(d) / "sp.md")
            self.assertIsNone(sp.custom())
            sp.save("Meu prompt.", "padrão")
            self.assertEqual(sp.custom(), "Meu prompt.")
            sp.path.write_text("Editado à mão.", encoding="utf-8")
            self.assertEqual(sp.custom(), "Editado à mão.")
            sp.path.write_text("  \n ", encoding="utf-8")                      # arquivo em branco = padrão
            self.assertIsNone(sp.custom())
            sp.save("x", "padrão"); sp.save("  padrão  ", "padrão")             # igual ao padrão apaga
            self.assertFalse(sp.path.exists())
            sp.save("", "padrão")                                               # apagar de novo não dá erro
            for bad in (None, 5, "x" * (systemprompt.MAX_CHARS + 1)):
                with self.assertRaises(systemprompt.SystemPromptError):
                    sp.save(bad, "padrão")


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

    def test_model_file_is_validated_and_hand_editable(self):
        for ok in ("qwen3:8b", "hf.co/CCSSNE/DreamFast-qwen3-8b-heretic:Q4_K_M", "llama3.2:3b-instruct-q4_K_M", "meu_modelo"):
            self.p.save("Luna", model=ok)
            self.assertEqual(self.p.model("Luna"), ok)
        self.assertEqual((Path(self.tmp.name) / "Luna" / "model.txt").read_text(), "meu_modelo\n")
        for bad in ("a b", "../x", "x" * 201, "-x", "a;b", 5):
            with self.assertRaises(profiles.ProfileError, msg=str(bad)):
                self.p.save("Luna", model=bad)
        self.assertEqual(self.p.model("Luna"), "meu_modelo")
        (Path(self.tmp.name) / "Luna" / "model.txt").write_text("  qwen3:4b \n", encoding="utf-8")          # edição à mão
        self.assertEqual(self.p.model("Luna"), "qwen3:4b")
        (Path(self.tmp.name) / "Luna" / "model.txt").write_text("lixo com espaços\n", encoding="utf-8")      # conteúdo inválido: ignora
        self.assertEqual(self.p.model("Luna"), "")
        self.p.save("Luna", model=None)
        self.assertFalse((Path(self.tmp.name) / "Luna" / "model.txt").exists())
        self.assertEqual(self.p.model("../x"), "")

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
        with mock.patch.object(server, "ollama_open", fake_urlopen):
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
        cls.fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=cls.fake.serve_forever, daemon=True).start()
        cls.old_sp = server.SYSTEM_PROMPT
        server.SYSTEM_PROMPT = systemprompt.SystemPrompt(Path(cls.tmp.name) / "sp.md")
        cls.old_settings = server.SETTINGS                                      # sem Tor e sem depender do settings.json real
        server.SETTINGS = settings.Settings(Path(cls.tmp.name) / "settings.json", default_tor=False)
        cls.old_url = server.OLLAMA_URL
        server.OLLAMA_URL = f"http://127.0.0.1:{cls.fake.server_address[1]}"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.fake.shutdown()
        server.OLLAMA_URL = cls.old_url
        server.SETTINGS = cls.old_settings
        server.SYSTEM_PROMPT = cls.old_sp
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

    def test_installed_models_endpoint(self):
        status, _, body = self.req("GET", "/api/models")
        self.assertEqual(status, 200)
        caps = ["completion", "tools"]
        self.assertEqual(json.loads(body), {"models": ["hf.co/x/y:Q4_K_M", "qwen3:8b"], "default": server.MODEL,
                                            "capabilities": {"hf.co/x/y:Q4_K_M": caps, "qwen3:8b": caps}})
        old = server.OLLAMA_URL
        server.OLLAMA_URL = "http://127.0.0.1:1"                      # Ollama desligado
        try:
            data = json.loads(self.req("GET", "/api/models")[2])
        finally:
            server.OLLAMA_URL = old
        self.assertEqual(data["models"], [])
        self.assertIn("não consegui listar", data["error"])

    def test_profile_model_roundtrip_and_validation(self):
        heretic = "hf.co/DreamFast/qwen3-8b-heretic:Q4_K_M"
        self.assertEqual(self.req("PUT", "/api/profiles/Heretica", {"personality": "x", "model": heretic})[0], 200)
        self.assertEqual(json.loads(self.req("GET", "/api/profiles/Heretica")[2])["model"], heretic)
        self.assertEqual([p["model"] for p in json.loads(self.req("GET", "/api/profiles")[2])["profiles"] if p["id"] == "Heretica"], [heretic])
        for bad in ("modelo ruim!", "../x", "x" * 201, "-x", 5, ["a"]):
            self.assertEqual(self.req("PUT", "/api/profiles/Heretica", {"model": bad})[0], 400, str(bad))
        self.assertEqual(json.loads(self.req("GET", "/api/profiles/Heretica")[2])["model"], heretic)    # a falha não mudou nada
        self.assertEqual(self.req("PUT", "/api/profiles/Heretica", {"personality": "y"})[0], 200)       # sem o campo: mantém
        self.assertEqual(json.loads(self.req("GET", "/api/profiles/Heretica")[2])["model"], heretic)
        self.assertEqual(self.req("PUT", "/api/profiles/Heretica", {"model": ""})[0], 200)               # vazio: volta ao padrão
        self.assertEqual(json.loads(self.req("GET", "/api/profiles/Heretica")[2])["model"], "")
        self.req("DELETE", "/api/profiles/Heretica")

    def chat_models(self, profile=None):
        FakeOllama.seen.clear()
        body = {"model": "qwen3:8b", "messages": [{"role": "user", "content": "me conte uma coisa"}]}
        if profile:
            body["profile"] = profile
        self.req("POST", "/api/chat", body)
        return list(FakeOllama.seen)

    def test_chat_uses_the_profile_model(self):
        self.req("PUT", "/api/profiles/Luna", {"personality": "x", "model": "heretic:q4"})
        self.assertEqual(self.chat_models("Luna"), [("heretic:q4", False)])
        self.assertEqual(self.chat_models(None), [("qwen3:8b", False)])                                      # sem perfil: o padrão
        self.req("PUT", "/api/profiles/Sem", {"personality": "x"})
        self.assertEqual(self.chat_models("Sem"), [("qwen3:8b", False)])                                     # perfil sem modelo: o padrão
        self.req("DELETE", "/api/profiles/Luna"); self.req("DELETE", "/api/profiles/Sem")

    def test_side_model_follows_the_chat_model_unless_set_explicitly(self):
        self.assertEqual(server.side_model("heretic:q4"), "heretic:q4")      # validador: o mesmo modelo do chat
        with mock.patch.object(server, "VALIDATOR_MODEL_ENV", "juiz:1b"):    # escolha explícita vence
            self.assertEqual(server.side_model("heretic:q4"), "juiz:1b")

    def test_old_clients_sending_review_are_ignored(self):
        FakeOllama.seen.clear()
        status, _, raw = self.req("POST", "/api/chat", {"messages": [{"role": "user", "content": "oi"}], "review": True})
        events = [json.loads(x[5:]) for x in raw.decode().split("\n\n") if x.startswith("data:")]
        self.assertEqual(status, 200)
        self.assertEqual([e["type"] for e in events], ["usage", "delta", "message", "done"])   # sem review/status/erro
        self.assertEqual(FakeOllama.seen, [("qwen3:8b", False)])                              # nenhuma chamada extra

    def test_system_prompt_endpoint(self):
        get = lambda: json.loads(self.req("GET", "/api/system-prompt")[2])
        put = lambda body, headers=None: self.req("PUT", "/api/system-prompt", body, headers)
        first = get()
        self.assertEqual((first["custom"], first["prompt"], first["default"]), (False, DEFAULT_SYSTEM_PROMPT, DEFAULT_SYSTEM_PROMPT))
        status, _, body = put({"prompt": "Você é o Bob. Pasta: {workspace}"})
        self.assertEqual(status, 200)
        self.assertEqual((json.loads(body)["custom"], get()["prompt"]), (True, "Você é o Bob. Pasta: {workspace}"))
        self.assertTrue(Path(first["path"]).exists())
        put({"prompt": DEFAULT_SYSTEM_PROMPT})                                   # igual ao padrão: volta a seguir o padrão
        self.assertEqual((get()["custom"], Path(first["path"]).exists()), (False, False))
        put({"prompt": "x"}); put({"prompt": "   "})                             # vazio: também volta ao padrão
        self.assertEqual(get()["custom"], False)
        for bad in (5, None, ["a"], "x" * (systemprompt.MAX_CHARS + 1)):
            self.assertEqual(put({"prompt": bad})[0], 400, str(bad)[:20])
        self.assertEqual(put({"nada": 1})[0], 400)
        self.assertEqual(put({"prompt": "x"}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(get()["custom"], False)

    def test_chat_uses_the_global_prompt_and_appends_the_profile_personality(self):
        self.req("PUT", "/api/profiles/Luna", {"personality": "Fale como pirata."})
        put = lambda text: self.req("PUT", "/api/system-prompt", {"prompt": text})
        ask = lambda profile=None: (self.req("POST", "/api/chat", {"messages": [{"role": "user", "content": "oi"}], **({"profile": profile} if profile else {})}), FakeOllama.systems[-1])[1]
        put("PROMPT GLOBAL em {workspace}. Sem marcador de ambiente.")
        system = ask("Luna")
        self.assertTrue(system.startswith("PROMPT GLOBAL em "))
        self.assertNotIn("{workspace}", system)
        self.assertIn("## Ambiente (anexado pelo sistema)", system)               # sem {environment}: a data e o sistema entram mesmo assim
        self.assertIn("Data e hora atuais:", system)
        self.assertTrue(system.endswith("Fale como pirata."))                     # personalidade depois do prompt global
        self.assertLess(system.index("PROMPT GLOBAL"), system.index("Fale como pirata."))
        self.assertNotIn("EXECUTA tarefas", system)
        put("Outro prompt.\n{environment}")
        system = ask()
        self.assertNotIn("anexado pelo sistema", system)                          # com {environment}: no lugar marcado
        self.assertIn("Data e hora atuais:", system)
        self.assertNotIn("Fale como pirata.", system)                             # sem perfil: sem personalidade
        put("")                                                                   # volta ao padrão
        self.assertIn("EXECUTA tarefas", ask("Luna"))
        self.req("DELETE", "/api/profiles/Luna")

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
