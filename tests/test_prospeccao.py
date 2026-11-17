"""E14. Prospecção: planilha de leads (validação, deduplicação, CSV), tools, trava da 'fonte', prompt e servidor."""
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import prospeccao
from settings import Settings
from tests.test_loop import call, run, text

BASE = {"nome": "Colégio Exemplo", "tipo": "escola", "cidade": "Matão", "uf": "sp", "oferta": "curso",
        "oportunidade": "Extracurricular de jogos 2027", "evidencia": "Tem robótica no contraturno, não tem jogos",
        "fonte": "https://colegioexemplo.com.br/contato", "site": "colegioexemplo.com.br",
        "email": "Secretaria@ColegioExemplo.com.br", "telefone": "(16) 3384-0000", "publico": "infantil, adolescente"}


class LeadsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.leads = prospeccao.Leads(Path(self.tmp.name) / "prospeccao")

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_creates_csv_with_clean_fields(self):
        out = self.leads.save(BASE, today="2026-11-17")
        self.assertTrue(out.startswith("Lead salvo: L0001 · Colégio Exemplo"), out)
        raw = self.leads.path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))                       # BOM: o Excel abre em UTF-8
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(list(rows[0]), list(prospeccao.COLUMNS))
        r = rows[0]
        self.assertEqual((r["id"], r["encontrado_em"], r["etapa"], r["alcance"], r["uf"]), ("L0001", "2026-11-17", "lead", "presencial", "SP"))
        self.assertEqual(r["email"], "secretaria@colegioexemplo.com.br")
        self.assertEqual(r["telefone"], "(16) 3384-0000")
        self.assertEqual(r["site"], "https://colegioexemplo.com.br")
        self.assertEqual(r["publico"], "infantil, adolescente")

    def test_required_and_enums(self):
        with self.assertRaisesRegex(prospeccao.LeadError, "faltam campos obrigatórios: fonte"):
            self.leads.save({**BASE, "fonte": ""})
        with self.assertRaisesRegex(prospeccao.LeadError, "tipo inválido"):
            self.leads.save({**BASE, "tipo": "padaria"})
        with self.assertRaisesRegex(prospeccao.LeadError, "oferta inválida"):
            self.leads.save({**BASE, "oferta": "consultoria"})
        with self.assertRaisesRegex(prospeccao.LeadError, "email inválido"):
            self.leads.save({**BASE, "email": "não tem"})
        with self.assertRaisesRegex(prospeccao.LeadError, "telefone inválido"):
            self.leads.save({**BASE, "telefone": "123"})
        with self.assertRaisesRegex(prospeccao.LeadError, "publico inválido"):
            self.leads.save({**BASE, "publico": "idosos"})
        self.assertFalse(self.leads.path.exists())

    def test_tipo_accepts_accents_and_case(self):
        self.leads.save({**BASE, "tipo": "Estúdio", "oferta": "Game Jam", "cidade": "Online"})
        r = self.leads.read()[0]
        self.assertEqual((r["tipo"], r["oferta"], r["alcance"]), ("estudio", "game_jam", "online"))

    def test_duplicates_by_domain_email_phone_or_name(self):
        self.leads.save(BASE)
        out = self.leads.save({**BASE, "nome": "Outro nome", "email": "", "telefone": "", "site": "https://www.colegioexemplo.com.br/"})
        self.assertIn("Já existia na planilha (L0001", out)
        out = self.leads.save({**BASE, "nome": "Outro", "site": "", "email": "", "telefone": "+55 16 3384-0000"})
        self.assertIn("L0001", out)
        out = self.leads.save({**BASE, "nome": "colegio exemplo", "site": "", "email": "", "telefone": "",
                               "whatsapp": "16 99999-0000"})
        self.assertIn("Completei: whatsapp", out)
        self.assertEqual(len(self.leads.read()), 1)
        self.assertEqual(self.leads.read()[0]["whatsapp"], "(16) 99999-0000")

    def test_shared_domains_do_not_merge(self):
        self.leads.save({**BASE, "site": "https://instagram.com/a", "email": "", "telefone": ""})
        self.leads.save({**BASE, "nome": "Outra escola", "site": "https://instagram.com/b", "email": "", "telefone": ""})
        self.assertEqual([r["id"] for r in self.leads.read()], ["L0001", "L0002"])

    def test_hub_list_blocks_known_clients(self):
        self.leads.root.mkdir(parents=True)
        self.leads.hub_path.write_text("Colegio Exemplo\nSesc Bauru\n", encoding="utf-8")
        self.assertIn("Já está no HUB", self.leads.save(BASE))
        self.assertEqual(self.leads.read(), [])

    def test_formula_injection_is_neutralized(self):
        self.leads.save({**BASE, "obs": "=HYPERLINK(\"http://x\")"})
        self.assertTrue(self.leads.read()[0]["obs"].startswith("'="))

    def test_instagram_handle_becomes_url(self):
        self.leads.save({**BASE, "instagram": "@colegioexemplo"})
        self.assertEqual(self.leads.read()[0]["instagram"], "https://www.instagram.com/colegioexemplo")

    def test_search_filters_and_is_compact(self):
        self.assertEqual(self.leads.search({}), "A planilha de leads está vazia.")
        self.leads.save(BASE)
        self.leads.save({**BASE, "nome": "Usina Teste", "tipo": "empresa", "oferta": "desenvolvimento", "cidade": "Araraquara",
                         "site": "usinateste.com.br", "email": "rh@usinateste.com.br", "telefone": ""})
        out = self.leads.search({"tipo": "empresa"})
        self.assertIn("1 lead(s) (de 2 na planilha)", out)
        self.assertIn("L0002 · Usina Teste · Araraquara · empresa/desenvolvimento · lead · rh@usinateste.com.br", out)
        self.assertIn("L0001", self.leads.search({"texto": "matao"}))
        self.assertIn("Nenhum lead", self.leads.search({"cidade": "Bauru"}))

    def test_catalog_template_and_prompt(self):
        section = self.leads.prompt_section()
        self.assertIn("## Prospecção de clientes", section)
        self.assertIn("# Catálogo da Scorpion Bits", section)
        self.assertTrue(self.leads.catalog_path.exists())
        self.leads.catalog_path.write_text("x" * 5000, encoding="utf-8")
        self.assertIn("[… catálogo cortado]", self.leads.prompt_section())

    def test_csv_bytes_has_header_even_when_empty(self):
        self.assertTrue(self.leads.csv_bytes().decode("utf-8-sig").startswith("id;encontrado_em;nome;"))


class AgentToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name).resolve()
        self.leads = prospeccao.Leads(self.ws / "prospeccao")
        p = mock.patch.object(agent, "leads_store", lambda: self.leads)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(agent, "protected_paths", lambda: [self.leads.root])
        q.start()
        self.addCleanup(q.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, **kw):
        return [t["function"]["name"] for t in agent.available_tools(False, **kw)]

    def test_tools_only_when_enabled(self):
        self.assertNotIn("salvar_lead", self.names())
        self.assertIn("salvar_lead", self.names(prospect=True))
        self.assertIn("buscar_leads", self.names(prospect=True))
        with mock.patch.object(agent, "leads_store", lambda: None):
            self.assertNotIn("salvar_lead", self.names(prospect=True))
        self.assertNotIn("salvar_lead", agent.NEEDS_APPROVAL)
        self.assertNotIn("salvar_lead", agent.TEXT_CALL_TOOLS)          # nunca por tag de texto vinda de uma página

    def test_file_tools_cannot_reach_the_sheet(self):
        self.leads.save(BASE)
        self.assertIn("dado privado", agent.run_tool(self.ws, "read_file", {"path": "prospeccao/leads.csv"}))
        self.assertNotIn("prospeccao", agent.run_tool(self.ws, "list_dir", {"path": "."}))

    def test_source_must_come_from_a_search_or_a_fetched_page(self):
        tools = agent.available_tools(False, prospect=True)
        msgs, sent, _ = run([call("salvar_lead", **BASE), text("ok")], user="ache escolas", tools=tools, ws=self.ws)
        self.assertTrue(msgs[1]["content"].startswith("Erro: a 'fonte' não veio"), msgs[1]["content"])
        self.assertEqual(self.leads.read(), [])
        # o system prompt traz as regras e o catálogo
        self.assertIn("## Prospecção de clientes", sent[0][0][0]["content"])

    def test_source_from_user_message_is_accepted(self):
        tools = agent.available_tools(False, prospect=True)
        msgs, _, _ = run([call("salvar_lead", **BASE), text("ok")], user=f"salve {BASE['fonte']}", tools=tools, ws=self.ws)
        self.assertTrue(msgs[1]["content"].startswith("Lead salvo: L0001"), msgs[1]["content"])

    def test_fetched_page_is_a_valid_source(self):
        tools = agent.available_tools(True, prospect=True)
        with mock.patch.object(agent.web, "fetch_page", return_value=("Contato: secretaria", [])):
            msgs, _, _ = run([call("fetch_url", url=BASE["fonte"]), call("salvar_lead", **BASE), text("ok")],
                             user="ache escolas", tools=tools, ws=self.ws)
        self.assertTrue(msgs[3]["content"].startswith("Lead salvo"), msgs[3]["content"])

    def test_disabled_store_refuses(self):
        with mock.patch.object(agent, "leads_store", lambda: None):
            self.assertEqual(agent.run_tool(self.ws, "buscar_leads", {}), "Erro: a prospecção está desligada")


class SettingsTests(unittest.TestCase):
    def test_prospect_defaults_off_and_is_a_bool(self):
        with tempfile.TemporaryDirectory() as d:
            s = Settings(Path(d) / "settings.json")
            self.assertFalse(s.prospect)
            s.update({"prospect": True})
            self.assertTrue(s.prospect)
            self.assertTrue(json.loads((Path(d) / "settings.json").read_text())["prospect"])


class ServerTests(unittest.TestCase):
    def test_csv_download_and_protection(self):
        import server
        with tempfile.TemporaryDirectory() as d:
            leads = prospeccao.Leads(Path(d) / "prospeccao")
            leads.save(BASE)
            with mock.patch.object(server, "LEADS", leads):
                self.assertIn(leads.root, server.agent_module.protected_paths())
                h = server.Handler.__new__(server.Handler)
                sent = {}
                h._send = lambda status, body, ctype="", headers=(): sent.update(status=status, body=body, ctype=ctype, headers=dict(headers))
                h._leads_csv()
            self.assertEqual(sent["status"], 200)
            self.assertEqual(sent["ctype"], "text/csv; charset=utf-8")
            self.assertIn("attachment", sent["headers"]["Content-Disposition"])
            self.assertIn("Colégio Exemplo", sent["body"].decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
