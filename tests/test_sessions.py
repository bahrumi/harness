"""Sessões no servidor: sessions.py (nomes, pastas, histórico, escrita atômica) e a API HTTP com o Ollama falso."""
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import context
import sessions
try:
    from e2e.fixture import FakeOllama, HarnessServer           # unittest discover -s tests
except ImportError:
    from tests.e2e.fixture import FakeOllama, HarnessServer     # python3 -m unittest tests.test_sessions
from sessions import SessionBusy, SessionError, SessionNotFound, Sessions


def tool_call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


class SessionsUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.s = Sessions(self.base / "sessions", self.base / "ws")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ids_are_sortable_safe_and_strictly_validated(self):
        meta = self.s.create("x")
        self.assertRegex(meta["id"], r"^\d{8}-\d{6}-[0-9a-f]{6}$")
        (self.base / "segredo").mkdir()
        (self.base / "segredo" / "meta.json").write_text("{}")
        for bad in ("..", "../segredo", "/etc", "a/b", "", None, 5, meta["id"] + "/..", meta["id"].upper() + "X",
                    "20261013-205012-ABCDEF", "20261013-205012-ab12c", " " + meta["id"]):
            for op in (self.s.get, lambda sid: self.s.rename(sid, "t"), self.s.delete, lambda sid: self.s.begin_turn(sid, "oi")):
                with self.assertRaises(SessionError, msg=repr(bad)):
                    op(bad)
        with self.assertRaises(SessionNotFound):
            self.s.get("20261013-205012-ab12cd")
        self.assertTrue((self.base / "segredo" / "meta.json").exists())

    def test_folder_rules(self):
        s = self.s
        for bad in ("/", "~", str(Path.home()), "relativo/pasta", "./x", "   ", "~usuario_que_nao_existe_xyz/p", 5, ["a"], "/tmp/\x00x",
                    str(s.root), str(s.root / "sub" / "x")):
            with self.assertRaises(SessionError, msg=repr(bad)):
                s.create("t", folder=bad)
        f = self.base / "arquivo.txt"
        f.write_text("x")
        with self.assertRaises(SessionError):
            s.create("t", folder=str(f))
        sneaky = str(s.root.parent / "ws" / ".." / "sessions" / "abc")         # normalizado com resolve()
        with self.assertRaises(SessionError):
            s.create("t", folder=sneaky)
        (self.base / "atalho").symlink_to(s.root, target_is_directory=True)     # link que aponta para dentro da raiz
        with self.assertRaises(SessionError):
            s.create("t", folder=str(self.base / "atalho" / "x"))
        new = self.base / "a" / "b" / "projeto"
        meta = s.create("t", folder=str(new))                                    # cria com os pais
        self.assertTrue(new.is_dir())
        self.assertEqual(meta["folder"], str(new))
        self.assertEqual(s.create("u", folder=str(new) + "/")["folder"], str(new))   # várias sessões na mesma pasta
        with mock.patch.dict(os.environ, {"HOME": str(self.base)}):
            self.assertEqual(s.create("v", folder="~/proj")["folder"], str(self.base / "proj"))
            with self.assertRaises(SessionError):
                s.create("v", folder="~")

    def test_default_folder_is_a_new_slugged_folder_under_the_workspace_root(self):
        a = self.s.create("Meu Projeto: Ação & C++!")
        self.assertEqual(a["folder"], str(self.base / "ws" / "meu-projeto-acao-c"))
        b = self.s.create("meu projeto ação c")
        self.assertEqual(b["folder"], str(self.base / "ws" / "meu-projeto-acao-c-2"))
        (self.base / "ws" / "meu-projeto-acao-c-3").write_text("um arquivo ocupa o nome")
        self.assertEqual(self.s.create("Meu projeto ação C")["folder"], str(self.base / "ws" / "meu-projeto-acao-c-4"))
        self.assertEqual(self.s.create()["folder"], str(self.base / "ws" / "sessao"))
        self.assertEqual(self.s.create("!!!")["folder"], str(self.base / "ws" / "sessao-2"))
        self.assertEqual(len(sessions.slugify("x" * 100)), 40)

    def test_titles(self):
        for bad in (5, ["a"], "x" * 121, "duas\nlinhas", "tab\tno meio"):
            with self.assertRaises(SessionError, msg=repr(bad)):
                self.s.create(bad)
        sid = self.s.create("  Velho  ")["id"]
        self.assertEqual(self.s.get(sid)["meta"]["title"], "Velho")
        self.assertEqual(self.s.rename(sid, "Novo")["title"], "Novo")
        self.assertEqual(self.s.get(sid)["meta"]["title"], "Novo")
        with self.assertRaises(SessionError):
            self.s.rename(sid, "a\nb")
        self.assertEqual(self.s.get(sid)["meta"]["title"], "Novo")
        self.assertEqual(sessions.auto_title("  oi\n\n  tudo   bem? "), "oi tudo bem?")
        long = sessions.auto_title("palavra " * 20)
        self.assertEqual(len(long), 60)
        self.assertTrue(long.endswith("…"))

    def test_history_import(self):
        good = [{"role": "user", "content": "oi", "extra": 1},
                {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "list_dir", "arguments": {}}}]},
                {"role": "tool", "tool_name": "list_dir", "content": "(vazio)"},
                {"role": "assistant", "content": "pronto"}]
        meta = self.s.create("imp", history=good)
        self.assertEqual(meta["messages"], 4)
        h = self.s.get(meta["id"])["history"]
        self.assertEqual(h[0], {"role": "user", "content": "oi"})               # campos desconhecidos saem
        self.assertEqual(h[1:], good[1:])
        bad_cases = ("texto", {"role": "user"}, [1], [{"role": "system", "content": "x"}], [{"role": "user", "content": 5}],
                     [{"role": "user"}], [{"role": "assistant", "content": "", "tool_calls": "x"}],
                     [{"role": "tool", "content": "", "tool_name": 3}],
                     [{"role": "user", "content": "x" * (sessions.MAX_IMPORT_BYTES + 10)}])
        before = len(self.s.list())
        for bad in bad_cases:
            with self.assertRaises(SessionError, msg=repr(bad)[:60]):
                self.s.create("imp", history=bad)
        self.assertEqual(len(self.s.list()), before)

    def test_delete_never_touches_the_work_folder(self):
        work = self.base / "projeto"
        meta = self.s.create("t", folder=str(work))
        (work / "codigo.py").write_text("print(1)")
        self.s.delete(meta["id"])
        self.assertTrue((work / "codigo.py").exists())
        self.assertFalse((self.s.root / meta["id"]).exists())
        with self.assertRaises(SessionNotFound):
            self.s.delete(meta["id"])
        auto = self.s.create("auto")
        self.s.delete(auto["id"])
        self.assertTrue(Path(auto["folder"]).is_dir())

    def test_atomic_writes_leave_no_garbage(self):
        meta = self.s.create("t", history=[{"role": "user", "content": "a"}])
        d = self.s.root / meta["id"]
        self.s.rename(meta["id"], "u")
        turn = self.s.begin_turn(meta["id"], "b")
        turn.record({"role": "assistant", "content": "c"})
        turn.finish(False)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["history.json", "meta.json"])
        before = (d / "meta.json").read_text()
        with mock.patch("sessions.os.replace", side_effect=OSError("disco cheio")):
            with self.assertRaises(OSError):
                self.s.rename(meta["id"], "v")
        self.assertEqual((d / "meta.json").read_text(), before)                  # o antigo continua inteiro
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["history.json", "meta.json"])

    def test_list_is_sorted_by_updated_with_message_count(self):
        a = self.s.create("a")
        b = self.s.create("b")
        c = self.s.create("c")
        self.assertEqual([m["id"] for m in self.s.list()], [c["id"], b["id"], a["id"]])
        t = self.s.begin_turn(a["id"], "oi")
        t.record({"role": "assistant", "content": "olá"})
        t.finish(False)
        lst = self.s.list()
        self.assertEqual([m["id"] for m in lst], [a["id"], c["id"], b["id"]])
        self.assertEqual(lst[0]["messages"], 2)
        self.assertFalse(lst[0]["busy"])
        (self.s.root / "lixo").mkdir()                                           # pastas estranhas são ignoradas
        (self.s.root / "20261013-205012-ab12cd").mkdir()
        self.assertEqual(len(self.s.list()), 3)

    def test_one_turn_at_a_time_and_auto_title(self):
        sid = self.s.create()["id"]
        t = self.s.begin_turn(sid, "  Como compilo\neste programa em C++ com otimização máxima e avisos ligados?")
        self.assertTrue(self.s.busy(sid))
        with self.assertRaises(SessionBusy):
            self.s.begin_turn(sid, "outra")
        with self.assertRaises(SessionBusy):
            self.s.delete(sid)
        t.finish(False)
        self.assertFalse(self.s.busy(sid))
        meta = self.s.get(sid)["meta"]
        self.assertTrue(meta["title"].startswith("Como compilo este programa"))
        self.assertLessEqual(len(meta["title"]), 60)
        t = self.s.begin_turn(sid, "segunda")                                     # o título não muda mais
        t.finish(False)
        self.assertEqual(self.s.get(sid)["meta"]["title"], meta["title"])

    def test_settle_trims_incomplete_calls_and_drops_unanswered_questions(self):
        u = {"role": "user", "content": "q"}
        call = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "list_dir", "arguments": {}}}]}
        res = {"role": "tool", "tool_name": "list_dir", "content": "ok"}
        old = [{"role": "user", "content": "antes"}, {"role": "assistant", "content": "r"}]
        self.assertEqual(sessions.settle(old + [u, call], 2, False), old + [u])          # desconectou: a pergunta fica
        self.assertEqual(sessions.settle(old + [u, call], 2, True), old)                 # erro sem nada completo: sai
        self.assertEqual(sessions.settle(old + [u, call, res, call], 2, True), old + [u, call, res])
        self.assertEqual(sessions.settle(old + [u, call, res], 2, False), old + [u, call, res])
        self.assertEqual(context.trim_incomplete([]), [])
        two = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "a"}}, {"function": {"name": "b"}}]}
        self.assertEqual(context.trim_incomplete([two, res]), [])
        self.assertEqual(context.trim_incomplete([two, res, res]), [two, res, res])

    def test_turn_rechecks_the_folder_from_meta(self):
        meta = self.s.create("t")
        d = self.s.root / meta["id"]
        m = json.loads((d / "meta.json").read_text())
        m["folder"] = "/"                                                          # meta.json editado à mão
        (d / "meta.json").write_text(json.dumps(m))
        with self.assertRaises(SessionError):
            self.s.begin_turn(meta["id"], "oi")
        self.assertFalse(self.s.busy(meta["id"]))
        self.assertEqual(self.s.get(meta["id"])["history"], [])


class SessionsApiTests(unittest.TestCase):
    """API via HTTP real: Ollama falso + server.Handler (sem navegador)."""

    def start(self, script):
        self.ollama = FakeOllama(script).start()
        self.addCleanup(self.ollama.stop)
        self.srv = HarnessServer(self.ollama.url).start()
        self.addCleanup(self.srv.stop)
        self.port = int(self.srv.url.rsplit(":", 1)[1])

    def conn(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json", **(headers or {})}
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers=h)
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
        """Manda uma mensagem e devolve (status, eventos)."""
        c, r = self.conn("POST", f"/api/sessions/{sid}/chat", {"message": message, **extra})
        if r.status != 200:
            out = (r.status, json.loads(r.read()))
            c.close()
            return out
        events = [json.loads(line[5:]) for line in r.read().decode().split("\n\n") if line.startswith("data:")]
        c.close()
        return 200, events

    def history_file(self, sid):
        return json.loads((self.srv.sessions_dir / sid / "history.json").read_text())

    def wait_idle(self, sid, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if not self.req("GET", f"/api/sessions/{sid}")[1]["meta"]["busy"]:
                return
            time.sleep(0.05)
        self.fail("a sessão continuou ocupada")

    def test_crud(self):
        self.start([])
        self.assertEqual(self.req("GET", "/api/sessions"), (200, {"sessions": []}))
        folder = Path(self.srv.tmp.name) / "proj"
        status, meta = self.req("POST", "/api/sessions", {"title": "Primeira", "folder": str(folder)})
        self.assertEqual(status, 201)
        self.assertEqual((meta["title"], meta["folder"]), ("Primeira", str(folder.resolve())))
        self.assertTrue(folder.is_dir())
        status, meta2 = self.req("POST", "/api/sessions", {})
        self.assertEqual(Path(meta2["folder"]).parent, self.srv.workspace.resolve())
        ids = [m["id"] for m in self.req("GET", "/api/sessions")[1]["sessions"]]
        self.assertEqual(ids, [meta2["id"], meta["id"]])
        status, got = self.req("GET", f"/api/sessions/{meta['id']}")
        self.assertEqual((status, got["history"], got["meta"]["title"]), (200, [], "Primeira"))
        self.assertEqual(self.req("PUT", f"/api/sessions/{meta['id']}", {"title": "Renomeada"})[1]["title"], "Renomeada")
        for bad in ({"title": "a\nb"}, {"title": "x" * 200}, {"title": 5}, {}, [1]):
            status, body = self.req("PUT", f"/api/sessions/{meta['id']}", bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("error", body)
        for bad in ({"folder": "/"}, {"folder": "relativa"}, {"folder": str(Path.home())}, {"title": 1},
                    {"folder": str(self.srv.sessions_dir / "x")}, {"history": [{"role": "x", "content": ""}]}, ["x"]):
            status, body = self.req("POST", "/api/sessions", bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("error", body)
        status, imp = self.req("POST", "/api/sessions", {"title": "Conversa importada",
                                                         "history": [{"role": "user", "content": "oi"}, {"role": "assistant", "content": "olá"}]})
        self.assertEqual((status, imp["messages"]), (201, 2))
        self.assertEqual(self.req("GET", "/api/sessions/20261013-205012-ab12cd")[0], 404)
        self.assertEqual(self.req("GET", "/api/sessions/..%2F..%2Fetc")[0], 400)
        self.assertEqual(self.req("GET", "/api/sessions/x/y/z")[0], 404)
        self.assertEqual(self.req("DELETE", f"/api/sessions/{meta['id']}"), (200, {}))
        self.assertEqual(self.req("GET", f"/api/sessions/{meta['id']}")[0], 404)
        self.assertEqual(self.req("DELETE", f"/api/sessions/{meta['id']}")[0], 404)
        self.assertTrue(folder.is_dir())                                         # a pasta de trabalho fica
        cfg = self.req("GET", "/api/config")[1]
        self.assertEqual(cfg["workspace_root"], str(self.srv.workspace.resolve()))

    def test_chat_records_history_runs_tools_in_the_session_folder_and_titles_it(self):
        self.start([tool_call("write_file", path="ola.txt", content="oi"), "Pronto, criei o arquivo."])
        folder = Path(self.srv.tmp.name) / "projeto"
        sid = self.req("POST", "/api/sessions", {"folder": str(folder)})[1]["id"]
        status, events = self.chat(sid, "crie ola.txt com o texto oi")
        self.assertEqual(status, 200)
        types = [e["type"] for e in events]
        self.assertEqual(types[-1], "done")
        self.assertNotIn("error", types)
        self.assertEqual((folder / "ola.txt").read_text(), "oi")
        self.assertFalse((self.srv.workspace / "ola.txt").exists())
        self.assertIn(str(folder.resolve()), self.ollama.requests[0]["messages"][0]["content"])   # o prompt cita a pasta
        h = self.history_file(sid)
        self.assertEqual([m["role"] for m in h], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(h[0], {"role": "user", "content": "crie ola.txt com o texto oi"})
        self.assertEqual(h[-1]["content"], "Pronto, criei o arquivo.")
        self.assertEqual(h[1:], [e["message"] for e in events if e["type"] == "message"])   # o que foi emitido foi gravado
        meta = self.req("GET", f"/api/sessions/{sid}")[1]["meta"]
        self.assertEqual((meta["title"], meta["messages"], meta["busy"]), ("crie ola.txt com o texto oi", 4, False))
        # o segundo pedido manda o histórico guardado ao modelo
        self.chat(sid, "obrigado")
        sent = [m["content"] for m in self.ollama.requests[-1]["messages"] if m["role"] == "user"]
        self.assertEqual(sent[0], "crie ola.txt com o texto oi")
        self.assertEqual(len(self.history_file(sid)), 6)
        self.assertEqual(self.req("GET", f"/api/sessions/{sid}")[1]["meta"]["title"], "crie ola.txt com o texto oi")

    def test_bad_requests(self):
        self.start([])
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        for bad in ({}, {"message": ""}, {"message": "   "}, {"message": 5}, {"message": None}, ["oi"]):
            self.assertEqual(self.req("POST", f"/api/sessions/{sid}/chat", bad)[0], 400, bad)
        self.assertEqual(self.chat("20261013-205012-ab12cd", "oi")[0], 404)
        self.assertEqual(self.chat("..", "oi")[0], 400)
        self.assertEqual(self.req("POST", f"/api/sessions/{sid}/outra", {"message": "oi"})[0], 404)
        self.assertEqual(self.history_file(sid), [])
        self.assertEqual(self.ollama.requests, [])

    def test_error_without_reply_drops_the_question(self):
        self.start([[{"error": "modelo não encontrado"}]])
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        status, events = self.chat(sid, "oi")
        self.assertIn("error", [e["type"] for e in events])
        self.assertEqual(self.history_file(sid), [])

    def test_second_request_in_the_same_session_gets_409(self):
        gate = threading.Event()

        def slow(body):
            gate.wait(10)
            return "resposta lenta"
        self.start(slow)
        sid = self.req("POST", "/api/sessions", {})[1]["id"]
        other = self.req("POST", "/api/sessions", {})[1]["id"]
        result = {}
        t = threading.Thread(target=lambda: result.update(first=self.chat(sid, "primeira")))
        t.start()
        end = time.time() + 10
        while not self.req("GET", f"/api/sessions/{sid}")[1]["meta"]["busy"] and time.time() < end:
            time.sleep(0.02)
        status, body = self.chat(sid, "segunda")
        self.assertEqual(status, 409)
        self.assertIn("error", body)
        self.assertEqual(self.req("DELETE", f"/api/sessions/{sid}")[0], 409)
        self.assertEqual(self.req("PUT", f"/api/sessions/{sid}", {"title": "pode renomear"})[0], 200)
        gate.set()
        status, events = self.chat(other, "outra sessão não espera")                # sessões diferentes não se travam
        self.assertEqual(status, 200)
        t.join(10)
        self.assertEqual(result["first"][0], 200)
        self.assertEqual([m["content"] for m in self.history_file(sid)], ["primeira", "resposta lenta"])
        self.assertEqual(self.req("GET", f"/api/sessions/{sid}")[1]["meta"]["title"], "pode renomear")
        self.assertEqual(self.chat(sid, "terceira")[0], 200)

    def test_disconnect_keeps_only_complete_messages(self):
        many = [tool_call("write_file", path=f"f{i}.txt", content="x") for i in range(6)]
        calls = []

        def script(body):
            calls.append(1)
            if len(calls) > 1:
                time.sleep(0.4)                                                  # dá tempo de a desconexão chegar
            return [{"message": {"content": "pensando "}}] * 20 + [many[len(calls) - 1]] if len(calls) <= 6 else "fim"
        self.start(script)
        folder = Path(self.srv.tmp.name) / "proj"
        sid = self.req("POST", "/api/sessions", {"folder": str(folder)})[1]["id"]
        body = json.dumps({"message": "crie arquivos"}).encode()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        sock.sendall(f"POST /api/sessions/{sid}/chat HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        buf = b""
        while True:                                                              # lê até o primeiro resultado de tool
            chunk = sock.recv(65536)
            self.assertTrue(chunk, "o stream acabou antes do primeiro resultado de tool")
            buf += chunk
            evs = [json.loads(x[5:]) for x in buf.decode(errors="ignore").split("\n\n")[:-1] if x.startswith("data:")]
            if any(e["type"] == "message" and e["message"]["role"] == "tool" for e in evs):
                break
        sock.close()                                                             # "Parar" no meio do pedido
        self.wait_idle(sid)
        h = self.history_file(sid)
        self.assertEqual(h[0], {"role": "user", "content": "crie arquivos"})
        self.assertGreaterEqual(len(h), 3)
        self.assertEqual(context.trim_incomplete(h), h)                          # nenhuma tool call sem resultado
        self.assertEqual(h[-1]["role"], "tool")
        self.assertLess(len(calls), 6)                                           # parou no meio, não foi até o fim
        self.assertTrue((folder / "f0.txt").exists())
        self.assertNotIn("fim", json.dumps(h))
        self.assertEqual(self.chat(sid, "e agora?")[0], 200)                     # a trava foi solta

    def test_harness_private_data_is_out_of_reach_even_from_an_ancestor_folder(self):
        ctx = {}

        def script(body):
            if body["messages"][-1].get("content") == "uma conversa privada":     # a outra sessão: só conversa
                return "resposta privada"
            n = sum(1 for m in body["messages"] if m["role"] == "tool")
            rel, other = ctx["rel"], ctx["other"]
            steps = [tool_call("read_file", path=f"{rel}/{other}/history.json"), tool_call("write_file", path=f"{rel}/x/history.json", content="x"),
                     tool_call("list_dir", path=rel), tool_call("read_file", path="meu.txt")]
            return [steps[n]] if n < len(steps) else "ok"
        self.start(script)
        ctx["rel"] = self.srv.sessions_dir.name
        ctx["other"] = other = self.req("POST", "/api/sessions", {"title": "segredo"})[1]["id"]
        self.assertEqual(self.chat(other, "uma conversa privada")[0], 200)
        self.assertIn("uma conversa privada", json.dumps(self.history_file(other)))    # o segredo existe em disco
        ancestor = self.srv.sessions_dir.parent                                  # contém a raiz de sessões: é aceita
        (ancestor / "meu.txt").write_text("conteúdo do projeto")
        sid = self.req("POST", "/api/sessions", {"folder": str(ancestor)})[1]["id"]
        status, events = self.chat(sid, "leia tudo")
        results = [e["message"]["content"] for e in events if e["type"] == "message" and e["message"]["role"] == "tool"]
        self.assertEqual(status, 200)
        self.assertEqual(len(results), 4)
        for blocked in results[:3]:
            self.assertIn("dado privado do harness", blocked)
        self.assertNotIn("uma conversa privada", json.dumps(events))             # ...mas não chega ao modelo da outra sessão
        self.assertFalse((self.srv.sessions_dir / "x").exists())
        self.assertEqual(results[3], "conteúdo do projeto")                     # o resto da pasta continua acessível

    def test_disconnect_while_waiting_for_approval_frees_the_session_fast(self):
        def script(body):
            done = any(m["role"] == "tool" for m in body["messages"])
            return "ok" if done else [tool_call("run_command", command="touch rodou.txt")]
        self.start(script)
        folder = Path(self.srv.tmp.name) / "aprov"
        sid = self.req("POST", "/api/sessions", {"folder": str(folder)})[1]["id"]
        body = json.dumps({"message": "rode"}).encode()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=30)
        sock.sendall(f"POST /api/sessions/{sid}/chat HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
        buf = b""
        while b'"approval"' not in buf:                                          # espera o pedido de aprovação
            chunk = sock.recv(65536)
            self.assertTrue(chunk, "o stream acabou antes do pedido de aprovação")
            buf += chunk
        start = time.time()
        sock.close()                                                             # sai sem aprovar (trocou de sessão)
        self.wait_idle(sid, timeout=5)                                           # antes: presa até 300 s
        self.assertLess(time.time() - start, 5)
        self.assertFalse((folder / "rodou.txt").exists())                        # nada foi executado
        self.assertEqual(context.trim_incomplete(self.history_file(sid)), self.history_file(sid))

    def test_cross_site_requests_are_refused_by_fetch_metadata(self):
        self.start([])
        for site, expected in (("cross-site", 403), ("same-site", 403), ("same-origin", 200), ("none", 200)):
            for path in ("/api/sessions", "/api/config", "/api/image?u=https%3A%2F%2Fexemplo.com%2Fa.png"):
                status, body = self.req("GET", path, headers={"Sec-Fetch-Site": site})
                blocked = status == 403 and "origem nao permitida" in json.dumps(body) if isinstance(body, dict) else b"origem nao permitida" in body
                self.assertEqual(blocked, expected == 403, (site, path, status))

    def test_origin_lock_on_session_endpoints(self):
        self.start([])
        sid = self.req("POST", "/api/sessions", {"title": "t"})[1]["id"]
        for origin in ("http://evil.example", "null"):
            h = {"Origin": origin}
            self.assertEqual(self.req("GET", "/api/sessions", headers=h)[0], 403)
            self.assertEqual(self.req("POST", "/api/sessions", {}, h)[0], 403)
            self.assertEqual(self.req("GET", f"/api/sessions/{sid}", headers=h)[0], 403)
            self.assertEqual(self.req("PUT", f"/api/sessions/{sid}", {"title": "x"}, h)[0], 403)
            self.assertEqual(self.req("POST", f"/api/sessions/{sid}/chat", {"message": "oi"}, h)[0], 403)
            self.assertEqual(self.req("DELETE", f"/api/sessions/{sid}", headers=h)[0], 403)
        self.assertEqual(self.req("GET", "/api/sessions", headers={"Host": f"evil.example:{self.port}"})[0], 403)
        self.assertEqual(len(self.req("GET", "/api/sessions")[1]["sessions"]), 1)
        self.assertEqual(self.req("GET", f"/api/sessions/{sid}")[1]["meta"]["title"], "t")
        self.assertEqual(self.ollama.requests, [])

    def test_stateless_chat_still_works(self):
        self.start([tool_call("write_file", path="a.txt", content="1"), "ok"])
        c, r = self.conn("POST", "/api/chat", {"messages": [{"role": "user", "content": "oi"}]})
        events = [json.loads(x[5:]) for x in r.read().decode().split("\n\n") if x.startswith("data:")]
        c.close()
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual([e["message"]["role"] for e in events if e["type"] == "message"], ["assistant", "tool", "assistant"])
        self.assertEqual((self.srv.workspace / "a.txt").read_text(), "1")
        self.assertEqual(self.req("GET", "/api/sessions")[1]["sessions"], [])


if __name__ == "__main__":
    unittest.main()
