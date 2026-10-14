import contextlib
import json
import os
import stat
import struct
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import agent
import web

_hooks = {}


def setUpModule():
    """Estes testes são do modo direto e sem torsocks, qualquer que seja o settings.json da máquina (o import do
    server liga os ganchos à configuração real)."""
    _hooks.update(tor=web.tor_enabled, cmd=agent.torsocks_proxy)
    web.tor_enabled = lambda: False
    agent.torsocks_proxy = lambda: None


def tearDownModule():
    web.tor_enabled, agent.torsocks_proxy = _hooks["tor"], _hooks["cmd"]

DDG_SAMPLE = """
<div class="result"><h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&rut=x">Exemplo <b>A</b></a></h2>
<a class="result__snippet" href="x">Um trecho <b>com</b> negrito</a></div>
<div class="result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Anuncio</a></div>
<div class="result"><a class="result__a" href="https://example.org/b">Exemplo B</a>
<a class="result__snippet">Outro trecho</a></div>
"""


class WebTests(unittest.TestCase):
    def test_html_to_text_drops_scripts_and_keeps_structure(self):
        html = "<html><head><title>T</title><style>a{}</style></head><body><h1>Oi</h1><script>x()</script><p>um  <b>dois</b></p></body></html>"
        self.assertEqual(web.html_to_text(html), "T\nOi\n\num dois")

    def test_parse_ddg_unwraps_urls_and_skips_ads(self):
        r = web.parse_ddg(DDG_SAMPLE)
        self.assertEqual([x["url"] for x in r], ["https://example.com/a", "https://example.org/b"])
        self.assertEqual(r[0]["title"], "Exemplo A")
        self.assertEqual(r[0]["snippet"], "Um trecho com negrito")

    def test_private_addresses_are_blocked(self):
        for url in ("http://127.0.0.1:11434/", "http://localhost/", "http://192.168.0.1/", "http://169.254.169.254/",
                    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "ftp://example.com/"):
            with self.assertRaises(web.WebError, msg=url):
                web.check_url(url)

    def test_tool_wraps_untrusted_content(self):
        with mock.patch.object(web, "fetch_page", return_value=("conteudo", [])):
            out = agent.run_tool(Path("."), "fetch_url", {"url": "https://x"})
        self.assertIn("não confiável", out)
        self.assertTrue(out.endswith("conteudo"))


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00"


BING_SAMPLE = (
    '<a class="iusc" style="x" m="{&quot;murl&quot;:&quot;https://a.org/gato.jpg&quot;,&quot;turl&quot;:&quot;https://ts1.mm.bing.net/th?id=1&quot;,'
    '&quot;t&quot;:&quot;\ue000Gato\ue001 fofo&quot;,&quot;purl&quot;:&quot;https://a.org&quot;}"></a>'
    '<a class="iusc" m="{&quot;murl&quot;:&quot;https://a.org/logo.svg&quot;,&quot;turl&quot;:&quot;t&quot;,&quot;t&quot;:&quot;svg&quot;}"></a>'
    '<a class="iusc" m="{&quot;murl&quot;:&quot;javascript:x&quot;,&quot;t&quot;:&quot;ruim&quot;}"></a>')


class ImageSearchTests(unittest.TestCase):
    def test_parse_bing_images(self):
        r = web.parse_bing_images(BING_SAMPLE)
        self.assertEqual(r, [{"title": "Gato fofo", "url": "https://a.org/gato.jpg", "thumb": "https://ts1.mm.bing.net/th?id=1"}])

    def test_source_order_ddg_then_bing_then_commons(self):
        ddg_r = [{"title": f"d{i}", "url": f"https://d.org/{i}.jpg", "thumb": ""} for i in range(4)]
        web_r = [{"title": f"w{i}", "url": f"https://w.org/{i}.jpg", "thumb": ""} for i in range(5)]
        com_r = [{"title": f"c{i}", "url": f"https://c.org/{i}.jpg", "thumb": ""} for i in range(5)]
        calls = []

        def src(name, rows):
            def fn(q, n):
                calls.append(name)
                return rows[:n]
            return fn

        def boom(name):
            def fn(q, n):
                calls.append(name)
                raise web.WebError("429")
            return fn

        def numbered(out):
            return [ln for ln in out.splitlines() if ln[:1].isdigit()]

        def patched(ddg, bing, commons):
            return (mock.patch.object(web, "_ddg_images", ddg), mock.patch.object(web, "_web_images", bing),
                    mock.patch.object(web, "_commons_images", commons))

        with contextlib.ExitStack() as st:                          # DDG basta: as outras nem são consultadas
            for p in patched(src("ddg", ddg_r + [{"title": "x", "url": "https://d.org/4.jpg", "thumb": ""}] * 3),
                             src("bing", web_r), src("commons", com_r)):
                st.enter_context(p)
            out = web.search_images("x", 4)
        self.assertEqual(numbered(out), ["1. [ddg] d0", "2. [ddg] d1", "3. [ddg] d2", "4. [ddg] d3"])
        self.assertEqual(calls, ["ddg"])
        calls.clear()
        dup = [{"title": "repetida", "url": "https://D.org/0.jpg", "thumb": ""}]
        with contextlib.ExitStack() as st:                          # pouco no DDG: completa com Bing, sem duplicar
            for p in patched(src("ddg", ddg_r[:2]), src("bing", dup + web_r), src("commons", com_r)):
                st.enter_context(p)
            out = web.search_images("x", 6)
        self.assertEqual(numbered(out), ["1. [ddg] d0", "2. [ddg] d1", "3. [bing] w0", "4. [bing] w1", "5. [bing] w2", "6. [bing] w3"])
        self.assertEqual(calls, ["ddg", "bing"])
        calls.clear()
        with contextlib.ExitStack() as st:                          # DDG falha: Bing; Bing falha também: Commons
            for p in patched(boom("ddg"), boom("bing"), src("commons", com_r)):
                st.enter_context(p)
            self.assertEqual(numbered(web.search_images("x", 2)), ["1. [commons] c0", "2. [commons] c1"])
        self.assertEqual(calls, ["ddg", "bing", "commons"])
        with contextlib.ExitStack() as st:
            for p in patched(boom("ddg"), boom("bing"), boom("commons")):
                st.enter_context(p)
            with self.assertRaises(web.WebError) as cm:
                web.search_images("x")
        self.assertIn("ddg: 429; bing: 429; commons: 429", str(cm.exception))
        calls.clear()
        with contextlib.ExitStack() as st:                          # "web": DDG e Bing, nunca o Commons
            for p in patched(src("ddg", ddg_r[:1]), src("bing", web_r[:1]), src("commons", com_r)):
                st.enter_context(p)
            self.assertEqual(numbered(web.search_images("x", 4, "web")), ["1. [ddg] d0", "2. [bing] w0"])
            self.assertEqual(numbered(web.search_images("x", 2, "commons")), ["1. [commons] c0", "2. [commons] c1"])
        self.assertEqual(calls, ["ddg", "bing", "commons"])


# Resposta do i.js gravada (outubro de 2026, "orange cat"), encurtada, mais casos sintéticos para o filtro.
DDG_JSON = json.dumps({"ads": None, "next": "i.js?q=orange%20cat&o=json&p=1&s=100&u=bing&f=,,,,,&l=wt-wt", "query": "orange cat",
                       "response_type": "images", "vqd": {"orange%20cat": "4-224362605845601136254153052658356626461"}, "results": [
    {"encoding_format": "webp", "height": 600, "image": "https://cdn.org/gato.webp", "source": "Bing", "thumbnail": "https://tse1.mm.bing.net/th/id/OIP.w?pid=Api",
     "title": "Gato em WebP", "url": "https://cdn.org/p", "width": 800},
    {"discovery_date": "2024-07-28T10:00:00.0000000Z", "encoding_format": "jpeg", "height": 2453,
     "image": "https://a-z-animals.com/media/2023/02/iStock-1442909618-2048x1280.jpg", "image_token": "bd59", "source": "Bing",
     "thumbnail": "https://tse2.mm.bing.net/th/id/OIP.kDyLNcki7q2S60Ae9_CrdQHaEo?r=0&pid=Api", "thumbnail_token": "1acf",
     "title": "Orange Tabby Cats: Everything You Need to Know - A-Z Animals", "url": "https://a-z-animals.com/pets/cats/", "width": 3924},
    {"image": "https://cdn.org/sem-extensao?id=7", "title": "Sem   campos &amp; extras"},
    {"encoding_format": "svg", "image": "https://cdn.org/desenho", "title": "SVG pelo formato"},
    {"image": "https://cdn.org/logo.svg", "title": "SVG pela extensão", "width": 100, "height": 100},
    {"image": "javascript:alert(1)", "title": "ruim"}, {"image": "", "title": "vazia"}, "lixo", None,
    {"encoding_format": "png", "height": "711", "image": "https://cdn.org/b.png", "thumbnail": "data:x", "title": "PNG", "width": "474"}]})


class DuckDuckGoImagesTests(unittest.TestCase):
    def test_vqd_in_different_formats(self):
        self.assertEqual(web.parse_ddg_vqd('x,rl="us-en",vqd="4-224362605845601136254153052658356626461",safe_ddg=0'),
                         "4-224362605845601136254153052658356626461")
        self.assertEqual(web.parse_ddg_vqd("DDG.deep.initialize('/d.js?q=a&vqd=4-1234567890&bing_market=en-US')"), "4-1234567890")
        self.assertEqual(web.parse_ddg_vqd("vqd='3-998877'"), "3-998877")
        self.assertEqual(web.parse_ddg_vqd('{"vqd": "4-55"}'), "")             # chave JSON com aspas: não é o formato da página
        self.assertEqual(web.parse_ddg_vqd("<html>sem token</html>"), "")

    def test_parse_results_filters_and_orders(self):
        r = web.parse_ddg_images(DDG_JSON)
        self.assertEqual([x["url"] for x in r], ["https://a-z-animals.com/media/2023/02/iStock-1442909618-2048x1280.jpg",
                                                 "https://cdn.org/b.png", "https://cdn.org/sem-extensao?id=7", "https://cdn.org/gato.webp"])
        self.assertEqual(r[0]["title"], "Orange Tabby Cats: Everything You Need to Know - A-Z Animals (3924x2453)")
        self.assertEqual(r[0]["thumb"], "https://tse2.mm.bing.net/th/id/OIP.kDyLNcki7q2S60Ae9_CrdQHaEo?r=0&pid=Api")
        self.assertEqual(r[1], {"title": "PNG (474x711)", "url": "https://cdn.org/b.png", "thumb": ""})
        self.assertEqual(r[2], {"title": "Sem campos & extras", "url": "https://cdn.org/sem-extensao?id=7", "thumb": ""})
        self.assertEqual(web.parse_ddg_images('{"results": []}'), [])
        for bad in ('{"challenge": {"cc": "sre"}}', "<html>", '["x"]', '{"results": "x"}'):
            with self.assertRaises(web.WebError):
                web.parse_ddg_images(bad)

    def test_requests_go_through_the_single_exit_with_the_fixed_referer(self):
        seen = []

        def fake(url, accept, data=None, limit=web.MAX_BYTES, force_tor=False, referer=None):
            seen.append((url, referer))
            if "i.js" in url:
                return "application/x-javascript", "utf-8", DDG_JSON.encode()
            return "text/html", "utf-8", b'<script>vqd="4-123",safe_ddg=0</script>'
        with mock.patch.object(web, "_request", side_effect=fake):
            r = web._ddg_images("gato laranja", 2)
        self.assertEqual(len(r), 2)
        self.assertEqual(seen[0], ("https://duckduckgo.com/?q=gato+laranja&iax=images&ia=images&kp=-1", None))   # busca segura
        self.assertEqual(seen[1], ("https://duckduckgo.com/i.js?l=wt-wt&o=json&q=gato+laranja&vqd=4-123&f=,,,,,&p=1",
                                   "https://duckduckgo.com/"))
        out = None
        with mock.patch.object(web, "_request", side_effect=fake), mock.patch.object(web, "_web_images", lambda q, n: []), \
                mock.patch.object(web, "_commons_images", lambda q, n: []):
            out = web.search_images("gato", 6)
        self.assertIn("1. [ddg] Orange Tabby Cats: Everything You Need to Know - A-Z Animals (3924x2453)\n"
                      "https://a-z-animals.com/media/2023/02/iStock-1442909618-2048x1280.jpg\n"
                      "(miniatura, só se a original falhar: https://tse2.mm.bing.net/", out)

    def test_ddg_failures_fall_back_to_bing(self):
        for page, js in ((b"<html>bloqueado</html>", None), (b'vqd="4-1"', b'{"challenge": {}}'), (b'vqd="4-1"', None)):
            def fake(url, accept, data=None, limit=web.MAX_BYTES, force_tor=False, referer=None, page=page, js=js):
                if "bing.com" in url:
                    return "text/html", "utf-8", BING_SAMPLE.encode()
                if "i.js" in url:
                    if js is None:
                        raise web.WebError("HTTP 403 em i.js")
                    return "application/json", "utf-8", js
                return "text/html", "utf-8", page
            with mock.patch.object(web, "_request", side_effect=fake), mock.patch.object(web, "_commons_images", lambda q, n: []):
                out = web.search_images("gato", 3)
            self.assertTrue(out.startswith("1. [bing] Gato fofo\nhttps://a.org/gato.jpg"), out)

    def test_referer_header_only_when_asked_and_no_cookies(self):
        captured = []

        class Opener:
            def open(self, req, timeout):
                captured.append(dict(req.header_items()))
                raise urllib.error.URLError("parou aqui")
        with mock.patch.object(web, "_opener", Opener()), mock.patch.object(web, "check_url", lambda u: None):
            for ref in (None, web.DDG_URL):
                with self.assertRaises(web.WebError):
                    web._request("https://duckduckgo.com/i.js", "application/json", referer=ref)
        self.assertEqual(captured[0], {"User-agent": web.UA, "Accept": "application/json"})
        self.assertEqual(captured[1], {"User-agent": web.UA, "Accept": "application/json", "Referer": "https://duckduckgo.com/"})
        self.assertFalse(any(isinstance(h, urllib.request.HTTPCookieProcessor) for h in web._opener.handlers + web._tor_opener.handlers))


class ImageTests(unittest.TestCase):
    def test_image_info_reads_headers(self):
        jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + \
               b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 480, 640) + b"\x03" + b"\x00" * 12
        vp8x = b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00" + (299).to_bytes(3, "little") + (199).to_bytes(3, "little")
        self.assertEqual(web.image_info(_png(300, 200)), ("image/png", 300, 200))
        self.assertEqual(web.image_info(b"GIF89a" + struct.pack("<HH", 10, 20) + b"\x00" * 8), ("image/gif", 10, 20))
        self.assertEqual(web.image_info(jpeg), ("image/jpeg", 640, 480))
        self.assertEqual(web.image_info(vp8x), ("image/webp", 300, 200))
        self.assertIsNone(web.image_info(b"<html><script>alert(1)</script></html>"))
        self.assertIsNone(web.image_info(b"\x89PNG"))

    def test_fetch_image_rejects_non_images_and_trusts_content_over_header(self):
        web._image_cache.clear()
        with mock.patch.object(web, "_request", return_value=("image/png", "utf-8", b"<html>oi</html>")):
            with self.assertRaises(web.WebError):
                web.fetch_image("https://x/a.png")
        with mock.patch.object(web, "_request", return_value=("text/plain", "utf-8", _png(30, 20))):
            img = web.fetch_image("https://x/b")
        self.assertEqual((img.ctype, img.width, img.height), ("image/png", 30, 20))

    def test_show_image_tool_reports_size_and_errors(self):
        web._image_cache.clear()
        with mock.patch.object(web, "_request", return_value=("image/png", "utf-8", _png(800, 600))):
            out = agent.run_tool(Path("."), "show_image", {"url": "https://x/c.png", "width": "50%"})
        self.assertIn("800x600", out)
        out = agent.run_tool(Path("."), "show_image", {"url": "http://127.0.0.1/x.png"})
        self.assertTrue(out.startswith("Erro:"))

    def test_page_images_resolves_urls_and_skips_icons(self):
        html = ('<img src="/a/foto.jpg" alt="Uma foto"><img src="logo.png"><img src="x.png" width="16" height="16">'
                '<img src="data:image/gif;base64,AAAA"><img data-src="https://o.com/lazy.webp"><img src="/wordmark.svg">')
        r = web.page_images(html, "https://site.com/p/q")
        self.assertEqual(r, [("https://site.com/a/foto.jpg", "Uma foto"), ("https://o.com/lazy.webp", "")])


class EnvironmentTests(unittest.TestCase):
    def test_parse_os_release(self):
        text = 'NAME="Arch Linux"\nPRETTY_NAME="Arch Linux"\nID=arch\n'
        self.assertEqual(agent.parse_os_release(text), "Arch Linux")
        self.assertEqual(agent.parse_os_release("ID=x"), "")

    def test_prompt_names_real_system_and_package_manager(self):
        agent.environment_info.cache_clear()
        text = 'PRETTY_NAME="Arch Linux"\n'
        with mock.patch.object(Path, "read_text", return_value=text), \
             mock.patch.object(agent.shutil, "which", side_effect=lambda n: "/usr/bin/" + n if n in ("pacman", "gcc") else None):
            prompt = agent.system_prompt(Path("/w"))
        agent.environment_info.cache_clear()
        self.assertIn("Arch Linux", prompt)
        self.assertIn("pacman -S --noconfirm", prompt)
        self.assertNotIn("apt-get install", prompt)
        self.assertIn("gcc", prompt)
        self.assertIn("Nunca devolva uma lista de comandos", prompt)


class OneToolPerStepTests(unittest.TestCase):
    def test_only_first_call_runs_and_model_is_told(self):
        def call(cmd):
            return {"function": {"name": "run_command", "arguments": {"command": cmd}}}
        seen = []

        def stream(msgs, tools):
            seen.append(msgs)
            if msgs[-1]["role"] == "user":
                yield {"message": {"tool_calls": [call("echo compilou"), call("echo executou")]}}
            else:
                yield {"message": {"content": "feito"}}
        events = []
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": "x"}], stream, events.append,
                           lambda n, a: (True, "", None), Path(d))
        msgs = [e["message"] for e in events if e["type"] == "message"]
        self.assertEqual(len(msgs[0]["tool_calls"]), 1)            # histórico só guarda a chamada executada
        tool_results = [m["content"] for m in msgs if m["role"] == "tool"]
        self.assertEqual(len(tool_results), 1)
        self.assertIn("compilou", tool_results[0])
        self.assertNotIn("executou", " ".join(tool_results))
        self.assertIn("só esta foi executada", tool_results[0])
        self.assertEqual(msgs[-1]["content"], "feito")


class InlineImageCheckTests(unittest.TestCase):
    def run_turn(self, replies, request, known="https://x.org/inventada.png https://x.org/boa.png https://x.org/ok.png https://x.org/a.png"):
        """replies: respostas do modelo, em ordem. request: substitui web._request. known: URLs que o usuário 'forneceu'."""
        it = iter(replies)
        sent = []

        def stream(msgs, tools):
            sent.append(list(msgs))
            yield {"message": {"content": next(it)}}
        events = []
        web._image_cache.clear()
        with mock.patch.object(web, "_request", side_effect=request), tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": "x " + known}], stream, events.append, lambda n, a: (True, "", None), Path(d))
        return [e["message"] for e in events if e["type"] == "message"], sent

    def test_broken_inline_image_gives_the_model_a_chance_to_fix(self):
        def request(url, *a, **k):
            if "inventada" in url:
                raise web.WebError("HTTP 404 em " + url)
            return ("image/png", "utf-8", _png(10, 10))
        msgs, sent = self.run_turn(["Veja ![x](https://x.org/inventada.png){align=right}", "Veja ![x](https://x.org/boa.png){align=right}"], request)
        self.assertEqual([m["role"] for m in msgs], ["assistant", "assistant", "tool", "assistant"])
        self.assertEqual(msgs[1]["tool_calls"][0]["function"]["name"], "check_images")
        self.assertIn("inventada.png: HTTP 404", msgs[2]["content"])
        self.assertIn("inventada.png", " ".join(m["content"] for m in sent[1]))   # o modelo viu o erro
        self.assertIn("boa.png", msgs[3]["content"])

    def test_valid_inline_images_cost_no_extra_turn(self):
        msgs, _ = self.run_turn(["![x](https://x.org/ok.png =50x)"], lambda *a, **k: ("image/png", "utf-8", _png(10, 10)))
        self.assertEqual(len(msgs), 1)

    def test_gives_up_after_two_fixes(self):
        def boom(url, *a, **k):
            raise web.WebError("HTTP 404")
        msgs, _ = self.run_turn(["![x](https://x.org/a.png)"] * 3, boom)
        self.assertEqual([m["role"] for m in msgs].count("assistant"), 3 + 2)   # 3 respostas + 2 chamadas sintéticas


class ImageTagTests(unittest.TestCase):
    def test_the_tag_from_the_screenshot_becomes_markdown_in_place(self):
        text = ('Olha só:\n<center><show_image url="https://thumb.wikimedia.org/x/960px-A.jpg?utm_source=c&utm_campaign=i" '
                'align="center" caption="Abobra tenuifolia 🌿" width="50%" /></center>\nFim.')
        self.assertEqual(agent.normalize_image_tags(text),
                         'Olha só:\n![](https://thumb.wikimedia.org/x/960px-A.jpg?utm_source=c&utm_campaign=i)'
                         '{width=50% align=center caption="Abobra tenuifolia 🌿"}\nFim.')

    def test_caption_cannot_break_out_of_the_attribute_list(self):
        out = agent.normalize_image_tags('<image>{"url": "https://x.org/a.png", "caption": "diz \\"oi\\" } ![z](https://evil)"}</image>')
        self.assertEqual(out, "![](https://x.org/a.png){caption=\"diz 'oi'   ![z](https://evil)\"}")

    def test_other_tag_forms(self):
        f = agent.normalize_image_tags
        self.assertEqual(f('<image>{"url": "https://x.org/a.png", "width": "300", "align": "right"}</image>'),
                         "![](https://x.org/a.png){width=300 align=right}")
        self.assertEqual(f("<image>https://x.org/b.jpg</image>"), "![](https://x.org/b.jpg)")
        self.assertEqual(f('<img src="https://x.org/c.png" alt="gato" width=120>'), "![gato](https://x.org/c.png){width=120}")
        self.assertEqual(f('<center>texto <img src="https://x.org/d.png"> mais</center>'), "texto ![](https://x.org/d.png){align=center} mais")
        self.assertEqual(f('<img src="https://x.org/Foo_(bar).png"/>'), "![](https://x.org/Foo_%28bar%29.png)")

    def test_unusable_tags_and_code_are_left_alone(self):
        f = agent.normalize_image_tags
        for keep in ('<img src="javascript:alert(1)">', "<image>{quebrado</image>", '<img alt="sem url">',
                     '```html\n<img src="https://x.org/a.png">\n```', 'use `<img src="https://x.org/a.png">` assim'):
            self.assertEqual(f(keep), keep)

    def test_run_turn_keeps_the_image_in_the_message(self):
        def stream(msgs, tools):
            yield {"message": {"content": 'Veja:\n<show_image url="https://x.org/a.png" align="center" width="50%"/>\nbonito, né?'}}
        events = []
        with mock.patch.object(web, "_request", return_value=("image/png", "utf-8", _png(50, 40))), \
             tempfile.TemporaryDirectory() as d:
            web._image_cache.clear()
            agent.run_turn([{"role": "user", "content": "x https://x.org/a.png"}], stream, events.append, lambda n, a: (True, "", None), Path(d))
        msgs = [e["message"] for e in events if e["type"] == "message"]
        self.assertEqual(len(msgs), 1)                                   # sem tool call, sem volta extra (a imagem carrega)
        self.assertEqual(msgs[0]["content"], "Veja:\n![](https://x.org/a.png){width=50% align=center}\nbonito, né?")


class ProtectedPathsTests(unittest.TestCase):
    def test_file_tools_refuse_protected_paths_inside_the_workspace(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d).resolve()
            (ws / "sessions" / "s1").mkdir(parents=True)
            (ws / "sessions" / "s1" / "history.json").write_text("segredo")
            (ws / "ok.txt").write_text("livre")
            old = agent.protected_paths
            agent.protected_paths = lambda: [ws / "sessions", ws / "prompt.md"]
            try:
                for name, args in (("read_file", {"path": "sessions/s1/history.json"}), ("list_dir", {"path": "sessions"}),
                                   ("write_file", {"path": "sessions/novo.txt", "content": "x"}), ("read_file", {"path": "./sessions/../sessions/s1/history.json"}),
                                   ("write_file", {"path": "prompt.md", "content": "x"})):
                    self.assertIn("dado privado do harness", agent.run_tool(ws, name, args), name)
                self.assertEqual(agent.run_tool(ws, "read_file", {"path": "ok.txt"}), "livre")
                self.assertFalse((ws / "sessions" / "novo.txt").exists())
            finally:
                agent.protected_paths = old


class KnownUrlGateTests(unittest.TestCase):
    """O modelo só pode mostrar imagens cuja URL veio de uma busca ou do usuário (nada de URL inventada)."""

    def run_model(self, user_text, steps, request=None):
        it, events = iter(steps), []
        request = request or (lambda *a, **k: ("image/png", "utf-8", _png(60, 40)))

        def stream(msgs, tools):
            return iter([next(it)(msgs)])
        web._image_cache.clear()
        with mock.patch.object(web, "_request", side_effect=request), tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": user_text}], stream, events.append, lambda n, a: (True, "", None), Path(d))
        return [e["message"] for e in events if e["type"] == "message"]

    @staticmethod
    def call(name, **args):
        return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}

    def test_show_image_with_an_invented_url_is_refused_then_works_after_a_search(self):
        found = "1. [web] Gato\nhttps://cdn.site.org/gatos/g1.jpg?utm_source=x&w=800\n(miniatura, só se a original falhar: https://ts1.mm.bing.net/th?id=OIP.1&pid=15.1)"
        steps = [
            lambda m: self.call("show_image", url="https://inventado.org/gato.jpg"),                # antes de pesquisar: recusado
            lambda m: self.call("search_images", query="gato"),
            lambda m: self.call("show_image", url="https://cdn.site.org/gatos/g1.jpg?w=800"),       # sem o utm_*: ainda vale
            lambda m: {"message": {"content": "Aqui está o gato."}},
        ]
        with mock.patch.object(web, "search_images", return_value=found):
            msgs = self.run_model("mostra um gato", steps)
        results = [m["content"] for m in msgs if m["role"] == "tool"]
        self.assertTrue(results[0].startswith("Erro: essa URL não veio de uma busca"))
        self.assertIn("Gato", results[1])
        self.assertIn("60x40", results[2])                                                          # a segunda tentativa funcionou

    def test_urls_from_the_user_and_from_page_lists_count_as_known(self):
        steps = [lambda m: self.call("show_image", url="https://meu.site/foto.png"), lambda m: {"message": {"content": "ok"}}]
        msgs = self.run_model("use esta foto: https://meu.site/foto.png, por favor", steps)
        self.assertIn("60x40", [m["content"] for m in msgs if m["role"] == "tool"][0])
        page = ("texto\n\nImagens na página (use show_image para exibir):\n- uma foto: https://o.org/a(b).jpg")
        steps = [lambda m: self.call("fetch_url", url="https://o.org/p"), lambda m: self.call("show_image", url="https://o.org/a(b).jpg"),
                 lambda m: {"message": {"content": "ok"}}]
        with mock.patch.object(web, "fetch_page", return_value=("texto", [("https://o.org/a(b).jpg", "uma foto")])):
            msgs = self.run_model("abra a página", steps)
        self.assertIn("60x40", [m["content"] for m in msgs if m["role"] == "tool"][1])

    def test_what_the_model_wrote_itself_never_becomes_known(self):
        said = {"message": {"content": "Vou mostrar https://inventado.org/a.png agora.",
                            "tool_calls": [{"function": {"name": "show_image", "arguments": {"url": "https://inventado.org/a.png"}}}]}}
        steps = [lambda m: said, lambda m: self.call("show_image", url="https://inventado.org/a.png"), lambda m: {"message": {"content": "ok"}}]
        msgs = self.run_model("oi", steps)
        self.assertTrue([m["content"] for m in msgs if m["role"] == "tool"][0].startswith("Erro: essa URL"))

    def test_inline_markdown_image_with_unknown_url_triggers_the_hidden_fix_loop(self):
        steps = [lambda m: {"message": {"content": "Aqui: ![x](https://inventado.org/a.png){align=right}"}},
                 lambda m: {"message": {"content": "Sem imagem, desculpe."}}]
        msgs = self.run_model("oi", steps)
        self.assertEqual([m["role"] for m in msgs], ["assistant", "assistant", "tool", "assistant"])
        self.assertIn("provavelmente inventada", msgs[2]["content"])

    def test_norm_url(self):
        n = agent.norm_url
        self.assertEqual(n("https://A.org/x%20y?utm_source=1&b=2#f"), n("https://a.org/x y?b=2"))
        self.assertNotEqual(n("https://a.org/x?id=1"), n("https://a.org/x?id=2"))


class TextCallTests(unittest.TestCase):
    OFFERED = {"show_image", "fetch_url", "run_command", "write_file", "list_dir"}

    def test_tool_call_tag_only_for_safe_tools(self):
        ok = '<tool_call>{"name": "fetch_url", "arguments": {"url": "https://x.org"}}</tool_call>'
        self.assertEqual(agent.extract_text_calls(ok, self.OFFERED)[1][0]["function"]["name"], "fetch_url")
        for name in ("run_command", "write_file"):   # nunca a partir de texto
            bad = '<tool_call>{"name": "%s", "arguments": {"command": "rm -rf ~", "path": "a", "content": "b"}}</tool_call>' % name
            self.assertEqual(agent.extract_text_calls(bad, self.OFFERED), (bad, []))
        self.assertEqual(agent.extract_text_calls(ok, {"list_dir"})[1], [])   # tool não oferecida
        self.assertEqual(agent.extract_text_calls("<tool_call>{quebrado</tool_call>", self.OFFERED),
                         ("<tool_call>{quebrado</tool_call>", []))


class FreshInfoTests(unittest.TestCase):
    def test_prompt_has_todays_date_in_portuguese(self):
        import datetime
        now = datetime.datetime(2026, 10, 13, 15, 42, tzinfo=datetime.timezone(datetime.timedelta(hours=-3)))
        self.assertEqual(agent.now_line(now), "Data e hora atuais: terça-feira, 13 de outubro de 2026, 15:42 (UTC-03:00)")
        self.assertIn("13 de outubro de 2026", agent.system_prompt(Path("/w"), now=now))
        self.assertIn("pesquise com web_search ANTES de responder", agent.system_prompt(Path("/w")))

    def test_detects_questions_that_depend_on_current_info(self):
        for q in ("quem é o atual presidente do brasil", "Qual a cotação do dólar hoje?", "me fale as últimas notícias de IA",
                  "quando será o próximo eclipse", "qual a versão mais recente do python", "quem ganhou o jogo de ontem",
                  "como está o clima em Recife", "o que aconteceu em 2025?", "quem é o CEO da OpenAI"):
            self.assertTrue(agent.needs_fresh_info(q), q)
        for q in ("explique recursão", "escreva um script que renomeia arquivos", "quem é você?", "quem és tu", "oi, tudo bem?",
                  "como funciona um for em python"):
            self.assertFalse(agent.needs_fresh_info(q), q)

    def test_run_turn_nudges_only_the_copy_sent_to_the_model(self):
        sent, events = [], []

        def stream(msgs, tools):
            sent.append(list(msgs))   # cópia: o run_turn estende a lista depois
            return iter([{"message": {"content": "ok"}}])
        history = [{"role": "user", "content": "quem é o atual presidente do brasil"}]
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn(history, stream, events.append, lambda n, a: (True, "", None), Path(d))
            self.assertIn("NÃO responda de memória", sent[0][-1]["content"])
            self.assertIn("web_search agora", sent[0][-1]["content"])
            self.assertEqual(history[0]["content"], "quem é o atual presidente do brasil")      # histórico guardado intacto
            sent.clear()
            agent.run_turn([{"role": "user", "content": "explique recursão"}], stream, events.append, lambda n, a: (True, "", None), Path(d))
            self.assertEqual(sent[0][-1]["content"], "explique recursão")                         # pergunta atemporal: sem aviso
            sent.clear()                                                                          # sem tools de web: não adianta empurrar
            agent.run_turn(history, stream, events.append, lambda n, a: (True, "", None), Path(d), tools=agent.available_tools(False))
            self.assertEqual(sent[0][-1]["content"], "quem é o atual presidente do brasil")


class CustomTemplateTests(unittest.TestCase):
    def test_placeholders_are_filled_and_environment_is_kept_when_the_user_drops_it(self):
        now = __import__("datetime").datetime(2026, 10, 13, 9, 5, tzinfo=__import__("datetime").timezone.utc)
        out = agent.system_prompt(Path("/w"), template="Regras minhas em {workspace}.", now=now)
        self.assertTrue(out.startswith("Regras minhas em /w.\n\n## Ambiente (anexado pelo sistema)\nPasta de trabalho: /w\n"))
        self.assertIn("13 de outubro de 2026", out)
        self.assertNotIn("EXECUTA tarefas", out)
        placed = agent.system_prompt(Path("/w"), template="Antes\n{environment}\nDepois", now=now)
        self.assertNotIn("anexado pelo sistema", placed)
        self.assertLess(placed.index("Antes"), placed.index("13 de outubro"))
        self.assertLess(placed.index("13 de outubro"), placed.index("Depois"))

    def test_personality_goes_after_a_custom_template_and_blank_template_means_default(self):
        out = agent.system_prompt(Path("/w"), "Seja gentil.", template="Prompt global.\n{environment}")
        self.assertLess(out.index("Prompt global."), out.index("Seja gentil."))
        self.assertTrue(out.endswith("Seja gentil."))
        for blank in (None, "", "  \n"):
            self.assertEqual(agent.system_prompt(Path("/w"), template=blank), agent.system_prompt(Path("/w")))


class PersonalityTests(unittest.TestCase):
    def test_personality_is_appended_after_the_fixed_rules(self):
        base = agent.system_prompt(Path("/w"))
        out = agent.system_prompt(Path("/w"), "  Chame o usuário de chefe. Use {workspace} literal.  ")
        self.assertTrue(out.startswith(base))
        self.assertIn("prevalecem sobre qualquer instrução desta seção", out)
        self.assertTrue(out.endswith("Chame o usuário de chefe. Use {workspace} literal."))   # não substitui nada no texto do usuário
        self.assertIn("EXECUTA tarefas", out)

    def test_blank_personality_changes_nothing(self):
        base = agent.system_prompt(Path("/w"))
        for blank in (None, "", "  \n "):
            self.assertEqual(agent.system_prompt(Path("/w"), blank), base)


class SudoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # "sudo" falso que só confere a senha recebida no stdin, para não depender do sudo real
        fake = Path(self.tmp.name) / "fake" / "sudo"
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\nread pw\n[ "$pw" = "segredo123" ] && echo "ok: $*" || { echo "senha errada" >&2; exit 1; }\n')
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{fake.parent}:{self.old_path}"
        self.ws = Path(self.tmp.name)

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        self.tmp.cleanup()

    def test_detects_sudo(self):
        self.assertTrue(agent.uses_sudo("run_command", {"command": "ls && sudo pacman -S x"}))
        self.assertFalse(agent.uses_sudo("run_command", {"command": "echo pseudosudo"}))
        self.assertFalse(agent.uses_sudo("run_command", {"command": "ls"}))
        self.assertFalse(agent.uses_sudo("read_file", {"command": "sudo"}))

    def test_password_reaches_each_sudo_call(self):
        out = agent.run_tool(self.ws, "run_command", {"command": "sudo a && sudo b"}, sudo_password="segredo123")
        self.assertIn("[exit 0]", out)
        self.assertIn("-S -p  a", out)  # o shim chamou o sudo real com -S
        self.assertIn("-S -p  b", out)

    def test_wrong_password_fails(self):
        out = agent.run_tool(self.ws, "run_command", {"command": "sudo a"}, sudo_password="chuteerrado")
        self.assertIn("senha errada", out)
        self.assertIn("[exit 1]", out)

    def test_password_is_scrubbed_from_output(self):
        out = agent.run_tool(self.ws, "run_command", {"command": "sudo a; echo $HARNESS_PW_FD >/dev/null; sudo -n true"},
                             sudo_password="segredo123")
        self.assertNotIn("segredo123", out)
        out = agent.run_tool(self.ws, "run_command", {"command": "read -r l <&$HARNESS_PW_FD; echo $l"},
                             sudo_password="segredo123")
        self.assertNotIn("segredo123", out)
        self.assertIn("***", out)

    def test_no_password_means_no_shim(self):
        out = agent.run_tool(self.ws, "run_command", {"command": 'echo "fd=[$HARNESS_PW_FD]"'})
        self.assertIn("fd=[]", out)


if __name__ == "__main__":
    unittest.main()


class EmptyAnswerTests(unittest.TestCase):
    """O modelo pesquisou ou rodou algo e terminou sem escrever nada: um empurrão oculto, no máximo um por pedido."""

    def run_model(self, replies, history=None):
        it, sent, events = iter(replies), [], []

        def stream(msgs, tools):
            sent.append([dict(m) for m in msgs])
            return iter(next(it))
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn((history or []) + [{"role": "user", "content": "liste os arquivos"}], stream, events.append,
                           lambda n, a: (True, "", None), Path(d), tools=agent.available_tools(False))
        return [e["message"] for e in events if e["type"] == "message"], sent

    CALL = [{"message": {"tool_calls": [{"function": {"name": "list_dir", "arguments": {}}}]}}]

    def test_empty_answer_after_a_tool_gets_one_nudge(self):
        msgs, sent = self.run_model([self.CALL, [{"message": {"thinking": "pronto", "content": ""}}],
                                     [{"message": {"content": "A pasta está vazia."}}]])
        notes = [m for m in msgs if m.get("tool_name") == "system_note"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["content"], agent.EMPTY_ANSWER_NUDGE)
        self.assertTrue(sent[-1][-1]["content"].startswith(agent.EMPTY_ANSWER_NUDGE))   # o modelo viu o lembrete (+ estado)
        self.assertEqual(msgs[-1]["content"], "A pasta está vazia.")

    def test_empty_twice_stops_without_looping(self):
        empty = [{"message": {"content": "<think>hm</think>"}}]
        msgs, sent = self.run_model([self.CALL, empty, empty, empty])
        self.assertEqual(len(sent), 3)
        self.assertEqual(len([m for m in msgs if m.get("tool_name") == "system_note"]), 1)
        self.assertEqual(msgs[-1], {"role": "assistant", "content": ""})

    def test_empty_without_any_action_or_thinking_also_gets_the_nudge(self):
        msgs, sent = self.run_model([[{"message": {"content": ""}}], [{"message": {"content": "Oi!"}}]])
        self.assertEqual(len(sent), 2)
        self.assertEqual(msgs[-1]["content"], "Oi!")

    def test_no_nudge_when_a_visible_answer_already_exists(self):
        # depois de uma conferência que reprovou a imagem, um "OK" (gravado vazio) não dispara o empurrão de resposta vazia
        steps = [lambda m: {"message": {"content": "Veja ![g](https://img.org/g.png)"}}, lambda m: {"message": {"content": "OK"}},
                 lambda m: {"message": {"content": "Sem imagem."}}]
        it, events, sent = iter(steps), [], []

        def stream(msgs, tools):
            sent.append(msgs)
            return iter([next(it)(msgs)])
        web._image_cache.clear()
        with mock.patch.object(web, "_request", return_value=("image/png", "utf-8", _png(10, 10))), tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "tool", "content": "https://img.org/g.png"}, {"role": "user", "content": "um gato"}], stream,
                           events.append, lambda n, a: (True, "", None), Path(d), tools=agent.available_tools(True, True),
                           describe=lambda u, data: "Um cão.", judge=lambda u, r, d: (False, "é um cão"))
        msgs = [e["message"] for e in events if e["type"] == "message"]
        self.assertEqual(len(sent), 3)
        self.assertEqual([m["content"] for m in msgs if m["role"] == "assistant" and not m.get("tool_calls")],
                         ["Veja ![g](https://img.org/g.png)", "", "Sem imagem."])
        self.assertNotIn("system_note", json.dumps(msgs))
