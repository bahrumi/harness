import json
import tempfile
import unittest
from pathlib import Path

import agent
import reviewer


def edit(find, replace, motivo="x"):
    return {"find": find, "replace": replace, "motivo": motivo}


class ApplyEditsTests(unittest.TestCase):
    def test_applies_valid_edits_in_place(self):
        text = "Nós vai fazer o teste. A casa é bonito."
        out, done = reviewer.apply_edits(text, [edit("Nós vai", "Nós vamos", "concordância"), edit("é bonito", "é bonita")])
        self.assertEqual(out, "Nós vamos fazer o teste. A casa é bonita.")
        self.assertEqual([d["motivo"] for d in done], ["concordância", "x"])

    def test_ignores_edits_it_cannot_trust(self):
        text = "Um erro aqui. Outro erro ali. `código erro` e [link erro](https://x.org/erro) e https://y.org/erro."
        bad = [edit("erro", "acerto"),                        # ambíguo (aparece várias vezes)
               edit("não existe", "x"),                       # trecho que não está no texto
               edit("código erro", "código certo"),           # dentro de código
               edit("link erro", "link certo"),               # dentro de link
               edit("https://y.org/erro", "https://z.org"),   # URL
               edit("Um erro", "Um [link](https://evil.example)"),   # injeta link
               edit("Outro erro", "Outro 错误"),               # injeta caractere chinês
               edit("aqui", "aqui " + "muito " * 30),         # troca desproporcional
               edit("", "x"), edit("ali", "ali"), {"find": 1, "replace": 2}, "texto", None]
        out, done = reviewer.apply_edits(text, bad)
        self.assertEqual((out, done), (text, []))

    def test_overlapping_edits_keep_only_the_first(self):
        out, done = reviewer.apply_edits("a casa bonito demais", [edit("casa bonito", "casa bonita"), edit("bonito demais", "bela demais")])
        self.assertEqual(out, "a casa bonita demais")
        self.assertEqual(len(done), 1)

    def test_garbage_input_is_harmless(self):
        for garbage in (None, "x", 5, {"find": "a"}, [[]]):
            self.assertEqual(reviewer.apply_edits("texto", garbage), ("texto", []))


class ReviewTextTests(unittest.TestCase):
    def fake_chat(self, edits, calls=None):
        def chat(messages, schema):
            if calls is not None:
                calls.append(messages)
            return json.dumps({"edits": edits})
        return chat

    def test_review_sends_only_the_text_without_context_and_with_the_schema(self):
        calls = []
        out, done = reviewer.review_text(self.fake_chat([edit("Eles vai", "Eles vão")], calls), "Eles vai chegar amanhã sem falta.")
        self.assertEqual(out, "Eles vão chegar amanhã sem falta.")
        self.assertEqual(len(calls), 1)
        self.assertEqual([m["role"] for m in calls[0]], ["system", "user"])
        self.assertIn("Eles vai chegar", calls[0][1]["content"])

    def test_code_blocks_are_never_sent_or_changed(self):
        calls = []
        text = "Veja o exemplo abaixo, tá bom assim?\n\n```python\nprint('Eles vai')\n```\n\nEles vai usar isso depois."
        out, _ = reviewer.review_text(self.fake_chat([edit("Eles vai", "Eles vão")], calls), text)
        self.assertIn("print('Eles vai')", out)                      # código intacto
        self.assertTrue(all("print(" not in m[1]["content"] for m in calls))
        self.assertEqual(out.count("Eles vão"), 1)                   # o trecho de fora do código foi corrigido

    def test_model_failure_or_garbage_json_leaves_the_text_alone(self):
        text = "Este é um texto razoavelmente longo para revisar."
        def boom(messages, schema):
            raise OSError("ollama fora do ar")
        self.assertEqual(reviewer.review_text(boom, text), (text, []))
        self.assertEqual(reviewer.review_text(lambda m, s: "isto não é json", text), (text, []))
        self.assertEqual(reviewer.review_text(lambda m, s: '{"edits": "nada"}', text), (text, []))

    def test_long_text_is_reviewed_in_pieces_up_to_a_limit(self):
        calls = []
        text = "\n\n".join(["parágrafo longo " * 120] * 8)           # ~15 mil caracteres
        reviewer.review_text(self.fake_chat([], calls), text)
        self.assertGreater(len(calls), 1)
        self.assertLessEqual(len(calls), reviewer.MAX_PIECES)


class RunTurnReviewTests(unittest.TestCase):
    def run_turn(self, replies, reviewer_fn):
        it, sent, events = iter(replies), [], []

        def stream(msgs, tools):
            sent.append(msgs)
            return iter([next(it)])
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": "x"}], stream, events.append, lambda n, a: (True, "", None), Path(d),
                           reviewer=reviewer_fn)
        return [e for e in events if e["type"] != "usage"]   # o evento de uso do contexto tem testes próprios

    def test_final_reply_is_revised_and_the_history_keeps_the_revised_text(self):
        seen = []
        def fn(text):
            seen.append(text)
            return text.replace("Nós vai", "Nós vamos"), [edit("Nós vai", "Nós vamos")]
        ev = self.run_turn([{"message": {"content": "Nós vai fazer isso agora mesmo, pode confiar."}}], fn)
        kinds = [e["type"] for e in ev]
        self.assertEqual(kinds, ["delta", "status", "review", "message"])
        self.assertEqual(ev[-1]["message"]["content"], "Nós vamos fazer isso agora mesmo, pode confiar.")
        self.assertEqual(ev[2]["edits"][0]["replace"], "Nós vamos")

    def test_unchanged_short_and_tool_call_replies_are_not_reviewed(self):
        calls = []
        def fn(text):
            calls.append(text)
            return text, []
        ev = self.run_turn([{"message": {"content": "Tudo certo com este texto, nada a corrigir aqui."}}], fn)
        self.assertEqual([e["type"] for e in ev], ["delta", "status", "message"])      # revisou, não achou nada: sem evento review
        self.run_turn([{"message": {"content": "ok"}}], fn)                            # curta demais
        self.run_turn([{"message": {"content": "Vou listar os arquivos agora mesmo para você ver.",
                                    "tool_calls": [{"function": {"name": "list_dir", "arguments": {}}}]}},
                       {"message": {"content": "Pronto, listei tudo o que havia na pasta."}}], fn)
        self.assertEqual(len(calls), 2)                                                # só as duas respostas finais longas

    def test_reviewer_crash_does_not_break_the_turn(self):
        def fn(text):
            raise RuntimeError("falhou")
        ev = self.run_turn([{"message": {"content": "Uma resposta longa o bastante para passar pelo revisor."}}], fn)
        self.assertEqual(ev[-1]["message"]["content"], "Uma resposta longa o bastante para passar pelo revisor.")

    def test_no_reviewer_means_no_extra_events(self):
        ev = self.run_turn([{"message": {"content": "Uma resposta longa o bastante para passar pelo revisor."}}], None)
        self.assertEqual([e["type"] for e in ev], ["delta", "message"])


if __name__ == "__main__":
    unittest.main()
