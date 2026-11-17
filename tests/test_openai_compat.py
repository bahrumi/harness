"""Backend compatível com OpenAI (llama.cpp llama-server, LM Studio, vLLM...)."""
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness.agent import Runner  # noqa: E402
from harness.openai_compat import OpenAICompat, to_openai_messages  # noqa: E402
from harness.server import App  # noqa: E402


class FakeLlamaServer:
    """Responde como o llama-server: /v1/models, /props e /v1/chat/completions em SSE."""

    def __init__(self, props=True):
        self.script, self.requests = [], []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, data, code=200):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/v1/models":
                    return self._json({"data": [{"id": "qwen3-32b.gguf"}]})
                if self.path == "/props" and props:
                    return self._json({"build_info": "b9999", "modalities": {"vision": False},
                                       "default_generation_settings": {"n_ctx": 16384}})
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                step = fake.script.pop(0) if fake.script else {"content": "fim"}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                events = []
                if step.get("reasoning"):
                    events.append({"choices": [{"index": 0, "delta": {"reasoning_content": step["reasoning"]}}]})
                for i in range(0, len(step.get("content", "")), 5):
                    events.append({"choices": [{"index": 0, "delta": {"content": step["content"][i:i + 5]}}]})
                for n, (name, args) in enumerate(step.get("tool_calls", [])):
                    raw = json.dumps(args)
                    events.append({"choices": [{"index": 0, "delta": {"tool_calls": [
                        {"index": n, "id": f"x{n}", "type": "function", "function": {"name": name, "arguments": ""}}]}}]})
                    for i in range(0, len(raw), 4):  # argumentos chegam em pedaços
                        events.append({"choices": [{"index": 0, "delta": {"tool_calls": [
                            {"index": n, "function": {"arguments": raw[i:i + 4]}}]}}]})
                finish = step.get("finish", "tool_calls" if step.get("tool_calls") else "stop")
                events.append({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
                events.append({"choices": [], "usage": {"prompt_tokens": 321, "completion_tokens": 12}})
                for e in events:
                    self.wfile.write(b"data: " + json.dumps(e).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


class ConversionTests(unittest.TestCase):
    def test_ids_link_calls_and_results(self):
        out = to_openai_messages([
            {"role": "system", "content": "s"},
            {"role": "user", "content": "veja", "images": ["iVBORw0KGgo="]},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "a", "arguments": {"x": 1}}}, {"function": {"name": "b", "arguments": {}}}]},
            {"role": "tool", "tool_name": "a", "content": "ra"},
            {"role": "tool", "tool_name": "b", "content": "rb"},
            {"role": "tool", "tool_name": "c", "content": "solto"},
        ])
        calls = out[2]["tool_calls"]
        self.assertEqual(calls[0]["function"]["arguments"], '{"x": 1}')
        self.assertEqual([out[3]["tool_call_id"], out[4]["tool_call_id"]], [calls[0]["id"], calls[1]["id"]])
        self.assertEqual(out[5]["role"], "user")  # resultado sem chamada não quebra o pedido
        self.assertTrue(out[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLlamaServer()

    def tearDown(self):
        self.fake.close()

    def test_info_from_llama_server(self):
        c = OpenAICompat(self.fake.url)  # sem /v1: completa sozinho
        self.assertEqual(c.version(), "llama.cpp b9999")
        self.assertEqual(c.context_length("qwen3-32b.gguf"), 16384)
        self.assertNotIn("vision", c.capabilities("qwen3-32b.gguf"))
        self.assertEqual(c.list_models()[0]["name"], "qwen3-32b.gguf")

    def test_stream_tool_calls_and_usage(self):
        self.fake.script = [{"reasoning": "hmm", "content": "vou ler",
                             "tool_calls": [("read_file", {"path": "a.txt"})]}]
        chunks = list(OpenAICompat(self.fake.url + "/v1").chat_stream(
            {"model": "m", "messages": [{"role": "user", "content": "oi"}], "think": False}))
        self.assertEqual(chunks[0]["message"]["thinking"], "hmm")
        self.assertEqual("".join(c["message"]["content"] for c in chunks), "vou ler")
        call = next(c for c in chunks if c["message"].get("tool_calls"))["message"]["tool_calls"][0]["function"]
        self.assertEqual((call["name"], json.loads(call["arguments"])), ("read_file", {"path": "a.txt"}))
        self.assertEqual((chunks[-1]["done"], chunks[-1]["prompt_eval_count"], chunks[-1]["eval_count"]), (True, 321, 12))
        self.assertEqual(self.fake.requests[0]["chat_template_kwargs"], {"enable_thinking": False})

    def test_length_cut(self):
        self.fake.script = [{"content": "texto longo", "finish": "length"}]
        last = list(OpenAICompat(self.fake.url).chat_stream({"model": "m", "messages": []}))[-1]
        self.assertEqual(last["done_reason"], "length")


class AgentOnOpenAITests(unittest.TestCase):
    def test_full_loop(self):
        fake = FakeLlamaServer()
        self.addCleanup(fake.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name) / "w"
        work.mkdir()
        (work / "a.txt").write_text("conteúdo secreto\n")
        app = App(Path(tmp.name) / "data", legacy_dir=None)
        app.settings.update({"backend": "openai", "openai_url": fake.url + "/v1", "workdir": str(work),
                             "mode": "auto", "num_ctx": 65536})
        app.pick_default_model()
        self.assertEqual(app.settings["model"], "qwen3-32b.gguf")
        fake.script = [{"tool_calls": [("read_file", {"path": "a.txt"})]}, {"content": "O arquivo diz: conteúdo secreto."}]
        s = app.store.create(str(work))
        r = Runner(s, app.settings, app.processes)
        s.runner = r
        r.start({"role": "user", "content": "leia a.txt"})
        end = time.time() + 15
        while s.runner is not None and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(s.messages[-1]["content"], "O arquivo diz: conteúdo secreto.")
        tool_msg = fake.requests[1]["messages"][-1]
        self.assertEqual(tool_msg["role"], "tool")
        self.assertIn("conteúdo secreto", tool_msg["content"])
        self.assertEqual(s.usage["num_ctx"], 16384)  # limitado ao -c do servidor
        self.assertNotIn("view_image", [t["function"]["name"] for t in fake.requests[0]["tools"]])  # sem visão


if __name__ == "__main__":
    unittest.main()
