"""E6: amostragem configurável, filtro de eco, regra de fechamento, remoção do revisor e vigia de desconexão."""
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent
import context
import server
import settings
try:
    from e2e.fixture import E2ETestCase, FakeOllama, HarnessServer, requires_playwright     # unittest discover -s tests
except ImportError:
    from tests.e2e.fixture import E2ETestCase, FakeOllama, HarnessServer, requires_playwright


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


class SamplingSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.json"
        self.s = settings.Settings(self.path, default_tor=False)

    def test_default_is_empty_and_valid_values_are_kept(self):
        self.assertEqual(self.s.sampling, {})
        full = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0, "presence_penalty": 1.5,
                "repeat_penalty": 1.1, "repeat_last_n": -1}
        self.assertEqual(self.s.update({"sampling": full})["sampling"], full)
        self.assertEqual(self.s.sampling, full)
        self.assertEqual(json.loads(self.path.read_text())["sampling"], full)
        for edge in ({"temperature": 0}, {"temperature": 2}, {"top_k": 1}, {"top_k": 200}, {"repeat_penalty": 0.5},
                     {"repeat_last_n": 8192}, {"min_p": 1}, {"top_p": 1.0}):
            self.assertEqual(self.s.update({"sampling": edge})["sampling"], edge)

    def test_put_replaces_the_whole_object_and_null_means_not_sent(self):
        self.s.update({"sampling": {"temperature": 0.7, "top_k": 20}})
        self.assertEqual(self.s.update({"sampling": {"top_p": 0.8}})["sampling"], {"top_p": 0.8})       # substitui
        self.assertEqual(self.s.update({"sampling": {"top_p": None, "temperature": 0.5}})["sampling"], {"temperature": 0.5})
        self.assertEqual(self.s.update({"sampling": {}})["sampling"], {})
        self.s.update({"sampling": {"top_k": 5}})
        self.assertEqual(self.s.update({"tor": True})["sampling"], {"top_k": 5})                        # outro campo: mantém

    def test_invalid_values_are_refused_in_portuguese_and_change_nothing(self):
        self.s.update({"sampling": {"temperature": 0.6}})
        bad = [{"temperature": 2.1}, {"temperature": -0.1}, {"temperature": "0.5"}, {"temperature": True},
               {"temperature": float("nan")}, {"temperature": float("inf")}, {"top_p": 1.5}, {"top_k": 0}, {"top_k": 201},
               {"top_k": 20.0}, {"top_k": 2.5}, {"min_p": -1}, {"presence_penalty": 3}, {"repeat_penalty": 0.4},
               {"repeat_last_n": -2}, {"repeat_last_n": 9000}, {"repeat_last_n": 64.0}, {"seed": 1}, {"num_ctx": 4096},
               [], "x", None, 1]
        for value in bad:
            with self.assertRaises(settings.SettingsError, msg=repr(value)) as cm:
                self.s.update({"sampling": value})
            self.assertRegex(str(cm.exception), r"precisa|desconhecida", repr(value))
        self.assertEqual(self.s.sampling, {"temperature": 0.6})

    def test_hand_edited_file_drops_only_invalid_keys(self):
        self.path.write_text(json.dumps({"tor": True, "sampling": {"temperature": 9, "top_k": 20, "outra": 1, "top_p": "x"}}))
        self.assertEqual(self.s.sampling, {"top_k": 20})
        self.path.write_text(json.dumps({"sampling": "lixo"}))
        self.assertEqual(self.s.sampling, {})


class EchoFilterTests(unittest.TestCase):
    def test_each_mark_is_removed(self):
        marks = [
            "[Ações executadas nesta resposta: run_command ls ✓ · write_file a.txt ✗ (exit 1: erro)]",
            agent.CURRENT_MARK.strip(),
            "### Pedido atual do usuário",
            "[Resultado da ferramenta run_command que VOCÊ (o assistente) executou: g++ a.cpp -o a]",
            "[Resultado da ferramenta list_dir que VOCÊ (o assistente) executou]",
            agent.fresh_hint().strip(),
            agent.GIVE_BACK_NUDGE,
        ]
        for mark in marks:
            text = f"Pronto, o arquivo foi criado.\n\n{mark}\n\nRode com `./a`."
            self.assertEqual(context.strip_echo(text), "Pronto, o arquivo foi criado.\n\nRode com `./a`.", mark)
            self.assertEqual(context.strip_echo(mark + "\nResposta."), "Resposta.", mark)

    def test_state_block_header_and_its_lines_are_removed(self):
        msgs = [{"role": "user", "content": "compile"},
                {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "run_command", "arguments": {"command": "make"}}}]},
                {"role": "tool", "tool_name": "run_command", "content": "[exit 2]\nerro: falta main"},
                {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "run_command", "arguments": {"command": "make"}}}]},
                {"role": "tool", "tool_name": "run_command", "content": "[exit 2]\nerro: falta main"}]
        block = context.state_block(msgs, "compile").strip()
        self.assertIn("## Estado do pedido atual (gerado pelo sistema)", block)
        self.assertEqual(context.strip_echo(block + "\n\nCorrigi o Makefile."), "Corrigi o Makefile.")
        self.assertEqual(context.strip_echo("Antes.\n## Estado do pedido atual (gerado pelo sistema)\nDepois."), "Antes.\nDepois.")

    def test_marks_inside_fenced_code_are_kept(self):
        text = ("Exemplo do log:\n\n```text\n[Ações executadas nesta resposta: x ✓]\nLembrete do sistema: y\n"
                "## Estado do pedido atual (gerado pelo sistema)\n1. a → ok\n```\n\nFim.")
        self.assertEqual(context.strip_echo(text), text)
        unclosed = "Veja:\n```\n[Nota do sistema: z]\n"
        self.assertEqual(context.strip_echo(unclosed), unclosed)
        mixed = "[Ações executadas nesta resposta: a ✓]\n```\n[Ações executadas nesta resposta: b ✓]\n```"
        self.assertEqual(context.strip_echo(mixed), "```\n[Ações executadas nesta resposta: b ✓]\n```")

    def test_normal_text_is_untouched(self):
        for text in ("", "Oi!", "Linha 1\n\n\n\nLinha 2  \n", "O pedido atual do usuário era outro.",
                     "Veja [Ações](https://x.com) e o `[Nota do sistema: x]` inline.", "  - item\n  - [ ] tarefa\n",
                     "# Título\n\n## Estado do projeto\n1. a → ok"):
            self.assertEqual(context.strip_echo(text), text)

    def test_blank_lines_left_behind_are_collapsed(self):
        text = "A\n\n\n[Ações executadas nesta resposta: a ✓]\n\n\n\nB\n\nLembrete do sistema: x\n"
        self.assertEqual(context.strip_echo(text), "A\n\nB")

    def test_applied_to_what_run_turn_emits_and_records(self):
        echo = "[Ações executadas nesta resposta: write_file a.txt ✓]"
        replies = iter([
            [{"message": {"content": f"Vou criar.\n{echo}", "tool_calls": [{"function": {"name": "write_file",
                                                                                          "arguments": {"path": "a.txt", "content": "x"}}}]}}],
            [{"message": {"content": f"Criei o arquivo.\n\n{echo}\n\n### Pedido atual do usuário (responda a ESTE)"}}],
        ])
        events = []
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": "crie a.txt"}], lambda m, t: next(replies), events.append,
                           lambda n, a: (True, "", None), Path(d), tools=agent.available_tools(False))
        messages = [e["message"] for e in events if e["type"] == "message" and e["message"]["role"] == "assistant"]
        self.assertEqual([m["content"] for m in messages], ["Vou criar.", "Criei o arquivo."])
        self.assertIn("tool_calls", messages[0])


class PromptTests(unittest.TestCase):
    def test_new_closing_rule(self):
        self.assertIn("Em conversa simples, responda direto, sem resumo nem frase de encerramento padrão.", agent.DEFAULT_SYSTEM_PROMPT)
        self.assertIn("Não repita frases de respostas anteriores.", agent.DEFAULT_SYSTEM_PROMPT)
        self.assertNotIn("Ao terminar, responda em poucas linhas o que foi feito e como usar.", agent.DEFAULT_SYSTEM_PROMPT)


class ApiBase(unittest.TestCase):
    def start(self, script, **kw):
        self.ollama = FakeOllama(script).start()
        self.addCleanup(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url, **kw).start()
        self.addCleanup(self.srv.stop)
        self.port = int(self.srv.url.rsplit(":", 1)[1])

    def conn(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", **(headers or {})}
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        return c, c.getresponse()

    def req(self, method, path, body=None, headers=None):
        c, r = self.conn(method, path, body, headers)
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def chat(self, sid, message, **extra):
        status, raw = self.req("POST", f"/api/sessions/{sid}/chat", {"message": message, **extra})
        if status != 200:
            return status, raw
        return status, [json.loads(x[5:]) for x in raw.decode().split("\n\n") if x.startswith("data:")]

    def history_file(self, sid):
        return json.loads((self.srv.sessions_dir / sid / "history.json").read_text())


class SamplingApiTests(ApiBase):
    def test_get_put_presets_and_validation(self):
        self.start([])
        status, body = self.req("GET", "/api/settings")
        self.assertEqual((status, body["sampling"]), (200, {}))
        self.assertEqual(body["sampling_presets"], {
            "think": {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0},
            "no_think": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0}})
        status, body = self.req("PUT", "/api/settings", {"sampling": {"temperature": 0.7, "top_k": 20, "min_p": None}})
        self.assertEqual((status, body["sampling"]), (200, {"temperature": 0.7, "top_k": 20}))
        self.assertIn("sampling_presets", body)
        self.assertEqual(json.loads((Path(self.srv.tmp.name) / "settings.json").read_text())["sampling"], {"temperature": 0.7, "top_k": 20})
        for bad, word in (({"temperature": 5}, "entre"), ({"top_k": "20"}, "inteiro"), ({"mirostat": 1}, "desconhecida"),
                          ([1], "objeto")):
            status, body = self.req("PUT", "/api/settings", {"sampling": bad})
            self.assertEqual(status, 400, repr(bad))
            self.assertIn(word, body["error"])
        self.assertEqual(self.req("PUT", "/api/settings", {"sampling": {}}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.req("GET", "/api/settings")[1]["sampling"], {"temperature": 0.7, "top_k": 20})

    def test_chat_sends_exactly_the_configured_options_and_the_validator_does_not(self):
        def script(body):
            last = body["messages"][-1]
            if last["role"] == "tool" or "conversa" in last["content"]:
                return "pronto"
            return [tool_call("run_command", command="echo oi")]
        self.start(script)
        self.ollama.structured_reply = {"safe": True, "reason": "só um echo"}
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        self.assertEqual(self.chat(sid, "só uma conversa")[0], 200)
        self.assertEqual([r["options"] for r in self.ollama.requests], [{"num_ctx": server.NUM_CTX}])   # vazio: só num_ctx
        sampling = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0, "presence_penalty": 0.5,
                    "repeat_penalty": 1.05, "repeat_last_n": 128}
        self.assertEqual(self.req("PUT", "/api/settings", {"sampling": sampling})[0], 200)
        self.ollama.requests.clear()
        status, events = self.chat(sid, "rode um echo", bypass=True)
        self.assertEqual(status, 200)
        self.assertIn("validation", [e["type"] for e in events])
        self.assertEqual([r["options"] for r in self.ollama.requests], [{**sampling, "num_ctx": server.NUM_CTX}] * 2)
        self.assertTrue(self.ollama.structured)
        for body in self.ollama.structured:                                    # o validador: temperatura 0, sem a amostragem
            self.assertEqual(body["options"], {"num_ctx": server.NUM_CTX, "temperature": 0})


class ReviewRemovedTests(ApiBase):
    def test_review_flag_is_ignored(self):
        self.start(lambda body: "Uma resposta longa o bastante para o antigo revisor de português olhar.")
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        status, events = self.chat(sid, "oi", review=True)
        self.assertEqual(status, 200)
        types = [e["type"] for e in events]
        self.assertNotIn("review", types)
        self.assertNotIn("status", types)
        self.assertNotIn("error", types)
        self.assertEqual(types[-1], "done")
        self.assertEqual(len(self.ollama.requests), 1)
        self.assertEqual(self.ollama.structured, [])                          # nenhuma chamada extra ao modelo


class EchoRecordedTests(ApiBase):
    def test_echo_is_stripped_from_events_and_history(self):
        self.start(["Pronto.\n\n[Ações executadas nesta resposta: run_command ls ✓]\n\nLembrete do sistema: nada"])
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        status, events = self.chat(sid, "oi")
        msg = [e["message"] for e in events if e["type"] == "message"]
        self.assertEqual(msg, [{"role": "assistant", "content": "Pronto."}])
        self.assertEqual(self.history_file(sid)[-1], {"role": "assistant", "content": "Pronto."})


def watchdog_threads():
    return [t for t in threading.enumerate() if t.name == "harness-vigia" and t.is_alive()]


class SlowAfterHeaders(BaseHTTPRequestHandler):
    """Ollama que manda os cabeçalhos e fica em silêncio (o recv do servidor fica bloqueado no corpo)."""
    gate = None
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        self.wfile.flush()
        SlowAfterHeaders.gate.wait(15)
        try:
            self.wfile.write(b'{"message":{"content":"tarde demais"}}\n')
        except OSError:
            pass

    def log_message(self, *a):
        pass


class DisconnectWatchdogTests(ApiBase):
    def open_chat(self, sid, message):
        body = json.dumps({"message": message}).encode()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        sock.sendall(f"POST /api/sessions/{sid}/chat HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        buf = b""
        while b'"usage"' not in buf:                                             # espera o evento usage
            chunk = sock.recv(65536)
            self.assertTrue(chunk, "o stream acabou antes do evento usage")
            buf += chunk
        return sock

    def wait_idle(self, sid, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if not self.req("GET", f"/api/sessions/{sid}")[1]["meta"]["busy"]:
                return
            time.sleep(0.05)
        self.fail("a sessão continuou ocupada")

    def check_disconnect(self, sid):
        before = len(watchdog_threads())
        sock = self.open_chat(sid, "pergunta demorada")
        self.assertEqual(len(watchdog_threads()), before + 1)                   # o vigia roda durante o pedido
        start = time.time()
        sock.close()                                                            # "Parar" enquanto o Ollama não diz nada
        self.wait_idle(sid, timeout=5)
        self.assertLess(time.time() - start, 5)                                 # bem antes dos 15 s do Ollama
        self.assertEqual(self.history_file(sid), [{"role": "user", "content": "pergunta demorada"}])   # a pergunta fica
        end = time.time() + 2
        while watchdog_threads() and time.time() < end:
            time.sleep(0.02)
        self.assertEqual(watchdog_threads(), [])                                # o vigia acabou junto com o pedido

    def test_disconnect_while_ollama_has_not_answered_frees_the_session(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.start(lambda body: (gate.wait(15), "tarde demais")[1])             # silêncio antes até dos cabeçalhos
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        errors = []
        orig = server.Handler._stream_turn

        def spy(handler, *a, **kw):
            failed = orig(handler, *a, **kw)
            errors.append(failed)
            return failed
        server.Handler._stream_turn = spy
        self.addCleanup(setattr, server.Handler, "_stream_turn", orig)
        self.check_disconnect(sid)
        self.assertEqual(errors, [False])                                       # desconexão não é erro

    def test_disconnect_while_ollama_is_silent_after_the_headers(self):
        SlowAfterHeaders.gate = gate = threading.Event()
        self.addCleanup(gate.set)
        slow = ThreadingHTTPServer(("127.0.0.1", 0), SlowAfterHeaders)
        slow.daemon_threads = True
        threading.Thread(target=slow.serve_forever, daemon=True).start()
        self.addCleanup(slow.server_close)
        self.addCleanup(slow.shutdown)
        self.start([])
        server.OLLAMA_URL = f"http://127.0.0.1:{slow.server_address[1]}"      # o HarnessServer restaura no stop
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        self.check_disconnect(sid)

    def test_link_cut_makes_the_stream_raise_disconnected(self):
        link = server.OllamaLink()
        link.cancel()
        with self.assertRaises(server.Disconnected):
            list(server.ollama_stream("m", link=link)([{"role": "user", "content": "x"}], []))

    def test_a_finished_turn_leaves_no_watchdog_behind(self):
        self.start(["oi"])
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        self.assertEqual(self.chat(sid, "oi")[0], 200)
        self.wait_idle(sid, 5)
        self.assertEqual(watchdog_threads(), [])


@requires_playwright
class ReviewOptionGoneE2E(E2ETestCase):
    def test_review_option_and_old_key_are_gone(self):
        page = self.start(["Olá!"])
        page.evaluate("localStorage.setItem('harness-review', '1')")
        page.reload()
        page.wait_for_function("localStorage.getItem('harness-review') === null")
        self.assertEqual(page.locator("#review").count(), 0)
        self.assertNotIn("Revisar português", page.content())
        page.fill("#input", "oi")
        page.click("#send")
        page.wait_for_selector(".msg.assistant:has-text('Olá!')")
        self.assertNotIn("review", json.dumps(self.ollama.requests))
        self.assertEqual(self.ollama.structured, [])


if __name__ == "__main__":
    unittest.main()
