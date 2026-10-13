"""E2E: sessões na interface (barra lateral, diálogo de nova sessão, troca, renomear, excluir, migração, 409, gaveta)."""
import json
import time
import unittest
from pathlib import Path

import server
from context import trim_incomplete

from .fixture import E2ETestCase, requires_playwright


def last_user(body):
    """Texto da última mensagem do usuário, sem o cabeçalho "Pedido atual" que a context.py acrescenta."""
    text = next((m["content"] for m in reversed(body["messages"]) if m["role"] == "user"), "")
    return text.split("\n")[-1].strip()


def echo(body):
    return "resposta para " + last_user(body)


@requires_playwright
class SessionsUIE2E(E2ETestCase):
    # --- ajudantes ---------------------------------------------------------------------------------------------
    def send(self, text, page=None):
        page = page or self.page
        page.fill("#input", text)
        page.click("#send")

    def wait_ready(self, page=None):
        (page or self.page).wait_for_selector(".sess-item.active", state="attached")

    def active_id(self, page=None):
        page = page or self.page
        self.wait_ready(page)
        return page.get_attribute(".sess-item.active", "data-id")

    def history(self, sid):
        return json.loads((self.srv.sessions_dir / sid / "history.json").read_text())

    def meta(self, sid):
        return json.loads((self.srv.sessions_dir / sid / "meta.json").read_text())

    def wait_idle(self, sid, timeout=15):
        end = time.monotonic() + timeout
        while server.SESSIONS.busy(sid):
            self.assertLess(time.monotonic(), end, "a sessão não foi liberada")
            time.sleep(0.1)

    def wait_send_ready(self, page=None):
        (page or self.page).wait_for_function("document.querySelector('#send').textContent === 'Enviar'")

    def new_session(self, title="", folder=None, page=None):
        page = page or self.page
        before = self.active_id(page)
        page.click("#newSess")
        page.wait_for_selector("#sessDlg[open]")
        page.fill("#sessTitleIn", title)
        if folder is not None:
            page.check("#sessFolderPick")
            page.fill("#sessFolderIn", folder)
        page.click("#sessCreate")
        page.wait_for_function("id => { const a = document.querySelector('.sess-item.active'); return a && a.dataset.id !== id; }", arg=before)
        page.wait_for_selector("#sessDlg:not([open])", state="attached")
        return self.active_id(page)

    def answer_dialogs(self, page, reply=None):
        """Aceita confirm/prompt (com `reply` no prompt) e guarda as mensagens em self.dialogs."""
        self.dialogs = []

        def handle(d):
            self.dialogs.append((d.type, d.message))
            d.accept(reply) if d.type == "prompt" and reply is not None else d.accept()
        page.on("dialog", handle)

    # --- testes ------------------------------------------------------------------------------------------------
    def test_first_visit_creates_a_session_automatically(self):
        self.start(echo)
        sid = self.active_id()
        self.assertEqual([s["id"] for s in server.SESSIONS.list()], [sid])
        self.assertEqual(self.history(sid), [])
        folder = Path(self.meta(sid)["folder"])
        self.assertTrue(folder.is_dir())
        self.assertEqual(folder.parent, self.srv.workspace.resolve())       # pasta nova no workspace
        self.assertEqual(self.page.text_content("#sessTitle"), "Sem título")
        self.assertEqual(self.page.text_content("#sessFolder"), str(folder))
        self.page.wait_for_selector(".empty")
        self.assertEqual(self.page.locator("#clear").count(), 0)              # "Nova conversa" virou "+ Nova sessão"

    def test_create_with_new_folder_given_folder_and_invalid_folder(self):
        self.start(echo)
        first = self.active_id()
        sid = self.new_session("Projeto A")
        self.assertNotEqual(sid, first)
        meta = self.meta(sid)
        self.assertEqual(meta["title"], "Projeto A")
        self.assertEqual(Path(meta["folder"]), self.srv.workspace.resolve() / "projeto-a")
        self.assertTrue(Path(meta["folder"]).is_dir())
        self.assertEqual(self.page.text_content("#sessTitle"), "Projeto A")

        # pasta inválida: o erro 400 do servidor aparece no próprio diálogo, que continua aberto
        self.page.click("#newSess")
        self.page.wait_for_selector("#sessDlg[open]")
        options = self.page.eval_on_selector_all("#folderList option", "os => os.map(o => o.value)")
        self.assertIn(meta["folder"], options)                                # sugestões: pastas já usadas, sem repetir
        self.assertEqual(len(options), len(set(options)))
        self.assertTrue(self.page.is_disabled("#sessFolderIn"))
        self.page.check("#sessFolderPick")
        self.page.fill("#sessFolderIn", "pasta/relativa")
        self.page.click("#sessCreate")
        self.page.wait_for_function("document.querySelector('#sessMsg').textContent.includes('absoluto')")
        self.page.fill("#sessFolderIn", "/")
        self.page.click("#sessCreate")
        self.page.wait_for_function("document.querySelector('#sessMsg').textContent.includes('raiz')")
        self.assertTrue(self.page.is_visible("#sessDlg"))
        self.assertEqual(len(server.SESSIONS.list()), 2)
        self.page.click("#sessCancel")

        # pasta informada (ainda não existe: é criada)
        target = Path(self.srv.tmp.name) / "meus projetos" / "app"
        sid2 = self.new_session("", str(target))
        self.assertEqual(Path(self.meta(sid2)["folder"]), target.resolve())
        self.assertTrue(target.is_dir())
        self.assertEqual(self.page.text_content("#sessFolder"), str(target.resolve()))
        self.assertEqual(self.page.get_attribute(".sess-item.active .sess-folder", "title"), str(target.resolve()))
        self.assertEqual(self.page.text_content(".sess-item.active .sess-folder"), "…/meus projetos/app")
        self.assertEqual(self.page.text_content(".sess-item.active .sess-title"), "Sem título")

    def test_messages_go_to_the_right_session_rename_and_delete(self):
        self.start(echo)
        a = self.active_id()
        self.send("mensagem um")
        self.page.wait_for_selector(".msg.assistant:has-text('resposta para mensagem um')")
        self.wait_send_ready()
        b = self.new_session("Segunda")
        self.page.wait_for_selector(".empty")
        self.send("mensagem dois")
        self.page.wait_for_selector(".msg.assistant:has-text('resposta para mensagem dois')")
        self.wait_send_ready()

        self.assertEqual([m["content"] for m in self.history(a)], ["mensagem um", "resposta para mensagem um"])
        self.assertEqual([m["content"] for m in self.history(b)], ["mensagem dois", "resposta para mensagem dois"])
        # o cliente manda só a mensagem nova: o modelo da sessão B não viu a conversa da A
        self.assertNotIn("mensagem um", json.dumps(self.ollama.requests[-1]["messages"]))
        # título automático vindo do servidor, atualizado na lista depois da primeira mensagem
        self.page.wait_for_selector(f".sess-item[data-id='{a}'] .sess-title:has-text('mensagem um')")

        self.page.click(f".sess-item[data-id='{a}'] .sess-open")             # volta para a A: histórico do servidor
        self.page.wait_for_selector(".msg.user:has-text('mensagem um')")
        self.assertEqual(self.page.locator(".msg.user:has-text('mensagem dois')").count(), 0)
        self.send("mensagem três")
        self.page.wait_for_selector(".msg.assistant:has-text('resposta para mensagem três')")
        self.wait_send_ready()
        self.assertEqual(len(self.history(a)), 4)
        self.assertEqual(len(self.history(b)), 2)

        # renomear (✎)
        self.answer_dialogs(self.page, "Nome <b>novo</b>")
        self.page.click(f".sess-item[data-id='{a}'] .rename")
        self.page.wait_for_selector(f".sess-item[data-id='{a}'] .sess-title:has-text('Nome <b>novo</b>')")
        self.assertEqual(self.meta(a)["title"], "Nome <b>novo</b>")
        self.assertEqual(self.page.text_content("#sessTitle"), "Nome <b>novo</b>")   # texto, nunca HTML
        self.assertEqual(self.page.locator("#sessList b, header b").count(), 0)

        # excluir a sessão ativa: avisa que a pasta fica, passa para a mais recente que sobrou
        folder_a = self.meta(a)["folder"]
        self.page.click(f".sess-item[data-id='{a}'] .del")
        self.page.wait_for_function("id => !document.querySelector(`.sess-item[data-id='${id}']`)", arg=a)
        kind, msg = self.dialogs[-1]
        self.assertEqual(kind, "confirm")
        self.assertIn("NÃO é apagada", msg)
        self.assertIn(folder_a, msg)
        self.assertFalse((self.srv.sessions_dir / a).exists())
        self.assertTrue(Path(folder_a).is_dir())                              # a pasta continua existindo
        self.assertEqual(self.active_id(), b)
        self.page.wait_for_selector(".msg.user:has-text('mensagem dois')")

        # excluir a última: cria uma nova para continuar
        self.page.click(f".sess-item[data-id='{b}'] .del")
        self.page.wait_for_function("id => { const a = document.querySelector('.sess-item.active'); return a && a.dataset.id !== id; }", arg=b)
        remaining = server.SESSIONS.list()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["id"], self.active_id())
        self.assertEqual(remaining[0]["messages"], 0)

    def test_switching_session_mid_request_leaks_nothing_and_keeps_only_complete_messages(self):
        def script(body):
            if "pedido lento" not in last_user(body):
                return "resposta rápida"
            if not any(m["role"] == "tool" for m in body["messages"]):
                return {"message": {"tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "a.txt", "content": "x"}}}]}}
            time.sleep(2.5)                                                   # o modelo demora para responder
            return "resposta lenta final"

        self.start(script)
        a = self.active_id()
        self.send("pedido lento")
        self.page.wait_for_selector("details.tool.done")                     # write_file terminou; o modelo está "pensando"
        b = self.new_session("Outra")                                         # troca no meio do pedido
        self.assertEqual(self.page.locator("details.tool").count(), 0)

        self.page.click(f".sess-item[data-id='{a}'] .sess-open")             # volta logo: a A ainda está ocupada
        self.page.wait_for_selector("#sessNote:not([hidden])")
        self.assertIn("processando", self.page.text_content("#sessNote"))
        self.page.wait_for_selector("#sessNote[hidden]", state="attached", timeout=20000)   # recarregou quando ficou livre
        self.wait_idle(a)
        hist = self.history(a)
        self.assertEqual(hist[0], {"role": "user", "content": "pedido lento"})
        self.assertEqual(trim_incomplete(hist[1:]), hist[1:])                # só mensagens completas
        self.assertEqual([m["role"] for m in hist[:3]], ["user", "assistant", "tool"])
        self.page.wait_for_selector("details.tool.done")
        self.assertEqual(self.page.locator(".msg.user").count(), 1)

        self.page.click(f".sess-item[data-id='{b}'] .sess-open")
        self.page.wait_for_selector(".empty")
        self.send("oi")
        self.page.wait_for_selector(".msg.assistant:has-text('resposta rápida')")
        self.wait_send_ready()
        self.page.wait_for_timeout(500)
        body = self.page.text_content("#msgs")
        self.assertNotIn("resposta lenta", body)
        self.assertNotIn("pedido lento", body)
        self.assertEqual(self.page.locator("details.tool").count(), 0)
        self.assertEqual([m["content"] for m in self.history(b)], ["oi", "resposta rápida"])
        self.assertNotIn("resposta lenta", json.dumps(self.history(b)))

    def test_reload_reopens_the_active_session(self):
        self.start(echo)
        first = self.active_id()
        self.send("primeira conversa")
        self.page.wait_for_selector(".msg.assistant:has-text('resposta para primeira conversa')")
        self.wait_send_ready()
        second = self.new_session("Recente")
        self.page.click(f".sess-item[data-id='{first}'] .sess-open")         # a ativa é a mais antiga
        self.page.wait_for_selector(".msg.user:has-text('primeira conversa')")
        self.page.reload()
        self.assertEqual(self.active_id(), first)
        self.page.wait_for_selector(".msg.assistant:has-text('resposta para primeira conversa')")
        self.assertEqual(self.page.evaluate("localStorage.getItem('harness-session')"), first)
        # outra aba usou a sessão: ao voltar o foco para a janela, a lista e o histórico são recarregados
        server.SESSIONS.rename(first, "Renomeada lá")
        server.SESSIONS._write_history(first, self.history(first) + [{"role": "user", "content": "veio de outra aba"}])
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        self.page.wait_for_selector(".msg.user:has-text('veio de outra aba')")
        self.page.wait_for_selector("#sessTitle:has-text('Renomeada lá')")
        # a guardada não existe mais: abre a mais recente
        server.SESSIONS.delete(first)
        self.page.reload()
        self.assertEqual(self.active_id(), second)

    def test_old_browser_history_is_migrated(self):
        self.start(echo)
        server.SESSIONS.delete(self.active_id())                              # nenhuma sessão no servidor
        old = [{"role": "user", "content": "pergunta antiga"},
               {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "list_dir", "arguments": {"path": "."}}}]},
               {"role": "tool", "content": "a.txt", "tool_name": "list_dir"},
               {"role": "assistant", "content": "resposta antiga"}]
        self.page.evaluate("h => localStorage.setItem('harness-agent-history', JSON.stringify(h))", old)
        self.page.reload()
        self.page.wait_for_selector(".msg.assistant:has-text('resposta antiga')")
        self.assertEqual(self.page.text_content("#sessTitle"), "Conversa importada")
        sessions = server.SESSIONS.list()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["title"], "Conversa importada")
        self.assertEqual(self.history(sessions[0]["id"]), old)
        self.assertIsNone(self.page.evaluate("localStorage.getItem('harness-agent-history')"))
        self.page.reload()                                                    # não importa de novo
        self.page.wait_for_selector(".msg.assistant:has-text('resposta antiga')")
        self.assertEqual(len(server.SESSIONS.list()), 1)

    def test_busy_session_in_another_tab_shows_409(self):
        def script(body):
            if "demorado" in last_user(body):
                time.sleep(3)
            return "ok " + last_user(body)

        self.start(script)
        sid = self.active_id()
        self.send("pedido demorado")
        end = time.monotonic() + 5
        while not server.SESSIONS.busy(sid):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.05)

        other = self.context.new_page()                                       # outra aba, mesma sessão ativa
        other.set_default_timeout(15000)
        other.goto(self.srv.url)
        self.assertEqual(self.active_id(other), sid)
        other.wait_for_selector("#sessNote:not([hidden])")
        other.wait_for_selector(f".sess-item[data-id='{sid}'] .sess-busy")
        self.send("segunda pergunta", other)
        other.wait_for_selector(".msg.error:has-text('já está processando um pedido')")
        self.assertEqual(other.input_value("#input"), "segunda pergunta")      # o texto volta para a caixa
        self.assertEqual(other.locator(".msg.user:has-text('segunda pergunta')").count(), 0)

        self.answer_dialogs(other)                                            # excluir durante o pedido: 409
        other.click(f".sess-item[data-id='{sid}'] .del")
        end = time.monotonic() + 5
        while len(self.dialogs) < 2:
            self.assertLess(time.monotonic(), end)
            other.wait_for_timeout(50)
        self.assertEqual(self.dialogs[1][0], "alert")
        self.assertIn("processando um pedido", self.dialogs[1][1])
        self.assertTrue((self.srv.sessions_dir / sid).exists())

        self.page.wait_for_selector(".msg.assistant:has-text('ok pedido demorado')")
        self.wait_idle(sid)
        self.assertNotIn("segunda pergunta", json.dumps(self.history(sid)))

    def test_send_right_after_stop_waits_for_the_server_instead_of_409(self):
        def script(body):
            if "demorado" in last_user(body):
                time.sleep(2)
            return "ok " + last_user(body)

        self.start(script)
        sid = self.active_id()
        self.send("pedido demorado")
        end = time.monotonic() + 5
        while not server.SESSIONS.busy(sid):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.05)
        self.page.click("#send")                                              # Parar
        self.wait_send_ready()
        self.send("logo depois")                                              # o servidor ainda não soltou a sessão
        self.page.wait_for_selector(".msg.assistant:has-text('ok logo depois')")
        self.assertEqual(self.page.locator(".msg.error").count(), 0)
        self.wait_idle(sid)
        contents = [m["content"] for m in self.history(sid)]
        self.assertEqual(contents[0], "pedido demorado")
        self.assertEqual(contents[-2:], ["logo depois", "ok logo depois"])

    def test_narrow_layout_uses_a_drawer(self):
        self.start(echo)
        self.wait_ready()
        self.assertFalse(self.page.is_visible("#menuBtn"))
        self.assertTrue(self.page.is_visible("#sidebar"))
        self.page.set_viewport_size({"width": 600, "height": 800})
        self.page.wait_for_selector("#sidebar", state="hidden")
        self.assertTrue(self.page.is_visible("#menuBtn"))
        self.page.click("#menuBtn")
        self.page.wait_for_selector("#sidebar", state="visible")
        self.assertTrue(self.page.is_visible("#scrim"))
        self.page.click("#scrim", position={"x": 560, "y": 400})             # fundo escurecido fecha
        self.page.wait_for_selector("#sidebar", state="hidden")
        self.page.click("#menuBtn")                                           # escolher uma sessão também fecha
        self.page.wait_for_selector("#sidebar", state="visible")
        self.page.click(".sess-item.active .sess-open")
        self.page.wait_for_selector("#sidebar", state="hidden")
        box = self.page.locator("#main").bounding_box()
        self.assertEqual(box["x"], 0)
        self.assertLessEqual(box["width"], 600)


if __name__ == "__main__":
    unittest.main()
