"""Modo Tor: túnel SOCKS5 sem DNS local, isolamento de circuito, falha fechada, checagem de rede interna sem DNS,
torsocks, cabeçalhos genéricos e a API de configuração. Usa um SOCKS5 falso local (não há Tor de verdade aqui)."""
import contextlib
import http.client
import json
import os
import socket
import ssl
import stat
import struct
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import agent
import settings
import web

try:
    from e2e.fixture import FakeOllama, FakeSocks, HarnessServer, closed_port          # unittest discover -s tests
except ImportError:
    from tests.e2e.fixture import FakeOllama, FakeSocks, HarnessServer, closed_port    # python3 -m unittest tests.test_tor

import server

FIREFOX_UA = "Mozilla/5.0 (Windows NT 10.0; rv:128.0) Gecko/20100101 Firefox/128.0"
ALLOWED_HEADERS = {"host", "user-agent", "accept", "accept-encoding", "connection", "content-type", "content-length"}


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 8


class Site(BaseHTTPRequestHandler):
    """O 'site' que o SOCKS falso alcança, qualquer que seja o host pedido. Guarda os cabeçalhos de cada pedido."""
    seen = []

    def _reply(self, status, body=b"", ctype="text/html; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Site.seen.append((self.command, self.path, list(self.headers.items())))
        if self.path.startswith("/pagina"):
            self._reply(200, b"<html><body><p>Conteudo secreto da pagina</p><img src='/foto.png' width=200 height=200></body></html>")
        elif self.path.endswith(".png"):
            self._reply(200, _png(40, 30), "image/png")
        elif self.path.startswith("/search?"):
            self._reply(200, json.dumps({"results": [{"title": "Achado", "url": "https://r.exemplo.com/", "content": "trecho"}]}).encode(),
                        "application/json")
        elif self.path == "/redir":
            self._reply(302, headers=[("Location", "http://outro.exemplo.com/pagina")])
        elif self.path == "/redir-privado":
            self._reply(302, headers=[("Location", "http://192.168.0.1/admin")])
        elif self.path == "/redir-onion":
            self._reply(302, headers=[("Location", "http://abcdef.onion/")])
        else:
            self._reply(404)

    def log_message(self, *a):
        pass


class NoDNS:
    """Falha (e anota) se alguém resolver localmente um nome que não seja o do próprio SOCKS."""

    def __init__(self):
        self.calls = []
        self._real = socket.getaddrinfo
        self._real_ghbn = socket.gethostbyname

    def _guard(self, host):
        if host not in ("127.0.0.1", "localhost", "::1"):
            self.calls.append(host)
            raise AssertionError(f"DNS local para {host}")

    def getaddrinfo(self, host, *a, **k):
        self._guard(host)
        return self._real(host, *a, **k)

    def gethostbyname(self, host):
        self._guard(host)
        return self._real_ghbn(host)

    @contextlib.contextmanager
    def active(self):
        with mock.patch.object(socket, "getaddrinfo", self.getaddrinfo), \
             mock.patch.object(socket, "gethostbyname", self.gethostbyname):
            yield self


class Connections:
    """Anota todo socket.create_connection (para provar que não houve conexão direta)."""

    def __init__(self):
        self.addrs = []
        self._real = socket.create_connection

    def __call__(self, address, *a, **k):
        self.addrs.append(address)
        return self._real(address, *a, **k)


class TorTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.site.daemon_threads = True
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        cls.site.server_close()

    def setUp(self):
        Site.seen.clear()
        web._image_cache.clear()
        self.socks = FakeSocks(target=self.site.server_address).start()
        self.addCleanup(self.socks.stop)
        self.tor(self.socks.addr)
        self.nodns = NoDNS()
        ctx = self.nodns.active()
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def tor(self, addr, on=True):
        for name, fn in (("tor_enabled", lambda: on), ("tor_socks", lambda: addr)):
            p = mock.patch.object(web, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def assertNoDNS(self):
        self.assertEqual(self.nodns.calls, [])


class TunnelTests(TorTestCase):
    def test_fetch_page_goes_through_socks_with_the_domain_name_and_no_local_dns(self):
        text, images = web.fetch_page("http://exemplo.com/pagina")
        self.assertIn("Conteudo secreto", text)
        self.assertEqual(images, [("http://exemplo.com/foto.png", "")])
        self.assertNoDNS()
        [entry] = self.socks.log
        self.assertEqual(entry["methods"], [2])                    # só usuário/senha (isolamento de circuito)
        self.assertEqual((entry["atyp"], entry["host"], entry["port"]), (3, "exemplo.com", 80))
        self.assertTrue(entry["user"] and entry["password"])
        self.assertNotIn("exemplo", entry["user"] + entry["password"])

    def test_search_and_fetch_image_work_through_the_tunnel(self):
        with mock.patch.object(web, "SEARXNG_URL", "http://busca.exemplo.com"):
            out = web.search("algo bem pessoal")
        self.assertIn("Achado", out)
        img = web.fetch_image("http://imagens.exemplo.com/a.png")
        self.assertEqual((img.width, img.height), (40, 30))
        self.assertEqual([e["host"] for e in self.socks.log], ["busca.exemplo.com", "imagens.exemplo.com"])
        self.assertNoDNS()

    def test_https_sends_the_domain_to_socks_and_verifies_the_certificate_name(self):
        real = web._tls_context()
        self.assertEqual((real.verify_mode, real.check_hostname), (ssl.CERT_REQUIRED, True))
        hostnames = []

        class FakeContext:
            def wrap_socket(self, sock, server_hostname=None):
                hostnames.append(server_hostname)
                raise ssl.SSLError("certificado simulado")

        with mock.patch.object(web, "_tls_context", FakeContext), mock.patch.object(web, "SEARXNG_URL", ""):
            with self.assertRaises(web.WebError):
                web.search("consulta")
        self.assertEqual(hostnames, ["html.duckduckgo.com"])
        self.assertEqual((self.socks.log[0]["atyp"], self.socks.log[0]["host"], self.socks.log[0]["port"]), (3, "html.duckduckgo.com", 443))
        self.assertNoDNS()

    def test_redirects_stay_in_the_tunnel_and_are_checked(self):
        text, _ = web.fetch_page("http://exemplo.com/redir")
        self.assertIn("Conteudo secreto", text)
        self.assertEqual([e["host"] for e in self.socks.log], ["exemplo.com", "outro.exemplo.com"])
        for path in ("/redir-privado", "/redir-onion"):
            self.socks.log.clear()
            with self.assertRaises(web.WebError):
                web.fetch_page("http://exemplo.com" + path)
            self.assertEqual(len(self.socks.log), 1, path)         # o destino interno nem chegou a ser pedido
        self.assertNoDNS()

    def test_generic_headers_only(self):
        self.assertFalse(hasattr(web, "WIKI_UA"))
        self.assertEqual(web.UA, FIREFOX_UA)
        source = Path(web.__file__).read_text()
        for leak in ("github", "neverevis", "harness-agent"):
            self.assertNotIn(leak, source)
        with mock.patch.object(web, "SEARXNG_URL", "http://busca.exemplo.com"):
            web.search("x")
        web.fetch_page("http://exemplo.com/pagina")
        web.fetch_image("http://upload.wikimedia.org/a.png")             # a Wikimedia também recebe o UA genérico
        self.assertEqual(len(Site.seen), 3)
        for _, path, headers in Site.seen:
            names = {k.lower() for k, _ in headers}
            self.assertLessEqual(names, ALLOWED_HEADERS, path)
            self.assertEqual(dict((k.lower(), v) for k, v in headers)["user-agent"], FIREFOX_UA)
            for _, v in headers:
                self.assertNotIn("harness", v.lower())
                self.assertNotIn("github", v.lower())
                self.assertNotIn("python", v.lower())

    def test_direct_mode_also_sends_the_generic_headers(self):
        seen = []

        class Opener:
            def open(self, req, timeout=None):
                seen.append(dict(req.header_items()))
                raise OSError("sem rede")

        with mock.patch.object(web, "tor_enabled", lambda: False), mock.patch.object(web, "check_url", lambda u: None), \
             mock.patch.object(web, "_opener", Opener()):
            for fn in (lambda: web.fetch_page("https://commons.wikimedia.org/x"), lambda: web.fetch_image("https://upload.wikimedia.org/a.png")):
                with self.assertRaises(web.WebError):
                    fn()
        self.assertEqual([h["User-agent"] for h in seen], [FIREFOX_UA, FIREFOX_UA])
        self.assertTrue(all(set(h) <= {"User-agent", "Accept"} for h in seen))
        self.assertEqual(web._opener.addheaders, [])           # nada de "Python-urllib"


class IsolationTests(TorTestCase):
    def test_credentials_follow_the_isolation_key(self):
        a, b = web.socks_credentials("sessao:a"), web.socks_credentials("sessao:b")
        self.assertNotEqual(a, b)
        self.assertEqual(a, web.socks_credentials("sessao:a"))
        self.assertEqual(web.socks_credentials(), web.socks_credentials(web.isolation_key()))
        self.assertTrue(web.isolation_key().startswith("processo:"))
        for key in ("sessao:a", "sessao:b", "sessao:a"):
            with web.isolation(key):
                self.assertEqual(web.isolation_key(), key)
                web.fetch_page("http://exemplo.com/pagina")
        web.fetch_page("http://exemplo.com/pagina")                  # fora: a chave do processo
        users = [e["user"] for e in self.socks.log]
        self.assertEqual(users[0], users[2])
        self.assertNotEqual(users[0], users[1])
        self.assertNotIn(users[3], users[:3])
        self.assertEqual(users[0], a[0])

    def test_broken_images_executor_threads_keep_the_session_key(self):
        md = "![a](http://exemplo.com/1.png) ![b](http://outro.exemplo.com/2.png) ![c](http://mais.exemplo.com/3.png)"
        with web.isolation("sessao:x"):
            self.assertEqual(agent.broken_images(md), [])
        self.assertEqual(len(self.socks.log), 3)
        self.assertEqual({e["user"] for e in self.socks.log}, {web.socks_credentials("sessao:x")[0]})
        self.assertNoDNS()


class FailClosedTests(TorTestCase):
    def assertFailsClosed(self, addr):
        self.tor(addr)
        conns = Connections()
        calls = [lambda: web.fetch_page("https://exemplo.com/"),
                 lambda: web.search("consulta"),
                 lambda: web.fetch_image("https://exemplo.com/a.png"),
                 lambda: web.search_images("gatos")]
        with mock.patch.object(socket, "create_connection", conns), mock.patch.object(web, "SEARXNG_URL", ""):
            for call in calls:
                with self.assertRaises(web.WebError) as cm:
                    call()
                self.assertIn(f"O Tor não está acessível em {addr}: nada foi buscado", str(cm.exception))
            with mock.patch.object(web, "SEARXNG_URL", "https://busca.exemplo.com"):
                with self.assertRaises(web.WebError):
                    web.search("consulta")
        host, port = web.parse_socks(addr)
        self.assertTrue(conns.addrs)
        self.assertEqual(set(conns.addrs), {(host, port)})         # só o SOCKS: nenhuma conexão direta de reserva
        self.assertNoDNS()
        self.assertEqual(Site.seen, [])

    def test_closed_socks_port(self):
        self.assertFailsClosed(f"127.0.0.1:{closed_port()}")

    def test_failed_handshake(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        self.addCleanup(srv.close)

        def refuse():                    # responde "nenhum método aceito"
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                with c:
                    try:
                        c.recv(16)
                        c.sendall(b"\x05\xff")
                    except OSError:
                        pass

        threading.Thread(target=refuse, daemon=True).start()
        self.assertFailsClosed(f"127.0.0.1:{srv.getsockname()[1]}")

    def test_socks_errors_are_explained(self):
        for code, text in ((4, "host inacessível"), (5, "conexão recusada pela saída do Tor"), (6, "tempo esgotado")):
            self.socks.reply = code
            with self.assertRaises(web.WebError) as cm:
                web.fetch_page("http://exemplo.com/pagina")
            self.assertIn("o Tor não conseguiu acessar exemplo.com", str(cm.exception))
            self.assertIn(text, str(cm.exception))

    def test_tor_check_always_goes_through_tor(self):
        self.tor(f"127.0.0.1:{closed_port()}", on=False)             # modo desligado: a verificação ainda é pelo Tor
        conns = Connections()
        with mock.patch.object(socket, "create_connection", conns):
            out = web.tor_check()
        self.assertEqual((out["ok"], out["is_tor"]), (False, False))
        self.assertIn("O Tor não está acessível", out["error"])
        self.assertEqual(len(conns.addrs), 1)
        self.assertNoDNS()
        with mock.patch.object(web, "_request", return_value=("application/json", "utf-8", b'{"IsTor":true,"IP":"1.2.3.4"}')) as req:
            self.assertEqual(web.tor_check(), {"ok": True, "is_tor": True, "ip": "1.2.3.4"})
        self.assertEqual(req.call_args.kwargs.get("force_tor"), True)
        self.assertEqual(req.call_args.args[0], web.TOR_CHECK_URL)

    def test_tor_reachable_is_a_local_tcp_test(self):
        self.assertTrue(web.tor_reachable())
        self.tor(f"127.0.0.1:{closed_port()}")
        self.assertFalse(web.tor_reachable())
        self.tor("lixo")
        self.assertFalse(web.tor_reachable())

    def test_local_searxng_is_refused_with_tor(self):
        with mock.patch.object(web, "SEARXNG_URL", "http://localhost:8888"):
            with self.assertRaises(web.WebError) as cm:
                web.search("x")
        self.assertIn("SEARXNG_URL", str(cm.exception))
        self.assertEqual(self.socks.log, [])


class CheckUrlTorTests(TorTestCase):
    def test_internal_names_and_addresses_are_refused_without_dns(self):
        blocked = ["http://127.0.0.1/", "http://10.0.0.1/", "http://192.168.1.1/", "http://172.16.0.1/", "http://169.254.169.254/",
                   "http://100.64.0.1/", "http://0.0.0.0/", "http://[::1]/", "http://[fe80::1]/", "http://[fd00::1]/",
                   "http://[::ffff:127.0.0.1]/", "http://[::ffff:192.168.0.1]/", "http://localhost/", "http://LOCALHOST./",
                   "http://app.localhost/", "http://impressora.local/", "http://db.internal/", "http://roteador.lan/",
                   "http://nas.home.arpa/", "http://intranet/", "http://2130706433/", "http://0x7f.0.0.1/", "http://127.1/",
                   "ftp://exemplo.com/", "file:///etc/passwd", "javascript:alert(1)", "http:///x",
                   "http://" + "a" * 64 + ".com/", "http://" + "abc." * 70 + "com/"]
        for url in blocked:
            with self.assertRaises(web.WebError, msg=url):
                web.check_url(url)
        with self.assertRaises(web.WebError) as cm:
            web.check_url("http://duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion/")
        self.assertIn(".onion não são acessados", str(cm.exception))
        for url in ("https://exemplo.com/a?b=1", "http://8.8.8.8/", "https://[2606:4700::1111]/", "https://sub.dominio.com.br:8443/"):
            web.check_url(url)
        self.assertNoDNS()

    def test_direct_mode_still_resolves(self):
        with mock.patch.object(web, "tor_enabled", lambda: False):
            with self.assertRaises(AssertionError):                  # o guarda de DNS acusa: no modo direto há DNS
                web.check_url("http://exemplo.com/")


class TorsocksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        p = mock.patch.object(agent, "torsocks_proxy", lambda: "127.0.0.1:9050")
        p.start()
        self.addCleanup(p.stop)

    def test_missing_torsocks_fails_closed(self):
        with mock.patch.object(agent.shutil, "which", lambda name: None):
            out = agent.run_tool(self.ws, "run_command", {"command": "touch rodou"})
        self.assertEqual(out, agent.TORSOCKS_MISSING)
        self.assertIn("Instale o torsocks ou desligue 'comandos via Tor'", out)
        self.assertFalse((self.ws / "rodou").exists())

    def test_command_runs_under_torsocks_with_the_session_credentials_and_sudo_shim(self):
        bindir = self.ws / "bin"
        bindir.mkdir()
        fake = bindir / "torsocks"
        fake.write_text('#!/bin/sh\necho "torsocks $TORSOCKS_TOR_ADDRESS:$TORSOCKS_TOR_PORT $TORSOCKS_USERNAME"\nexec "$@"\n')
        sudo = bindir / "sudo"
        sudo.write_text('#!/bin/sh\nread pw\n[ "$pw" = "segredo123" ] && echo "sudo ok: $*" || exit 1\n')
        for f in (fake, sudo):
            f.chmod(f.stat().st_mode | stat.S_IXUSR)
        with mock.patch.dict(os.environ, {"PATH": f"{bindir}:{os.environ['PATH']}"}), web.isolation("sessao:t"):
            out = agent.run_tool(self.ws, "run_command", {"command": "echo 'aspas \"e\" $HOME' | tr a A"})
            self.assertIn(f"torsocks 127.0.0.1:9050 {web.socks_credentials('sessao:t')[0]}", out)
            self.assertIn("AspAs", out)
            out = agent.run_tool(self.ws, "run_command", {"command": "sudo pacman -S x"}, sudo_password="segredo123")
        self.assertIn("[exit 0]", out)
        self.assertIn("sudo ok: -S -p  pacman -S x", out)
        self.assertNotIn("segredo123", out)


class SettingsTests(unittest.TestCase):
    def test_defaults_validation_and_atomic_file(self):
        IG = {k: d for k, (d, _) in settings.IMAGEGEN.items()}         # E12: padrões da geração de imagens
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            self.assertEqual(settings.Settings(path).get(), {"tor": True, "tor_commands": False, "safe_search": True, "web": True, "prospect": False, "sampling": {}, "imagegen": IG})
            s = settings.Settings(path, default_tor=False)              # TOR=0
            self.assertEqual(s.get(), {"tor": False, "tor_commands": False, "safe_search": True, "web": True, "prospect": False, "sampling": {}, "imagegen": IG})
            for bad in ({"tor": "sim"}, {"tor": 1}, {"tor_commands": None}, {"outra": True}, [], "x"):
                with self.assertRaises(settings.SettingsError, msg=repr(bad)):
                    s.update(bad)
            self.assertFalse(path.exists())
            self.assertEqual(s.update({"tor": True}), {"tor": True, "tor_commands": False, "safe_search": True, "web": True, "prospect": False, "sampling": {}, "imagegen": IG})
            self.assertTrue(s.tor)
            self.assertEqual(json.loads(path.read_text()), {"tor": True, "tor_commands": False, "safe_search": True, "web": True, "prospect": False, "sampling": {}, "imagegen": IG})
            self.assertEqual([f.name for f in Path(d).iterdir()], ["settings.json"])
            path.write_text('{"tor": "x", "tor_commands": true}')       # editado à mão: o inválido vale o padrão
            self.assertEqual(s.get(), {"tor": False, "tor_commands": True, "safe_search": True, "web": True, "prospect": False, "sampling": {}, "imagegen": IG})
            path.write_text("lixo")
            self.assertEqual(s.get(), {"tor": False, "tor_commands": False, "safe_search": True, "web": True, "prospect": False, "sampling": {}, "imagegen": IG})


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


class TorApiTests(unittest.TestCase):
    """API via HTTP real (Ollama falso + server.Handler), com o SOCKS falso no lugar do Tor."""

    @classmethod
    def setUpClass(cls):
        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.site.daemon_threads = True
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.site.shutdown()
        cls.site.server_close()

    def setUp(self):
        Site.seen.clear()
        web._image_cache.clear()
        self.ollama = FakeOllama(lambda body: tool_call("fetch_url", url="http://exemplo.com/pagina")
                                 if body["messages"][-1]["role"] == "user" else "Pronto").start()
        self.addCleanup(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url).start()
        self.addCleanup(self.srv.stop)
        server.WEB = True                                   # o HarnessServer restaura no stop
        self.port = int(self.srv.url.rsplit(":", 1)[1])

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        c.putrequest(method, path, skip_host=True)
        for k, v in h.items():
            c.putheader(k, v)
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            c.putheader("Content-Length", str(len(data)))
        c.endheaders(data)
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def get_settings(self):
        status, body = self.req("GET", "/api/settings")
        self.assertEqual(status, 200)
        return json.loads(body)

    def test_settings_api(self):
        first = self.get_settings()
        self.assertEqual((first["tor"], first["tor_commands"], first["tor_reachable"]), (False, False, False))
        self.assertTrue(first["socks"].startswith("127.0.0.1:"))
        status, body = self.req("PUT", "/api/settings", {"tor": True, "tor_commands": True})
        self.assertEqual((status, json.loads(body)["tor"], json.loads(body)["tor_commands"]), (200, True, True))
        self.assertTrue(server.SETTINGS.tor)
        self.assertEqual(json.loads((Path(self.srv.tmp.name) / "settings.json").read_text())["tor"], True)
        for bad in ({"tor": "sim"}, {"tor": None}, {"proxy": "x"}, [True], "tor"):
            self.assertEqual(self.req("PUT", "/api/settings", bad)[0], 400, repr(bad))
        self.assertEqual(self.req("PUT", "/api/settings", {"tor": False}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.req("GET", "/api/settings", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.req("GET", "/api/tor/check", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertTrue(self.get_settings()["tor"])                   # nada mudou com os pedidos recusados
        socks = FakeSocks(target=self.site.server_address).start()
        self.addCleanup(socks.stop)
        server.SETTINGS.socks = socks.addr
        self.assertTrue(self.get_settings()["tor_reachable"])
        self.assertIn(server.SETTINGS.path, agent.protected_paths())   # o modelo não desliga o Tor pelas tools de arquivo
        self.assertEqual(agent.torsocks_proxy(), socks.addr)
        self.req("PUT", "/api/settings", {"tor": False})
        self.assertIsNone(agent.torsocks_proxy())                       # torsocks só com o Tor ligado

    def test_tor_check_endpoint_fails_closed(self):
        self.req("PUT", "/api/settings", {"tor": True})
        status, body = self.req("GET", "/api/tor/check")
        out = json.loads(body)
        self.assertEqual((status, out["ok"], out["is_tor"]), (200, False, False))
        self.assertIn("O Tor não está acessível", out["error"])

    def test_image_proxy_fails_closed_and_uses_its_own_circuit(self):
        self.req("PUT", "/api/settings", {"tor": True})
        nodns, conns = NoDNS(), Connections()
        with nodns.active(), mock.patch.object(socket, "create_connection", conns):
            status, body = self.req("GET", "/api/image?u=http%3A%2F%2Fexemplo.com%2Fa.png")
        self.assertEqual(status, 502)
        self.assertIn("O Tor não está acessível em", body.decode())
        self.assertEqual({a for a in conns.addrs if a != ("127.0.0.1", self.port)}, {web.parse_socks(server.SETTINGS.socks)})
        self.assertEqual((nodns.calls, Site.seen), ([], []))
        socks = FakeSocks(target=self.site.server_address).start()
        self.addCleanup(socks.stop)
        server.SETTINGS.socks = socks.addr
        status, body = self.req("GET", "/api/image?u=http%3A%2F%2Fexemplo.com%2Fa.png")
        self.assertEqual((status, body[:4]), (200, b"\x89PNG"))
        self.assertEqual([e["user"] for e in socks.log], [web.socks_credentials("imagens")[0]])
        self.req("PUT", "/api/settings", {"tor": False})
        self.assertEqual(self.req("GET", "/api/image?u=http%3A%2F%2F127.0.0.1%2Fa.png")[0], 502)   # modo direto: trava mantida

    def test_each_session_gets_its_own_circuit(self):
        socks = FakeSocks(target=self.site.server_address).start()
        self.addCleanup(socks.stop)
        server.SETTINGS.socks = socks.addr
        self.req("PUT", "/api/settings", {"tor": True})
        ids = [json.loads(self.req("POST", "/api/sessions", {"title": t})[1])["id"] for t in ("A", "B")]
        for sid in (ids[0], ids[1], ids[0]):
            status, body = self.req("POST", f"/api/sessions/{sid}/chat", {"message": "leia a página"})
            self.assertEqual(status, 200)
            self.assertIn("Conteudo secreto", body.decode())
        self.req("POST", "/api/chat", {"messages": [{"role": "user", "content": "leia"}]})
        users = [e["user"] for e in socks.log]
        self.assertEqual(users, [web.socks_credentials(f"sessao:{ids[0]}")[0], web.socks_credentials(f"sessao:{ids[1]}")[0],
                                 web.socks_credentials(f"sessao:{ids[0]}")[0], web.socks_credentials("chat-sem-estado")[0]])
        self.assertEqual(len(set(users)), 3)
        self.assertEqual({e["host"] for e in socks.log}, {"exemplo.com"})


if __name__ == "__main__":
    unittest.main()
