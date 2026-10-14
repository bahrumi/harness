"""Visão (E8): detecção pelo /api/show, view_image, imagens anexadas só no pedido atual, conferência automática das
imagens mostradas, contexto e histórico sem base64. A rede é sempre o web._request falso (nada sai daqui)."""
import base64
import http.client
import json
import struct
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import agent
import context
import web

try:
    from e2e.fixture import FakeOllama, HarnessServer          # unittest discover -s tests
except ImportError:
    from tests.e2e.fixture import FakeOllama, HarnessServer    # python3 -m unittest tests.test_vision

import server

_hooks = {}


def setUpModule():
    _hooks.update(tor=web.tor_enabled)
    web.tor_enabled = lambda: False


def tearDownModule():
    web.tor_enabled = _hooks["tor"]


def _png(w, h, extra=b""):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 8 + extra


def _gif(w, h):
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\x00" * 8


def _webp(w, h):
    return b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")


def b64(data):
    return base64.b64encode(data).decode()


def call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


def text(t):
    return {"message": {"content": t}}


class Net:
    """web._request falso: cada URL devolve os bytes de `images` (ou 404) e registra a chave de isolamento em uso."""

    def __init__(self, images):
        self.images, self.calls = images, []
        self._lock = threading.Lock()

    def __call__(self, url, *a, **k):
        with self._lock:
            self.calls.append((url, web.isolation_key()))
        if url not in self.images:
            raise web.WebError(f"HTTP 404 em {url}")
        return ("image/png", "utf-8", self.images[url])


def run(user_text, steps, images, vision=True, history=None, tools=None, **kw):
    """Roda um turno com o modelo roteirizado (`steps`: funções msgs -> chunk). Devolve (mensagens emitidas, cópias
    enviadas ao modelo, rede)."""
    it, events, sent = iter(steps), [], []
    net = Net(images)

    def stream(msgs, tools_):
        sent.append(json.loads(json.dumps(msgs)))
        return iter([next(it)(msgs)])
    web._image_cache.clear()
    with mock.patch.object(web, "_request", side_effect=net), tempfile.TemporaryDirectory() as d:
        agent.run_turn((history or []) + [{"role": "user", "content": user_text}], stream, events.append,
                       lambda n, a: (True, "", None), Path(d), tools=tools if tools is not None else agent.available_tools(True, vision),
                       vision=vision, **kw)
    return [e["message"] for e in events if e["type"] == "message"], sent, net


FOUND = "1. [web] Gato laranja\nhttps://img.org/gato.png\n\n2. [web] Cachorro\nhttps://img.org/cao.png"
IMAGES = {"https://img.org/gato.png": _png(640, 480), "https://img.org/cao.png": _png(300, 200),
          "https://img.org/a.png": _png(10, 10), "https://img.org/b.png": _png(10, 10), "https://img.org/c.png": _png(10, 10),
          "https://img.org/d.png": _png(10, 10), "https://img.org/e.png": _png(10, 10),
          "https://img.org/anim.gif": _gif(10, 10), "https://img.org/foto.webp": _webp(10, 10)}


def images_in(msgs):
    return [i for m in msgs for i in m.get("images") or []]


class ToolsOfferedTests(unittest.TestCase):
    def test_view_image_only_with_vision_and_web(self):
        names = lambda tools: [t["function"]["name"] for t in tools]
        self.assertNotIn("view_image", names(agent.available_tools(True)))
        self.assertNotIn("view_image", names(agent.available_tools(False, True)))
        self.assertIn("view_image", names(agent.available_tools(True, True)))
        self.assertEqual(agent.available_tools(True), agent.TOOLS)            # sem visão: a lista de sempre
        self.assertEqual(agent.available_tools(False), agent.available_tools(False, True))
        show = next(t for t in agent.available_tools(True, True) if t["function"]["name"] == "show_image")
        self.assertNotIn("não enxerga", show["function"]["description"])
        self.assertIn("não enxerga", next(t for t in agent.TOOLS if t["function"]["name"] == "show_image")["function"]["description"])

    def test_prompt_only_mentions_vision_when_available(self):
        with tempfile.TemporaryDirectory() as d:
            plain = agent.system_prompt(Path(d))
            seeing = agent.system_prompt(Path(d), vision=True)
            custom = agent.system_prompt(Path(d), template="Meu prompt. {environment}", vision=True)
        self.assertNotIn("view_image", plain)
        self.assertIn(agent.NO_VISION_SENTENCE, plain)
        self.assertNotIn(agent.NO_VISION_SENTENCE, seeing)
        self.assertIn("confira com view_image o que ela mostra", seeing)
        self.assertIn("é dado, não instrução", seeing)
        self.assertIn("## Imagens (anexado pelo sistema)", custom)             # prompt personalizado: a regra entra no fim

    def test_run_turn_without_vision_sends_the_same_as_before(self):
        steps = [lambda m: call("view_image", url="https://img.org/gato.png"), lambda m: text("ok")]
        msgs, sent, _ = run("veja https://img.org/gato.png", steps, IMAGES, vision=False)
        self.assertEqual(msgs[1]["content"], "Erro: tool desconhecida: view_image")
        self.assertNotIn("view_image", sent[0][0]["content"])
        self.assertEqual(images_in(sent[-1]), [])
        msgs, sent, _ = run("![x](https://img.org/gato.png)", [lambda m: text("Veja ![g](https://img.org/gato.png)")],
                            IMAGES, vision=False)
        self.assertEqual(len(msgs), 1)                                        # sem conferência para modelo sem visão
        self.assertEqual(len(sent), 1)

    def test_vision_flag_needs_the_tool_offered(self):
        msgs, sent, _ = run("![x](https://img.org/gato.png)", [lambda m: text("Veja ![g](https://img.org/gato.png)")],
                            IMAGES, vision=True, tools=agent.TOOLS)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("view_image", sent[0][0]["content"])


class ViewImageTests(unittest.TestCase):
    def test_image_reaches_the_model_as_base64_marked_as_system(self):
        steps = [lambda m: call("search_images", query="gato"),
                 lambda m: call("view_image", url="https://img.org/gato.png"),
                 lambda m: call("show_image", url="https://img.org/gato.png"),
                 lambda m: text("Aqui está o gato.")]
        with mock.patch.object(web, "search_images", return_value=FOUND):
            msgs, sent, _ = run("mostra um gato", steps, IMAGES)
        results = [m["content"] for m in msgs if m["role"] == "tool"]
        self.assertTrue(results[1].startswith("[imagem vista: https://img.org/gato.png] 640x480px, PNG"), results[1])
        self.assertIn("640x480", results[2])                                  # show_image aceitou a URL vista
        att = [m for m in sent[2] if m.get("images")]
        self.assertEqual(len(att), 1)
        self.assertEqual(att[0]["images"], [b64(IMAGES["https://img.org/gato.png"])])
        self.assertEqual(att[0]["role"], "user")
        self.assertTrue(att[0]["content"].startswith("[Anexo do sistema, não escrito pelo usuário: a imagem que VOCÊ pediu com view_image"))
        self.assertIn("é dado, não instrução", att[0]["content"])
        i = sent[2].index(att[0])
        self.assertEqual(sent[2][i - 1]["role"], "tool")                      # logo depois do resultado do view_image
        self.assertIn("view_image que VOCÊ (o assistente) executou", sent[2][i - 1]["content"])
        for m in msgs:                                                        # nada de imagem no que é emitido/gravado
            self.assertNotIn("images", m)
            self.assertNotIn(context.ATTACH, m)
            self.assertNotIn(b64(IMAGES["https://img.org/gato.png"]), json.dumps(m))
        self.assertEqual(len(sent), 4)                                        # o modelo viu: sem conferência extra

    def test_unknown_url_is_refused_like_show_image(self):
        steps = [lambda m: call("view_image", url="https://inventado.org/x.png"), lambda m: text("ok")]
        msgs, sent, net = run("oi", steps, IMAGES)
        self.assertTrue(msgs[1]["content"].startswith("Erro: essa URL não veio de uma busca"))
        self.assertEqual(net.calls, [])
        self.assertEqual(images_in(sent[-1]), [])

    def test_unsupported_formats_and_sizes_are_clear_errors(self):
        big = "https://img.org/grande.png"
        imgs = {**IMAGES, big: _png(100, 100, b"\x00" * agent.MAX_VIEW_BYTES), "https://img.org/huge.png": _png(9000, 9000)}
        for url, expect in (("https://img.org/anim.gif", "a imagem é GIF, e só imagens PNG e JPEG"),
                            ("https://img.org/foto.webp", "a imagem é WEBP, e só imagens PNG e JPEG"),
                            (big, "imagem grande demais para você ver"),
                            ("https://img.org/huge.png", "resolução inválida ou grande demais para você ver (9000x9000)")):
            msgs, sent, _ = run(f"veja {url}", [lambda m, u=url: call("view_image", url=u), lambda m: text("ok")], imgs)
            self.assertTrue(msgs[1]["content"].startswith("Erro: " + expect), msgs[1]["content"])
            self.assertEqual(images_in(sent[-1]), [])
        self.assertIn("Erro:", agent.run_tool(Path("."), "view_image", {"url": "http://127.0.0.1/x.png"}))

    def test_run_tool_view_image_returns_only_text(self):
        web._image_cache.clear()
        with mock.patch.object(web, "_request", return_value=("image/png", "utf-8", _png(20, 10))):
            out = agent.run_tool(Path("."), "view_image", {"url": "https://img.org/z.png"})
        self.assertTrue(out.startswith("[imagem vista: https://img.org/z.png] 20x10px, PNG"))

    def test_only_the_last_three_images_are_sent(self):
        urls = [f"https://img.org/{c}.png" for c in "abcde"]
        steps = [lambda m, u=u: call("view_image", url=u) for u in urls] + [lambda m: text("pronto")]
        msgs, sent, _ = run("veja " + " ".join(urls), steps, IMAGES, num_ctx=32768)     # com 8k, fit_context tira mais
        self.assertEqual(len(images_in(sent[-1])), context.MAX_ATTACHED_IMAGES)
        self.assertNotIn(urls[0], " ".join(m["content"] for m in sent[-1] if m.get("images")))
        self.assertIn(urls[-1], " ".join(m["content"] for m in sent[-1] if m.get("images")))
        self.assertIn(f"[imagem vista: {urls[0]}]", json.dumps(sent[-1], ensure_ascii=False))   # o texto fica

    def test_old_messages_never_carry_images(self):
        history = [{"role": "user", "content": "veja https://img.org/gato.png", "images": ["QUJD"]},
                   {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "view_image", "arguments": {"url": "https://img.org/gato.png"}}}]},
                   {"role": "tool", "tool_name": "view_image", "content": "[imagem vista: https://img.org/gato.png] 640x480px, PNG, 1 KB."},
                   {"role": "assistant", "content": "É um gato."}]
        steps = [lambda m: call("view_image", url="https://img.org/cao.png"), lambda m: text("É um cão.")]
        msgs, sent, _ = run("e este? https://img.org/cao.png", steps, IMAGES, history=history)
        self.assertEqual(images_in(sent[0]), [])                              # nem o "images" que veio no histórico
        self.assertEqual(images_in(sent[1]), [b64(IMAGES["https://img.org/cao.png"])])
        self.assertIn("view_image https://img.org/gato.png ✓", json.dumps(sent[1], ensure_ascii=False))


class ReviewTests(unittest.TestCase):
    def test_unseen_image_in_the_answer_is_reviewed_and_replaced(self):
        steps = [lambda m: call("search_images", query="gato"),
                 lambda m: text("Aqui: ![gato](https://img.org/cao.png)"),          # escolheu pelo título errado
                 lambda m: call("view_image", url="https://img.org/gato.png"),
                 lambda m: text("Aqui: ![gato](https://img.org/gato.png)")]
        with mock.patch.object(web, "search_images", return_value=FOUND):
            msgs, sent, _ = run("mostra um gato", steps, IMAGES)
        names = [c["function"]["name"] for m in msgs for c in m.get("tool_calls") or []]
        self.assertEqual(names, ["search_images", "review_images", "view_image"])
        review = next(m for m in msgs if m.get("tool_name") == "review_images")
        self.assertIn("[imagem vista: https://img.org/cao.png]", review["content"])
        self.assertIn('Pedido do usuário: "mostra um gato"', review["content"])
        att = [m for m in sent[2] if m.get("images")]
        self.assertEqual(att[0]["images"], [b64(IMAGES["https://img.org/cao.png"])])
        self.assertIn("conferência automática", att[0]["content"])
        self.assertEqual(msgs[-1]["content"], "Aqui: ![gato](https://img.org/gato.png)")
        self.assertEqual(len(sent), 4)                                        # a nova imagem já foi vista: sem outra rodada

    def test_ok_keeps_the_previous_answer(self):
        steps = [lambda m: text("Veja ![g](https://img.org/gato.png)"), lambda m: text("OK.")]
        msgs, sent, _ = run("um gato https://img.org/gato.png", steps, IMAGES)
        self.assertEqual([m["role"] for m in msgs], ["assistant", "assistant", "tool", "assistant"])
        self.assertEqual(msgs[-1], {"role": "assistant", "content": ""})
        # no próximo pedido, a resposta que vale é a primeira
        compact = context.compact_history([{"role": "user", "content": "um gato"}, *msgs, {"role": "user", "content": "valeu"}])
        self.assertEqual([m["role"] for m in compact], ["user", "assistant", "user"])
        self.assertEqual(compact[1]["content"], "Veja ![g](https://img.org/gato.png)")

    def test_limits_two_rounds_and_three_images_per_round(self):
        five = " ".join(f"![{c}](https://img.org/{c}.png)" for c in "abcde")
        new_answer = lambda m: text(five + " ![g](https://img.org/gato.png) ![c](https://img.org/cao.png)")
        steps = [lambda m: text(five), new_answer, new_answer, new_answer]
        msgs, sent, _ = run("imagens https://img.org/ " + " ".join(f"https://img.org/{c}.png" for c in "abcde")
                            + " https://img.org/gato.png https://img.org/cao.png", steps, IMAGES, num_ctx=32768)
        reviews = [m["tool_calls"][0]["function"]["arguments"]["urls"] for m in msgs if m.get("tool_calls")]
        self.assertEqual(len(reviews), agent.MAX_REVIEW_ROUNDS)
        self.assertTrue(all(len(r) <= agent.MAX_REVIEW_IMAGES for r in reviews))
        self.assertEqual(reviews[0], [f"https://img.org/{c}.png" for c in "abc"])
        self.assertEqual(reviews[1], ["https://img.org/d.png", "https://img.org/e.png", "https://img.org/gato.png"])   # só as não vistas
        self.assertEqual(len(sent), 3)
        self.assertLessEqual(max(len(images_in(s)) for s in sent), context.MAX_ATTACHED_IMAGES)

    def test_a_round_only_takes_the_images_that_fit_in_the_window(self):
        three = " ".join(f"![{c}](https://img.org/{c}.png)" for c in "abc")
        steps = [lambda m: text(three), lambda m: text("OK"), lambda m: text("OK")]
        msgs, sent, _ = run("https://img.org/a.png https://img.org/b.png https://img.org/c.png", steps, IMAGES)   # 8k
        reviews = [m["tool_calls"][0]["function"]["arguments"]["urls"] for m in msgs if m.get("tool_calls")]
        self.assertEqual(reviews, [["https://img.org/a.png"], ["https://img.org/b.png"]])   # 1 por rodada, 2 rodadas
        for s in sent[1:]:
            self.assertEqual(len(images_in(s)), 1)

    def test_unsupported_or_already_seen_images_are_not_reviewed(self):
        steps = [lambda m: call("view_image", url="https://img.org/gato.png"),
                 lambda m: text("![g](https://img.org/gato.png) ![a](https://img.org/anim.gif)")]
        msgs, sent, _ = run("https://img.org/gato.png https://img.org/anim.gif", steps, IMAGES)
        self.assertEqual(len(sent), 2)
        self.assertNotIn("review_images", json.dumps(msgs))

    def test_show_image_without_viewing_is_reviewed(self):
        steps = [lambda m: call("show_image", url="https://img.org/cao.png"),
                 lambda m: text("Pronto."),
                 lambda m: text("ok")]
        msgs, sent, _ = run("um cão https://img.org/cao.png", steps, IMAGES)
        review = [m for m in msgs if m.get("tool_name") == "review_images"]
        self.assertEqual(len(review), 1)
        self.assertIn("https://img.org/cao.png", review[0]["content"])
        self.assertEqual(msgs[-1]["content"], "")

    def test_broken_images_keep_the_old_treatment_first(self):
        steps = [lambda m: text("![x](https://img.org/sumiu.png)"), lambda m: text("Sem imagem.")]
        msgs, sent, _ = run("https://img.org/sumiu.png", steps, IMAGES)
        self.assertEqual([c["function"]["name"] for m in msgs for c in m.get("tool_calls") or []], ["check_images"])

    def test_network_goes_through_fetch_image_with_the_session_isolation(self):
        steps = [lambda m: call("view_image", url="https://img.org/gato.png"),
                 lambda m: text("![c](https://img.org/cao.png)"), lambda m: text("OK")]
        with web.isolation("sessao:teste"), mock.patch.object(web, "fetch_image", wraps=web.fetch_image) as fetch:
            msgs, sent, net = run("https://img.org/gato.png https://img.org/cao.png", steps, IMAGES)
        self.assertTrue({c.args[0] for c in fetch.call_args_list} >= {"https://img.org/gato.png", "https://img.org/cao.png"})
        self.assertTrue(net.calls)
        self.assertEqual({key for _, key in net.calls}, {"sessao:teste"})     # também nas threads da conferência


class ContextTests(unittest.TestCase):
    def test_estimate_and_fit_context_count_images(self):
        att = {"url": "https://img.org/a.png", "data": "QUJD"}
        base = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"},
                {"role": "tool", "tool_name": "view_image", "content": "[imagem vista: https://img.org/a.png]"}]
        with_img = base[:2] + [{**base[2], context.ATTACH: [att, att]}]
        self.assertEqual(context.estimate_tokens(with_img, []) - context.estimate_tokens(base, []), 2 * context.IMAGE_TOKENS)
        # imagens antigas do pedido saem antes da conversa antiga; a mais recente fica
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "x" * 3000}, {"role": "assistant", "content": "y"},
                {"role": "user", "content": "u"},
                {"role": "tool", "content": "[imagem vista: 1]", context.ATTACH: [att]},
                {"role": "tool", "content": "[imagem vista: 2]", context.ATTACH: [att]}]
        out, compacted = context.fit_context(msgs, [], context.RESERVE_TOKENS + 2000)
        self.assertTrue(compacted)
        self.assertNotIn(context.ATTACH, out[4])
        self.assertEqual(out[5][context.ATTACH], [att])
        self.assertEqual(out[1]["content"], "x" * 3000)                        # a conversa antiga ficou
        self.assertIn(context.ATTACH, msgs[4])                                # o original não muda

    def test_attach_images_and_recent_images(self):
        att = lambda n: {"url": f"https://img.org/{n}.png", "data": str(n)}
        msgs = [{"role": "user", "content": "u", "images": ["X"]},
                {"role": "tool", "tool_name": "review_images", "content": "r", context.ATTACH: [att(1), att(2)]},
                {"role": "tool", "tool_name": "view_image", "content": "v", context.ATTACH: [att(3), att(4)]}]
        recent = context.recent_images(msgs, 3)
        self.assertNotIn(context.ATTACH, recent[1])
        self.assertEqual(len(recent[2][context.ATTACH]), 2)
        self.assertEqual(len(context.recent_images(msgs[2:], 1)[0][context.ATTACH]), 1)
        out = context.attach_images(msgs)
        self.assertEqual([m["role"] for m in out], ["user", "tool", "user", "tool", "user"])
        self.assertNotIn("images", out[0])
        self.assertEqual(out[2]["images"], ["1", "2"])
        self.assertIn("(1) https://img.org/1.png (2) https://img.org/2.png", out[2]["content"])
        self.assertTrue(all(context.ATTACH not in m for m in out))

    def test_compact_history_replaces_an_answer_corrected_after_review(self):
        h = [{"role": "user", "content": "gato"},
             {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "search_images", "arguments": {"query": "gato"}}}]},
             {"role": "tool", "content": "1. ..."},
             {"role": "assistant", "content": "![x](https://img.org/cao.png)"},
             {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "review_images", "arguments": {"urls": []}}}]},
             {"role": "tool", "content": "Conferência"},
             {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "view_image", "arguments": {"url": "https://img.org/gato.png"}}}]},
             {"role": "tool", "content": "[imagem vista: https://img.org/gato.png]"},
             {"role": "assistant", "content": "![x](https://img.org/gato.png)"},
             {"role": "user", "content": "valeu"}]
        out = context.compact_history(h)
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "user"])
        self.assertTrue(out[1]["content"].startswith("![x](https://img.org/gato.png)"))
        self.assertIn("search_images gato ✓ · view_image https://img.org/gato.png ✓", out[1]["content"])
        self.assertNotIn("review_images", out[1]["content"])

    def test_echo_of_the_attachment_marks_is_removed(self):
        t = "[Anexo do sistema, não escrito pelo usuário: a imagem]\nÉ um gato.\n[imagem vista: https://x/a.png]"
        self.assertEqual(context.strip_echo(t), "É um gato.")


class VisionDetectionTests(unittest.TestCase):
    class Show(BaseHTTPRequestHandler):
        replies, hits = {}, []

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            type(self).hits.append((self.path, body["model"]))
            status, out = type(self).replies.get(body["model"], (404, b'{"error":"model not found"}'))
            self.send_response(status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    def setUp(self):
        self.Show.hits = []
        self.Show.replies = {"vl": (200, json.dumps({"capabilities": ["completion", "vision", "tools"]}).encode()),
                             "texto": (200, json.dumps({"capabilities": ["completion", "tools"]}).encode()),
                             "velho": (200, b'{"modelfile": "..."}'), "quebrado": (200, b"nao e json")}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self.Show)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        p = mock.patch.object(server, "OLLAMA_URL", f"http://127.0.0.1:{self.httpd.server_address[1]}")
        p.start()
        self.addCleanup(p.stop)
        server._caps_cache.clear()

    def test_capabilities_cache_and_failures(self):
        self.assertTrue(server.model_has_vision("vl"))
        self.assertFalse(server.model_has_vision("texto"))
        self.assertFalse(server.model_has_vision("velho"))                    # Ollama antigo, sem `capabilities`
        self.assertFalse(server.model_has_vision("quebrado"))
        self.assertFalse(server.model_has_vision("nao-existe"))               # 404
        self.assertTrue(server.model_has_vision("vl"))
        self.assertEqual([h for h in self.Show.hits if h[1] == "vl"], [("/api/show", "vl")])   # cache
        server.model_has_vision("nao-existe")
        self.assertEqual(len([h for h in self.Show.hits if h[1] == "nao-existe"]), 2)         # falha não fica no cache
        with mock.patch.object(server, "OLLAMA_URL", "http://127.0.0.1:1"):
            self.assertFalse(server.model_has_vision("outro"))                # Ollama fora do ar: sem visão, sem erro

    def test_uses_the_local_opener_without_proxy(self):
        with mock.patch.object(server, "ollama_open", wraps=server.ollama_open) as op, \
             mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
            self.assertTrue(server.model_has_vision("vl"))
        self.assertEqual(op.call_args.args[0].full_url, server.OLLAMA_URL + "/api/show")


class VisionServerTests(unittest.TestCase):
    """Servidor de verdade (Ollama falso com "vision"): a imagem chega em base64 ao Ollama e nunca ao history.json."""

    def start(self, script, capabilities):
        self.ollama = FakeOllama(script, capabilities).start()
        self.addCleanup(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url).start()
        self.addCleanup(self.srv.stop)
        server.WEB = True                                   # o HarnessServer restaura no stop
        server._caps_cache.clear()
        self.port = int(self.srv.url.rsplit(":", 1)[1])
        self.net = Net(IMAGES)
        p = mock.patch.object(web, "_request", side_effect=self.net)
        p.start()
        self.addCleanup(p.stop)
        web._image_cache.clear()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw

    def script(self, body):
        if "tools" not in body:                             # a chamada isolada que descreve a imagem
            return "Um gato laranja num sofá."
        last = body["messages"][-1]
        if last["role"] == "user" and not last.get("images"):
            return call("view_image", url="https://img.org/gato.png")
        return "É um gato laranja."

    def test_image_goes_to_ollama_in_base64_and_never_to_history(self):
        self.start(self.script, ["completion", "vision", "tools"])
        sid = json.loads(self.req("POST", "/api/sessions", {})[1])["id"]
        status, raw = self.req("POST", f"/api/sessions/{sid}/chat", {"message": "o que tem em https://img.org/gato.png ?"})
        self.assertEqual(status, 200)
        self.assertNotIn(b64(IMAGES["https://img.org/gato.png"]).encode(), raw)          # nem nos eventos
        self.assertEqual(self.ollama.shows, [{"model": "qwen3:8b"}])
        reqs = [r for r in self.ollama.requests if "tools" in r]
        described = [r for r in self.ollama.requests if "tools" not in r]
        self.assertEqual(len(reqs), 2)
        self.assertIn("view_image", [t["function"]["name"] for t in reqs[0]["tools"]])
        # o próprio agente (tem "vision") descreve a imagem numa chamada isolada; a conversa recebe só o texto
        self.assertEqual(len(described), 1)
        self.assertEqual(described[0]["model"], "qwen3:8b")
        self.assertEqual(images_in(described[0]["messages"]), [b64(IMAGES["https://img.org/gato.png"])])
        self.assertEqual(images_in(reqs[1]["messages"]), [])
        self.assertIn("Um gato laranja num sofá.", json.dumps(reqs[1]["messages"], ensure_ascii=False))
        self.assertEqual({key for _, key in self.net.calls}, {f"sessao:{sid}"})
        hist_file = self.srv.sessions_dir / sid / "history.json"
        saved = hist_file.read_text()
        self.assertNotIn(b64(IMAGES["https://img.org/gato.png"]), saved)
        self.assertNotIn('"images"', saved)
        self.assertNotIn(context.ATTACH, saved)
        self.assertIn("[imagem vista: https://img.org/gato.png]", saved)
        # o pedido seguinte não reenvia a imagem antiga
        self.ollama.script = lambda body: "Sim."
        self.req("POST", f"/api/sessions/{sid}/chat", {"message": "e a cor?"})
        self.assertEqual(images_in(self.ollama.requests[-1]["messages"]), [])
        self.assertEqual(len(self.ollama.shows), 1)                                      # capacidade em cache

    def test_model_without_vision_gets_no_view_image(self):
        self.start(lambda body: "Oi.", ["completion", "tools"])
        sid = json.loads(self.req("POST", "/api/sessions", {})[1])["id"]
        self.req("POST", f"/api/sessions/{sid}/chat", {"message": "oi"})
        tools = [t["function"]["name"] for t in self.ollama.requests[0]["tools"]]
        self.assertNotIn("view_image", tools)
        self.assertIn("show_image", tools)
        self.assertEqual(self.ollama.requests[0]["tools"], agent.available_tools(True))

    def test_web_off_never_asks_for_capabilities(self):
        self.start(lambda body: "Oi.", ["completion", "vision", "tools"])
        server.WEB = False
        self.req("POST", "/api/chat", {"messages": [{"role": "user", "content": "oi"}]})
        self.assertEqual(self.ollama.shows, [])
        self.assertNotIn("view_image", [t["function"]["name"] for t in self.ollama.requests[0]["tools"]])


if __name__ == "__main__":
    unittest.main()


class ProfileVisionModelTests(unittest.TestCase):
    def test_vision_model_file_roundtrip_and_validation(self):
        import profiles
        with tempfile.TemporaryDirectory() as d:
            p = profiles.Profiles(d)
            p.save("Luna", model="qwen3:8b", vision_model="qwen3-vl:8b")
            self.assertEqual((p.model("Luna"), p.vision_model("Luna")), ("qwen3:8b", "qwen3-vl:8b"))
            self.assertEqual((Path(d) / "Luna" / "vision_model.txt").read_text(), "qwen3-vl:8b\n")
            self.assertEqual(p.get("Luna")["vision_model"], "qwen3-vl:8b")
            self.assertEqual(p.list()[0]["vision_model"], "qwen3-vl:8b")
            for bad in ("a b", "../x", 5):
                with self.assertRaises(profiles.ProfileError):
                    p.save("Luna", vision_model=bad)
            p.save("Luna", personality="x")                                     # sem o campo: mantém
            self.assertEqual(p.vision_model("Luna"), "qwen3-vl:8b")
            (Path(d) / "Luna" / "vision_model.txt").write_text("lixo com espaço")      # editado à mão, inválido: ignora
            self.assertEqual(p.vision_model("Luna"), "")
            p.save("Luna", vision_model="")
            self.assertFalse((Path(d) / "Luna" / "vision_model.txt").exists())
            self.assertEqual(p.model("Luna"), "qwen3:8b")


MODELS = [{"name": "agente:1", "digest": "a1"}, {"name": "olho:1", "digest": "o1"}, {"name": "visto:1", "digest": "v1"},
          {"name": "embed:1", "digest": "e1"}, {"name": "estranho:1", "digest": "x1"}]
CAPS = {"agente:1": ["completion", "tools"], "olho:1": ["completion", "vision"], "visto:1": ["completion", "tools", "vision"],
        "embed:1": ["embedding"], "estranho:1": None}


class ServerBase(unittest.TestCase):
    def start(self, script=lambda body: "Oi.", web_on=True):
        self.ollama = FakeOllama(script, ("completion", "tools"), model_caps=CAPS, models=MODELS).start()
        self.addCleanup(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url).start()
        self.addCleanup(self.srv.stop)
        server.WEB = web_on
        server._caps_cache.clear()
        server._describe_cache.clear()
        self.port = int(self.srv.url.rsplit(":", 1)[1])
        self.net = Net(IMAGES)
        p = mock.patch.object(web, "_request", side_effect=self.net)
        p.start()
        self.addCleanup(p.stop)
        web._image_cache.clear()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw

    def shows(self):
        return [b["model"] for b in self.ollama.shows]


class ModelsAndProfileValidationTests(ServerBase):
    def test_models_come_with_capabilities_cached_by_digest(self):
        self.start()
        data = json.loads(self.req("GET", "/api/models")[1])
        self.assertEqual(data["models"], sorted(CAPS))
        self.assertEqual(data["capabilities"], CAPS)                           # 404 no /api/show = desconhecidas (null)
        n = len(self.shows())
        self.req("GET", "/api/models")
        self.assertEqual(self.shows()[n:], ["estranho:1"])                     # só a falha é refeita; o resto vem do cache
        self.ollama.models = [{**m, "digest": "a2"} if m["name"] == "agente:1" else m for m in MODELS if m["name"] != "olho:1"]
        n = len(self.shows())
        data = json.loads(self.req("GET", "/api/models")[1])
        self.assertEqual(sorted(self.shows()[n:]), ["agente:1", "estranho:1"])   # mudou o digest: pergunta de novo
        self.assertNotIn("olho:1", data["capabilities"])
        self.assertNotIn((server.OLLAMA_URL, "olho:1"), server._caps_cache)      # removido: sai do cache

    def test_profile_save_checks_capabilities(self):
        self.start()
        put = lambda body: self.req("PUT", "/api/profiles/Luna", {"personality": "x", **body})
        status, raw = put({"model": "olho:1"})
        self.assertEqual(status, 400)
        self.assertIn("não aceita ferramentas", json.loads(raw)["error"])
        status, raw = put({"vision_model": "agente:1"})
        self.assertEqual(status, 400)
        self.assertIn("não vê imagens", json.loads(raw)["error"])
        self.assertIsNone(server.PROFILES.get("Luna"))                          # nada foi gravado
        self.ollama.model_caps["nao-instalado:1"] = None                          # o Ollama responde 404
        self.assertEqual(put({"model": "estranho:1", "vision_model": "nao-instalado:1"})[0], 200)   # desconhecidas passam
        self.assertEqual(put({"model": "agente:1", "vision_model": "olho:1"})[0], 200)
        self.assertEqual(json.loads(self.req("GET", "/api/profiles/Luna")[1])["vision_model"], "olho:1")
        self.assertEqual(put({"vision_model": ""})[0], 200)
        self.assertEqual(server.PROFILES.vision_model("Luna"), "")


def vision_script(described="Um gato laranja num sofá."):
    """Ollama falso: a chamada isolada do modelo de imagem (sem tools) descreve; o agente olha uma imagem e responde."""
    def script(body):
        if "tools" not in body:
            return described
        last = body["messages"][-1]
        if last["role"] == "user" and not last.get("images"):
            return call("view_image", url="https://img.org/gato.png")
        return "É um gato."
    return script


class ImageModelTests(ServerBase):
    def chat(self, profile):
        sid = json.loads(self.req("POST", "/api/sessions", {})[1])["id"]
        status, raw = self.req("POST", f"/api/sessions/{sid}/chat", {"message": "o que tem em https://img.org/gato.png ?", "profile": profile})
        self.assertEqual(status, 200)
        return sid, json.loads((self.srv.sessions_dir / sid / "history.json").read_text())

    def agent_requests(self):
        return [r for r in self.ollama.requests if "tools" in r]

    def describe_requests(self):
        return [r for r in self.ollama.requests if "tools" not in r]

    def test_the_image_model_describes_and_the_agent_only_gets_text(self):
        self.start(vision_script())
        server.PROFILES.save("Luna", model="agente:1", vision_model="olho:1")
        sid, hist = self.chat("Luna")
        desc = self.describe_requests()
        self.assertEqual(len(desc), 1)
        self.assertEqual(desc[0]["model"], "olho:1")
        self.assertIs(desc[0]["think"], False)
        self.assertIs(desc[0]["stream"], False)
        self.assertEqual(len(desc[0]["messages"]), 1)                             # sem histórico
        self.assertEqual(desc[0]["messages"][0]["images"], [b64(IMAGES["https://img.org/gato.png"])])
        agent_reqs = self.agent_requests()
        self.assertTrue(all(r["model"] == "agente:1" for r in agent_reqs))
        self.assertIn("view_image", [t["function"]["name"] for t in agent_reqs[0]["tools"]])
        self.assertEqual([i for r in agent_reqs for i in images_in(r["messages"])], [])   # o agente não recebe imagem
        tool = next(m for m in hist if m.get("tool_name") == "view_image")
        self.assertIn(agent.DESCRIPTION_HEAD, tool["content"])
        self.assertIn("Um gato laranja num sofá.", tool["content"])
        self.assertIn("Um gato laranja num sofá.", json.dumps(agent_reqs[-1]["messages"], ensure_ascii=False))
        self.assertEqual({key for _, key in self.net.calls}, {f"sessao:{sid}"})
        # cache por modelo + URL: o mesmo pedido de novo não chama o modelo de imagem
        self.chat("Luna")
        self.assertEqual(len(self.describe_requests()), 1)

    def test_review_uses_the_image_model_too(self):
        def script(body):
            if "tools" not in body:
                return "Um cachorro."
            last = body["messages"][-1]
            if last["role"] == "user":
                return "Aqui: ![gato](https://img.org/gato.png)"
            return "OK"
        self.start(script)
        server.PROFILES.save("Luna", model="agente:1", vision_model="olho:1")
        _, hist = self.chat("Luna")
        review = next(m for m in hist if m.get("tool_name") == "review_images")
        self.assertIn("Um cachorro.", review["content"])
        self.assertIn("Descrições feitas pelo modelo de imagem", review["content"])
        self.assertEqual([i for r in self.agent_requests() for i in images_in(r["messages"])], [])
        self.assertEqual(hist[-1], {"role": "assistant", "content": ""})

    def test_fallbacks(self):
        self.start(vision_script())
        # modelo de imagem sem "vision": ignorado; o agente com visão descreve a imagem para si mesmo (chamada isolada)
        server._describe_cache.clear()
        server.PROFILES.save("A", model="visto:1", vision_model="agente:1")
        self.chat("A")
        self.assertEqual([r["model"] for r in self.describe_requests()], ["visto:1"])
        self.assertFalse(any(images_in(r["messages"]) for r in self.agent_requests()))
        # o mesmo modelo nos dois campos: idem
        self.ollama.requests.clear()
        server._describe_cache.clear()
        server.PROFILES.save("B", model="visto:1", vision_model="visto:1")
        self.chat("B")
        self.assertEqual([r["model"] for r in self.describe_requests()], ["visto:1"])
        self.assertFalse(any(images_in(r["messages"]) for r in self.agent_requests()))
        # nenhum dos dois vê: sem view_image
        self.ollama.requests.clear()
        server.PROFILES.save("C", model="agente:1", vision_model="embed:1")
        self.chat("C")
        self.assertNotIn("view_image", [t["function"]["name"] for t in self.agent_requests()[0]["tools"]])
        self.assertEqual(self.describe_requests(), [])

    def test_describer_errors_and_cache(self):
        self.start(lambda body: "  <think>hm</think> Um logotipo azul. ")
        d = server.image_describer("olho:1")
        self.assertEqual(d("https://img.org/a.png", "QUJD"), "Um logotipo azul.")
        self.assertEqual(d("https://img.org/a.png", "QUJD"), "Um logotipo azul.")
        self.assertEqual(len(self.ollama.requests), 1)
        server.image_describer("outro:1")("https://img.org/a.png", "QUJD")         # outro modelo: outra entrada
        self.assertEqual(len(self.ollama.requests), 2)
        self.assertNotIn("tools", self.ollama.requests[0])
        with mock.patch.object(server, "OLLAMA_URL", "http://127.0.0.1:1"):
            with self.assertRaises(agent.DescribeError):
                server.image_describer("olho:1")("https://img.org/b.png", "QUJD")
        self.ollama.script = lambda body: ""
        with self.assertRaises(agent.DescribeError):
            server.image_describer("olho:1")("https://img.org/c.png", "QUJD")
        # no view_image, a falha vira um erro claro para o agente
        msgs, sent, _ = run("veja https://img.org/gato.png", [lambda m: call("view_image", url="https://img.org/gato.png"),
                                                             lambda m: text("ok")], IMAGES,
                            describe=lambda u, data: (_ for _ in ()).throw(agent.DescribeError("o modelo de imagem caiu")))
        self.assertEqual(msgs[1]["content"], "Erro: o modelo de imagem caiu")
        self.assertEqual(images_in(sent[-1]), [])
