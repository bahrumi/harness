"""E12: geração de imagens pelo ComfyUI local (imagegen.py, a tool generate_image, as rotas e as configurações).

O ComfyUI é um servidor HTTP falso (tests/e2e/fixture.FakeComfy) que imita /prompt, /history, /view, /free,
/interrupt, /queue e /models/checkpoints; o Ollama é o falso de sempre, com /api/ps e o descarregamento."""
import base64
import http.client
import json
import socket
import time
import unittest
from pathlib import Path
from unittest import mock

import agent
import imagegen
import settings

try:
    from e2e.fixture import FakeComfy, FakeOllama, HarnessServer, closed_port, tiny_png          # unittest discover -s tests
except ImportError:
    from tests.e2e.fixture import FakeComfy, FakeOllama, HarnessServer, closed_port, tiny_png    # python3 -m unittest tests.test_imagegen

import server

CKPT = "sd_xl_base_1.0.safetensors"
CFG = {k: d for k, (d, _) in settings.IMAGEGEN.items()} | {"checkpoint": CKPT}


def call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


class CheckUrlTests(unittest.TestCase):
    def test_loopback_is_accepted(self):
        for url in ("http://127.0.0.1:8188", "http://localhost:8188/", "http://[::1]:8188", "https://127.0.0.2:9000"):
            self.assertTrue(imagegen.check_url(url).startswith(("http://", "https://")), url)

    def test_anything_else_is_refused(self):
        for url in ("http://192.168.0.10:8188", "http://example.com:8188", "http://127.0.0.1.evil.com:8188",
                    "http://user:pw@127.0.0.1:8188", "ftp://127.0.0.1:8188", "http://0.0.0.0:8188", "", "127.0.0.1:8188",
                    "http://[::ffff:8.8.8.8]:8188", "http://10.0.0.1"):
            with self.assertRaises(imagegen.ImageGenError, msg=url):
                imagegen.check_url(url)

    def test_client_refuses_a_remote_url_before_any_connection(self):
        with mock.patch.object(imagegen._opener, "open") as opened:
            with self.assertRaises(imagegen.ImageGenError) as cm:
                imagegen.ComfyClient("http://comfy.example.org:8188")
            opened.assert_not_called()
        self.assertIn("nesta máquina", str(cm.exception))


class ArgsTests(unittest.TestCase):
    def test_defaults_come_from_the_settings(self):
        p = imagegen.parse_args({"prompt": "  a red   fox  "}, CFG)
        self.assertEqual(p["prompt"], "a red fox")
        self.assertEqual((p["width"], p["height"], p["steps"], p["cfg"], p["checkpoint"]), (1024, 1024, 25, 6.5, CKPT))
        self.assertEqual((p["sampler"], p["scheduler"]), ("dpmpp_2m", "karras"))
        self.assertEqual(p["negative_prompt"], imagegen.DEFAULT_NEGATIVE)
        self.assertTrue(0 <= p["seed"] < 2 ** 32)

    def test_model_arguments(self):
        p = imagegen.parse_args({"prompt": "x", "width": "768", "height": 1344.0, "seed": 42, "negative_prompt": "blurry"}, CFG)
        self.assertEqual((p["width"], p["height"], p["seed"], p["negative_prompt"]), (768, 1344, 42, "blurry"))

    def test_invalid_arguments_have_clear_errors(self):
        cases = [({}, "prompt"), ({"prompt": " "}, "prompt"), ({"prompt": "x" * 3000}, "longo"),
                 ({"prompt": "x", "width": 1000}, "múltiplo de 64"), ({"prompt": "x", "height": 2048}, "entre 512 e 1536"),
                 ({"prompt": "x", "width": "grande"}, "inteiro"), ({"prompt": "x", "seed": -1}, "seed"),
                 ({"prompt": "x", "negative_prompt": 3}, "negative_prompt")]
        for args, part in cases:
            with self.assertRaises(imagegen.ImageGenError, msg=args) as cm:
                imagegen.parse_args(args, CFG)
            self.assertIn(part, str(cm.exception))

    def test_without_checkpoint_the_model_is_told_to_ask_the_user(self):
        with self.assertRaises(imagegen.ImageGenError) as cm:
            imagegen.parse_args({"prompt": "x"}, {**CFG, "checkpoint": ""})
        self.assertIn("painel ⚙", str(cm.exception))


class WorkflowTests(unittest.TestCase):
    P = {"prompt": 'a "quoted" cat\nwith a \\ backslash', "negative_prompt": "ugly", "width": 832, "height": 1216,
         "seed": 7, "steps": 30, "cfg": 4.5, "checkpoint": "flux1-dev.safetensors", "sampler": "euler", "scheduler": "simple"}

    def test_default_graph(self):
        g = imagegen.build_graph(self.P)
        self.assertEqual(g["4"]["inputs"]["ckpt_name"], "flux1-dev.safetensors")
        self.assertEqual(g["3"]["inputs"]["seed"], 7)
        self.assertEqual(g["3"]["inputs"]["sampler_name"], "euler")
        self.assertEqual(g["5"]["inputs"], {"width": 832, "height": 1216, "batch_size": 1})
        self.assertEqual(g["9"]["inputs"]["filename_prefix"], "harness")
        self.assertEqual(g["6"]["inputs"]["text"], self.P["prompt"])

    def test_markers_are_replaced_with_correct_types_and_escaping(self):
        wf = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}, masterpiece"}},
              "2": {"class_type": "EmptySD3LatentImage", "inputs": {"width": "{{width}}", "height": "{{ height }}"}},
              "3": {"class_type": "KSampler", "inputs": {"seed": "{{seed}}", "steps": "{{steps}}", "cfg": "{{cfg}}",
                                                         "list": ["{{negative_prompt}}", 1]}},
              "4": {"class_type": "UNETLoader", "inputs": {"unet_name": "{{checkpoint}}"}}}
        used = set()
        g = imagegen.fill_workflow(wf, self.P, used)
        self.assertEqual(g["1"]["inputs"]["text"], self.P["prompt"] + ", masterpiece")
        self.assertEqual(g["2"]["inputs"], {"width": 832, "height": 1216})              # números continuam números
        self.assertEqual(g["3"]["inputs"]["seed"], 7)
        self.assertEqual(g["3"]["inputs"]["cfg"], 4.5)
        self.assertEqual(g["3"]["inputs"]["list"], ["ugly", 1])
        self.assertEqual(g["4"]["inputs"]["unet_name"], "flux1-dev.safetensors")
        self.assertEqual(used, set(imagegen.MARKERS))
        self.assertEqual(wf["1"]["inputs"]["text"], "{{prompt}}, masterpiece")       # o original não muda
        sent = json.dumps({"prompt": g})                                                 # o que vai para o /prompt
        self.assertIn('a \\"quoted\\" cat\\nwith a \\\\ backslash', sent)
        self.assertEqual(json.loads(sent)["prompt"]["1"]["inputs"]["text"], self.P["prompt"] + ", masterpiece")

    def test_custom_file(self):
        with self.subTest("ausente"), mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertIsNone(imagegen.load_workflow(Path("/nao/existe.json")))
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "wf.json"
            for content, part in (("{nope", "JSON válido"), ('{"nodes": [], "links": []}', "Export (API)"),
                                  ('{"1": {"inputs": {}}}', "formato API"), ("[]", "formato API")):
                f.write_text(content)
                with self.assertRaises(imagegen.ImageGenError, msg=content) as cm:
                    imagegen.load_workflow(f)
                self.assertIn(part, str(cm.exception))
            f.write_text(json.dumps({"1": {"class_type": "X", "inputs": {"text": "{{promt}}"}}}))
            with self.assertRaises(imagegen.ImageGenError) as cm:
                imagegen.make_graph(self.P, f)
            self.assertIn("desconhecido", str(cm.exception))
            f.write_text(json.dumps({"1": {"class_type": "X", "inputs": {"text": "fixed"}}}))
            with self.assertRaises(imagegen.ImageGenError) as cm:
                imagegen.make_graph(self.P, f)
            self.assertIn("{{prompt}}", str(cm.exception))
            f.write_text(json.dumps({"1": {"class_type": "X", "inputs": {"text": "{{prompt}}", "seed": "{{seed}}"}}}))
            g, used, custom = imagegen.make_graph(self.P, f)
            self.assertTrue(custom)
            self.assertEqual(used, {"prompt", "seed"})
            self.assertEqual(g["1"]["inputs"], {"text": self.P["prompt"], "seed": 7})

    def test_file_names(self):
        import datetime
        now = datetime.datetime(2026, 10, 14, 15, 30, 12)
        self.assertEqual(imagegen.file_name("A red fox, in the snow!", ".png", now), "20261014-153012-a-red-fox-in-the-snow.png")
        self.assertEqual(imagegen.file_name("日本", ".jpg", now), "20261014-153012-imagem.jpg")
        self.assertRegex(imagegen.file_name("word " * 50, ".png", now), r"^20261014-153012-[a-z-]{1,40}\.png$")
        self.assertTrue(imagegen.NAME_RE.fullmatch(imagegen.file_name("Ação: café ☕", ".webp", now)))


class GenerateTests(unittest.TestCase):
    """imagegen.generate contra o ComfyUI falso: ordem das chamadas, erros, tempo esgotado e desconexão."""

    def setUp(self):
        self.comfy = FakeComfy().start()
        self.addCleanup(self.comfy.stop)
        self.client = imagegen.ComfyClient(self.comfy.url)
        self.p = imagegen.parse_args({"prompt": "a red fox", "seed": 5}, CFG)
        self.wf = Path("/nao/existe/imagegen_workflow.json")

    def run_gen(self, **kw):
        before = lambda: self.comfy.log.append(("OLLAMA", "unload"))
        return imagegen.generate(self.p, self.client, before=before, poll=0.01, sleep=time.sleep, workflow_path=self.wf, **kw)

    def test_full_flow_in_order(self):
        self.comfy.polls = 2
        data, info, used, custom = self.run_gen()
        self.assertEqual(data, self.comfy.image)
        self.assertEqual(info[0], "image/png")
        self.assertFalse(custom)
        self.assertEqual(self.comfy.calls(), [("GET", "/queue"), ("OLLAMA", "unload"), ("POST", "/prompt"),
                                              ("GET", "/history/pid1"), ("GET", "/history/pid1"), ("GET", "/history/pid1"),
                                              ("GET", "/view"), ("POST", "/free")])
        self.assertEqual(self.comfy.log[-1][2], {"unload_models": True, "free_memory": True})
        view = [e[1] for e in self.comfy.log if e[1].startswith("/view")][0]
        self.assertIn("filename=harness_00001_.png", view)
        self.assertIn("type=output", view)
        body = self.comfy.prompts[0]
        self.assertTrue(body["client_id"])
        self.assertEqual(body["prompt"]["4"]["inputs"]["ckpt_name"], CKPT)
        self.assertEqual(body["prompt"]["3"]["inputs"]["seed"], 5)
        self.assertEqual(body["prompt"]["6"]["inputs"]["text"], "a red fox")

    def test_comfy_down_does_not_unload_ollama(self):
        client = imagegen.ComfyClient(f"http://127.0.0.1:{closed_port()}")
        unloaded = []
        with self.assertRaises(imagegen.ImageGenError) as cm:
            imagegen.generate(self.p, client, before=lambda: unloaded.append(1), workflow_path=self.wf)
        self.assertIn("não está acessível", str(cm.exception))
        self.assertIn("--listen 127.0.0.1", str(cm.exception))
        self.assertEqual(unloaded, [])

    def test_missing_checkpoint_error_is_clear_and_frees(self):
        self.comfy.prompt_error = {
            "error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation", "details": ""},
            "node_errors": {"4": {"class_type": "CheckpointLoaderSimple", "errors": [
                {"type": "value_not_in_list", "message": "Value not in list",
                 "details": "ckpt_name: 'nao.safetensors' not in ['sd_xl_base_1.0.safetensors']"}]}}}
        with self.assertRaises(imagegen.ImageGenError) as cm:
            self.run_gen()
        msg = str(cm.exception)
        self.assertIn("recusou o fluxo", msg)
        self.assertIn("nó 4 (CheckpointLoaderSimple)", msg)
        self.assertIn("nao.safetensors", msg)
        self.assertIn("painel ⚙", msg)
        self.assertEqual(self.comfy.calls()[-1], ("POST", "/free"))

    def test_execution_error(self):
        self.comfy.exec_error = "CUDA out of memory"
        with self.assertRaises(imagegen.ImageGenError) as cm:
            self.run_gen()
        self.assertIn("KSampler", str(cm.exception))
        self.assertIn("CUDA out of memory", str(cm.exception))
        self.assertEqual(self.comfy.calls()[-1], ("POST", "/free"))

    def test_timeout_interrupts_and_frees(self):
        self.comfy.never_done = True
        start = time.monotonic()
        with self.assertRaises(imagegen.ImageGenError) as cm:
            self.run_gen(timeout=0.3)
        self.assertLess(time.monotonic() - start, 3)
        self.assertIn("passou de", str(cm.exception))
        tail = self.comfy.log[-3:]
        self.assertEqual(tail[0], ("POST", "/interrupt", {"prompt_id": "pid1"}))
        self.assertEqual(tail[1], ("POST", "/queue", {"delete": ["pid1"]}))
        self.assertEqual(tail[2][:2], ("POST", "/free"))

    def test_cancel_interrupts_and_frees(self):
        self.comfy.never_done = True
        with self.assertRaises(imagegen.Cancelled):
            self.run_gen(cancelled=lambda: len([e for e in self.comfy.log if e[1].startswith("/history")]) >= 2)
        calls = self.comfy.calls()
        self.assertIn(("POST", "/interrupt"), calls)
        self.assertEqual(calls[-1], ("POST", "/free"))

    def test_not_an_image(self):
        self.comfy.image = b"<html>oops</html>"
        with self.assertRaises(imagegen.ImageGenError) as cm:
            self.run_gen()
        self.assertIn("não é PNG", str(cm.exception))

    def test_checkpoints_and_old_comfy_fallback(self):
        self.comfy.checkpoints = ["b.safetensors", "a.safetensors"]
        self.assertEqual(self.client.checkpoints(), ["a.safetensors", "b.safetensors"])
        self.comfy.models_route = False
        self.assertEqual(self.client.checkpoints(), ["a.safetensors", "b.safetensors"])
        self.assertIn(("GET", "/object_info/CheckpointLoaderSimple"), self.comfy.calls())

    def test_output_image_parsing(self):
        self.assertIsNone(imagegen.output_image({"outputs": {}}))
        with self.assertRaises(imagegen.ImageGenError):
            imagegen.output_image({"outputs": {}, "status": {"status_str": "success", "completed": True}})
        temp = {"filename": "p.png", "type": "temp"}
        out = {"filename": "o.png", "type": "output"}
        self.assertEqual(imagegen.output_image({"outputs": {"1": {"images": [temp]}, "2": {"images": [out]}}}), out)
        with self.assertRaises(imagegen.ImageGenError) as cm:
            imagegen.output_image({"status": {"status_str": "error", "messages": [["execution_interrupted", {}]]}})
        self.assertIn("interrompida", str(cm.exception))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = settings.Settings(Path(self.tmp.name) / "settings.json")

    def test_defaults_and_merge(self):
        ig = self.s.imagegen
        self.assertEqual(ig, {"enabled": False, "checkpoint": "", "width": 1024, "height": 1024, "steps": 25, "cfg": 6.5,
                              "sampler": "dpmpp_2m", "scheduler": "karras", "timeout": 300})
        self.s.update({"imagegen": {"enabled": True, "checkpoint": "sdxl/x.safetensors"}})
        self.s.update({"imagegen": {"width": 768}})                            # mescla: o resto continua
        ig = self.s.imagegen
        self.assertEqual((ig["enabled"], ig["checkpoint"], ig["width"], ig["height"]), (True, "sdxl/x.safetensors", 768, 1024))

    def test_invalid_values_are_refused(self):
        for bad in ({"enabled": "yes"}, {"width": 1000}, {"width": 256}, {"height": 1600}, {"steps": 0}, {"steps": 2.5},
                    {"cfg": "x"}, {"cfg": 50}, {"checkpoint": "../x.safetensors"}, {"checkpoint": "/etc/x"},
                    {"checkpoint": "a\nb"}, {"sampler": "Euler A"}, {"timeout": 5}, {"other": 1}):
            with self.assertRaises(settings.SettingsError, msg=bad):
                self.s.update({"imagegen": bad})
        with self.assertRaises(settings.SettingsError):
            self.s.update({"imagegen": []})
        self.assertFalse(self.s.imagegen["enabled"])

    def test_hand_edited_file(self):
        self.s.path.write_text(json.dumps({"imagegen": {"enabled": True, "width": 999, "steps": 40}}))
        ig = self.s.imagegen
        self.assertEqual((ig["enabled"], ig["width"], ig["steps"]), (True, 1024, 40))


class AgentTests(unittest.TestCase):
    def test_tool_only_when_enabled(self):
        names = lambda tools: [t["function"]["name"] for t in tools]
        self.assertNotIn("generate_image", names(agent.available_tools(True, False)))
        self.assertIn("generate_image", names(agent.available_tools(True, False, True)))
        self.assertIn("generate_image", names(agent.available_tools(False, False, True)))      # local: vale sem internet
        self.assertNotIn("generate_image", agent.NEEDS_APPROVAL)
        self.assertNotIn("generate_image", agent.WEB_TOOLS)

    def test_prompt_rule_only_with_the_tool(self):
        ws = Path("/tmp")
        self.assertNotIn("generate_image", agent.system_prompt(ws))
        with_web = agent.system_prompt(ws, imagegen="web")
        self.assertIn("generate_image", with_web)
        self.assertIn("search_images", with_web.split("Geração de imagens")[1])
        offline = agent.system_prompt(ws, imagegen=True)
        self.assertNotIn("search_images", offline.split("Geração de imagens")[1])

    def turn(self, replies, generate, tools):
        sent, events = [], []

        def stream(messages, offer):
            sent.append((messages, offer))
            r = replies[len(sent) - 1]
            yield r if "message" in r else {"message": r}

        agent.run_turn([{"role": "user", "content": "gere uma imagem de um gato astronauta"}], stream, events.append,
                       lambda *a: (True, "", None), Path("/tmp"), tools=tools, generate=generate)
        return sent, [e["message"] for e in events if e["type"] == "message"]

    def test_generated_image_counts_as_shown(self):
        got = []
        gen = lambda args: got.append(args) or "Imagem gerada e já exibida ao usuário: imagens-geradas/x.png (1024x1024 PNG)."
        sent, msgs = self.turn([call("generate_image", prompt="an astronaut cat"), {"content": "Pronto, gerei a imagem."}],
                               gen, agent.available_tools(True, False, True))
        self.assertEqual(got, [{"prompt": "an astronaut cat"}])
        self.assertEqual(len(sent), 2)                        # sem o empurrão "pediu imagem e não mostrou"
        self.assertIn("generate_image", sent[0][0][0]["content"])
        self.assertEqual(msgs[-1]["content"], "Pronto, gerei a imagem.")

    def test_without_generator_the_tool_does_not_exist(self):
        sent, msgs = self.turn([call("generate_image", prompt="x"), {"content": "ok"}, {"content": "ok"}, {"content": "ok"}],
                               None, agent.available_tools(False, False, True))
        self.assertEqual(msgs[1]["content"], "Erro: tool desconhecida: generate_image")


class ServerTests(unittest.TestCase):
    """O servidor de verdade com o Ollama e o ComfyUI falsos."""

    def start(self, script, capabilities=("completion", "tools"), enabled=True):
        self.ollama = FakeOllama(script, capabilities).start()
        self.addCleanup(self.ollama.stop)
        self.comfy = FakeComfy().start()
        self.addCleanup(self.comfy.stop)
        self.srv = HarnessServer(self.ollama.url).start()
        self.addCleanup(self.srv.stop)
        imagegen.COMFYUI_URL = self.comfy.url                       # o HarnessServer restaura no stop
        server._caps_cache.clear()
        server.SETTINGS.update({"imagegen": {"enabled": enabled, "checkpoint": CKPT}})
        self.port = int(self.srv.url.rsplit(":", 1)[1])
        self.ollama.loaded = ["qwen3:8b", "outro:1b"]

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", **(headers or {})})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw, r

    def session(self, folder=None):
        return json.loads(self.req("POST", "/api/sessions", {"folder": folder} if folder else {})[1])

    def history(self, sid):
        return json.loads((self.srv.sessions_dir / sid / "history.json").read_text())

    def script(self, body):
        if "tools" not in body:                                     # descrição da imagem gerada (modelo com visão)
            return "Uma raposa vermelha na neve."
        last = body["messages"][-1]
        if last["role"] == "user":
            return call("generate_image", prompt='a red fox in the snow, "golden hour", photorealistic', width=768, seed=99)
        return "Gerei a imagem da raposa."

    def test_without_a_chosen_checkpoint_the_first_available_is_used(self):
        self.start(self.script)
        self.comfy.checkpoints = ["z_model.safetensors", "a_model.safetensors"]
        server.SETTINGS.update({"imagegen": {"enabled": True, "checkpoint": ""}})
        s = self.session()
        status, _, _ = self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        self.assertEqual(status, 200)
        self.assertEqual(self.comfy.prompts[0]["prompt"]["4"]["inputs"]["ckpt_name"], "a_model.safetensors")
        # sem nenhum checkpoint no ComfyUI, o modelo é avisado para pedir ao usuário
        self.comfy.checkpoints = []
        self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "outra"})
        self.assertIn("nenhum checkpoint escolhido", json.dumps(self.history(s["id"]), ensure_ascii=False))

    def test_full_flow(self):
        self.start(self.script)
        order = []
        real = server.ollama_unload
        with mock.patch.object(server, "ollama_unload", side_effect=lambda *a, **k: (order.append(len(self.comfy.log)), real(*a, **k))[1]):
            s = self.session()
            status, raw, _ = self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        self.assertEqual(status, 200)
        # o Ollama saiu da VRAM depois de conferir o ComfyUI (GET /queue) e antes do /prompt; /free no fim
        self.assertEqual(order, [1])
        self.assertEqual(self.comfy.calls()[0], ("GET", "/queue"))
        self.assertEqual(self.comfy.calls()[1], ("POST", "/prompt"))
        self.assertEqual(self.comfy.calls()[-1], ("POST", "/free"))
        self.assertEqual(sorted(b["model"] for b in self.ollama.unloads), ["outro:1b", "qwen3:8b"])
        self.assertTrue(all(b["keep_alive"] == 0 and "prompt" not in b for b in self.ollama.unloads))
        graph = self.comfy.prompts[0]["prompt"]
        self.assertEqual(graph["6"]["inputs"]["text"], 'a red fox in the snow, "golden hour", photorealistic')
        self.assertEqual(graph["5"]["inputs"]["width"], 768)
        self.assertEqual(graph["3"]["inputs"]["seed"], 99)
        # a imagem está na pasta da sessão, e o histórico guarda o caminho, o prompt e a seed (sem base64)
        folder = Path(s["folder"])
        files = list((folder / "imagens-geradas").iterdir())
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0].name, r"^\d{8}-\d{6}-a-red-fox-in-the-snow-golden-hour\.png$")
        self.assertEqual(files[0].read_bytes(), self.comfy.image)
        hist = self.history(s["id"])
        result = hist[2]["content"]
        self.assertTrue(result.startswith(f"Imagem gerada e já exibida ao usuário: imagens-geradas/{files[0].name} (64x64 PNG, seed 99"))
        self.assertIn('Prompt: a red fox in the snow, "golden hour", photorealistic', result)
        self.assertNotIn(base64.b64encode(self.comfy.image).decode()[:40], json.dumps(hist))
        self.assertEqual(hist[-1]["content"], "Gerei a imagem da raposa.")
        tools = [t["function"]["name"] for t in self.ollama.requests[0]["tools"]]
        self.assertIn("generate_image", tools)
        self.assertIn("## Geração de imagens", self.ollama.requests[0]["messages"][0]["content"])
        # e a rota da sessão serve a imagem
        status, data, r = self.req("GET", f"/api/sessions/{s['id']}/generated/{files[0].name}")
        self.assertEqual((status, data), (200, self.comfy.image))
        self.assertEqual(r.getheader("Content-Type"), "image/png")
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("sandbox", r.getheader("Content-Security-Policy"))

    def test_vision_model_describes_the_generated_image(self):
        self.start(self.script, capabilities=("completion", "tools", "vision"))
        s = self.session()
        self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        described = [r for r in self.ollama.requests if "tools" not in r]
        self.assertEqual(len(described), 1)
        self.assertEqual(described[0]["messages"][0]["images"], [base64.b64encode(self.comfy.image).decode()])
        result = self.history(s["id"])[2]["content"]
        self.assertIn(agent.DESCRIPTION_HEAD + "\nUma raposa vermelha na neve.", result)
        self.assertNotIn("images", json.dumps(self.history(s["id"])))

    def test_disabled_means_no_tool(self):
        self.start(self.script, enabled=False)
        s = self.session()
        self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        first = self.ollama.requests[0]
        self.assertNotIn("generate_image", [t["function"]["name"] for t in first["tools"]])
        self.assertNotIn("generate_image", first["messages"][0]["content"])
        self.assertIn("tool desconhecida", self.history(s["id"])[2]["content"])
        self.assertEqual(self.comfy.log, [])
        self.assertEqual(self.ollama.unloads, [])

    def test_comfy_error_goes_to_the_model(self):
        self.start(self.script)
        self.comfy.exec_error = "CUDA out of memory"
        s = self.session()
        self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        result = self.history(s["id"])[2]["content"]
        self.assertTrue(result.startswith("Erro: a geração falhou no ComfyUI"), result)
        self.assertEqual(self.comfy.calls()[-1], ("POST", "/free"))
        self.assertFalse((Path(s["folder"]) / "imagens-geradas").exists())

    def test_remote_comfy_url_is_refused(self):
        self.start(self.script)
        imagegen.COMFYUI_URL = "http://192.168.1.50:8188"
        s = self.session()
        self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        self.assertIn("Erro: COMFYUI_URL precisa apontar", self.history(s["id"])[2]["content"])
        self.assertEqual(self.ollama.unloads, [])
        status, raw, _ = self.req("GET", "/api/imagegen/check")
        j = json.loads(raw)
        self.assertFalse(j["ok"])
        self.assertIn("COMFYUI_URL", j["error"])

    def test_custom_workflow(self):
        self.start(self.script)
        imagegen.WORKFLOW_FILE.write_text(json.dumps({
            "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}"}},
            "2": {"class_type": "EmptyLatentImage", "inputs": {"width": "{{width}}", "height": "{{height}}", "batch_size": 1}},
            "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "flux"}}}))
        self.assertIn(imagegen.WORKFLOW_FILE, server.agent_module.protected_paths())
        s = self.session()
        self.req("POST", f"/api/sessions/{s['id']}/chat", {"message": "desenhe uma raposa"})
        g = self.comfy.prompts[0]["prompt"]
        self.assertEqual(g["1"]["inputs"]["text"], 'a red fox in the snow, "golden hour", photorealistic')
        self.assertEqual(g["2"]["inputs"]["width"], 768)
        result = self.history(s["id"])[2]["content"]
        self.assertIn("fluxo personalizado imagegen_workflow.json", result)
        self.assertNotIn("seed 99", result)                         # o fluxo não usa {{seed}}
        status, raw, _ = self.req("GET", "/api/imagegen/check")
        self.assertEqual(json.loads(raw)["workflow"], "imagegen_workflow.json")

    def test_workflow_file_is_out_of_reach_of_the_tools(self):
        self.start(self.script)
        imagegen.WORKFLOW_FILE.write_text("{}")
        root = imagegen.WORKFLOW_FILE.parent
        out = agent.run_tool(root, "read_file", {"path": imagegen.WORKFLOW_FILE.name})
        self.assertTrue(out.startswith("Erro:"), out)

    def test_disconnect_interrupts_comfy(self):
        self.start(self.script)
        self.comfy.never_done = True
        s = self.session()
        body = json.dumps({"message": "desenhe uma raposa"}).encode()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        sock.sendall(f"POST /api/sessions/{s['id']}/chat HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        end = time.time() + 10
        while not any(c[1].startswith("/history") for c in self.comfy.calls()) and time.time() < end:
            time.sleep(0.05)
        sock.close()                                                # "Parar" no meio da geração
        end = time.time() + 6
        while ("POST", "/free") not in self.comfy.calls() and time.time() < end:
            time.sleep(0.05)
        self.assertIn(("POST", "/interrupt"), self.comfy.calls())
        self.assertEqual(self.comfy.calls()[-1], ("POST", "/free"))
        end = time.time() + 5
        while json.loads(self.req("GET", f"/api/sessions/{s['id']}")[1])["meta"]["busy"] and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(json.loads(self.req("GET", f"/api/sessions/{s['id']}")[1])["meta"]["busy"])
        hist = self.history(s["id"])
        self.assertEqual(hist[0]["content"], "desenhe uma raposa")    # a pergunta fica; a chamada sem resultado sai
        self.assertEqual(len(hist), 1)

    def test_generated_route_is_strict(self):
        self.start(self.script)
        a, b = self.session(), self.session()
        gen = Path(a["folder"]) / "imagens-geradas"
        gen.mkdir()
        (gen / "foto.png").write_bytes(tiny_png())
        (gen / "nota.png").write_text("não sou imagem")
        (Path(a["folder"]) / "fora.png").write_bytes(tiny_png())
        (gen / "link.png").symlink_to(Path(a["folder"]) / "fora.png")
        ok = f"/api/sessions/{a['id']}/generated/foto.png"
        self.assertEqual(self.req("GET", ok)[0], 200)
        cases = {f"/api/sessions/{a['id']}/generated/..%2Ffora.png": 400,
                 f"/api/sessions/{a['id']}/generated/%2e%2e": 400,
                 f"/api/sessions/{a['id']}/generated/..%2F..%2Fhistory.json": 400,
                 f"/api/sessions/{a['id']}/generated/foto.txt": 400,
                 f"/api/sessions/{a['id']}/generated/.hidden.png": 400,
                 f"/api/sessions/{a['id']}/generated/nota.png": 404,          # o conteúdo não é imagem
                 f"/api/sessions/{a['id']}/generated/link.png": 404,          # link para fora de imagens-geradas/
                 f"/api/sessions/{a['id']}/generated/nada.png": 404,
                 f"/api/sessions/{b['id']}/generated/foto.png": 404,          # outra sessão (outra pasta)
                 "/api/sessions/20990101-000000-abcdef/generated/foto.png": 404,
                 "/api/sessions/..%2F..%2Fx/generated/foto.png": 400,
                 f"/api/sessions/{a['id']}/generated/a/foto.png": 404}
        for path, want in cases.items():
            self.assertEqual(self.req("GET", path)[0], want, path)
        self.assertEqual(self.req("GET", ok, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.req("GET", ok, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("GET", ok, headers={"Host": "evil.example:80"})[0], 403)

    def test_settings_api(self):
        self.start(self.script, enabled=False)
        j = json.loads(self.req("GET", "/api/settings")[1])
        self.assertEqual(j["imagegen"]["width"], 1024)
        self.assertEqual(j["comfyui_url"], self.comfy.url)
        for bad in ({"width": 1000}, {"steps": 500}, {"cfg": True}, {"nope": 1}, {"checkpoint": "../../x"}):
            status, raw, _ = self.req("PUT", "/api/settings", {"imagegen": bad})
            self.assertEqual(status, 400, bad)
            self.assertIn("imagegen" if "nope" not in bad else "desconhecida", json.loads(raw)["error"])
        status, raw, _ = self.req("PUT", "/api/settings", {"imagegen": {"enabled": True, "steps": 30, "cfg": 7}})
        self.assertEqual(status, 200)
        self.assertEqual({k: json.loads(raw)["imagegen"][k] for k in ("enabled", "steps", "cfg", "checkpoint")},
                         {"enabled": True, "steps": 30, "cfg": 7, "checkpoint": CKPT})

    def test_connection_check(self):
        self.start(self.script)
        self.comfy.checkpoints = ["z.safetensors", "a.safetensors"]
        j = json.loads(self.req("GET", "/api/imagegen/check")[1])
        self.assertEqual((j["ok"], j["checkpoints"], j["workflow"]), (True, ["a.safetensors", "z.safetensors"], None))
        imagegen.COMFYUI_URL = f"http://127.0.0.1:{closed_port()}"
        j = json.loads(self.req("GET", "/api/imagegen/check")[1])
        self.assertFalse(j["ok"])
        self.assertIn("não está acessível", j["error"])


class UnloadTests(unittest.TestCase):
    def setUp(self):
        self.ollama = FakeOllama([]).start()
        self.addCleanup(self.ollama.stop)
        self.saved = server.OLLAMA_URL
        server.OLLAMA_URL = self.ollama.url
        self.addCleanup(setattr, server, "OLLAMA_URL", self.saved)

    def test_unloads_what_is_loaded(self):
        self.ollama.loaded = ["qwen3:8b"]
        self.assertEqual(server.ollama_unload(["qwen3:8b", "olho:1"]), ["qwen3:8b"])
        self.assertEqual(self.ollama.unloads, [{"model": "qwen3:8b", "keep_alive": 0}])

    def test_nothing_loaded(self):
        self.assertEqual(server.ollama_unload(["qwen3:8b"]), [])
        self.assertEqual(self.ollama.unloads, [])

    def test_without_ps_uses_the_given_models(self):
        with mock.patch.object(server, "_ollama_loaded", return_value=None):
            self.assertEqual(server.ollama_unload(["qwen3:8b", None, "olho:1"]), ["qwen3:8b", "olho:1"])
        self.assertEqual([b["model"] for b in self.ollama.unloads], ["qwen3:8b", "olho:1"])


if __name__ == "__main__":
    unittest.main()
