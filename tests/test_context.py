import json
import tempfile
import unittest
from pathlib import Path

import agent
import context


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


def turn(user, steps, final):
    """Um turno completo: pergunta, [(chamada, resultado)...], resposta final."""
    out = [{"role": "user", "content": user}]
    for c, result in steps:
        out += [{"role": "assistant", "content": "", "tool_calls": [c]}, {"role": "tool", "tool_name": c["function"]["name"], "content": result}]
    return out + ([{"role": "assistant", "content": final}] if final else [])


class OutcomeTests(unittest.TestCase):
    def test_outcome_and_label(self):
        self.assertEqual(context.action_outcome("[exit 0]\nok"), (True, ""))
        self.assertEqual(context.action_outcome("escrito 10 caracteres"), (True, ""))
        self.assertEqual(context.action_outcome("Erro: arquivo não encontrado: a.txt\nmais"), (False, "arquivo não encontrado: a.txt"))
        ok, detail = context.action_outcome("[exit 1]\nIn file included from x.cpp:1:\nx.cpp:3:10: fatal error: X11/Xlib.h: No such file\ncompilation terminated.")
        self.assertFalse(ok)
        self.assertEqual(detail, "exit 1: x.cpp:3:10: fatal error: X11/Xlib.h: No such file")
        self.assertEqual(context.action_label(call("run_command", command="g++ -o x " + "y" * 100)), "run_command g++ -o x " + "y" * 61 + "…")
        self.assertEqual(context.action_label(call("list_dir")), "list_dir")


class CompactHistoryTests(unittest.TestCase):
    def test_old_turns_become_qa_with_an_action_summary_and_current_turn_is_untouched(self):
        history = (turn("crie um programa", [(call("write_file", path="a.cpp", content="x" * 5000), "5000 caracteres escritos em a.cpp"),
                                             (call("run_command", command="g++ a.cpp"), "[exit 1]\na.cpp:1: error: boom")], "Falhou ao compilar.")
                   + turn("e agora?", [(call("list_dir", path="."), "a.cpp\n")], "Só tem o a.cpp.")
                   + [{"role": "user", "content": "PEDIDO ATUAL"}])
        out = context.compact_history(history)
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "user", "assistant", "user"])
        self.assertNotIn("x" * 100, json.dumps(out))                                    # o conteúdo do arquivo e as saídas sumiram
        self.assertEqual(out[1]["content"], "Falhou ao compilar.\n\n[Ações executadas nesta resposta: write_file a.cpp ✓ · run_command g++ a.cpp ✗ (exit 1: a.cpp:1: error: boom)]")
        self.assertIn("list_dir . ✓", out[3]["content"])
        self.assertEqual(out[4], {"role": "user", "content": "PEDIDO ATUAL"})
        self.assertEqual(len(history), 11)                                              # a entrada não é alterada

    def test_nothing_to_compact_and_interrupted_turns(self):
        simple = [{"role": "user", "content": "oi"}, {"role": "assistant", "content": "olá"}, {"role": "user", "content": "tchau"}]
        self.assertEqual(context.compact_history(simple), simple)
        self.assertEqual(context.compact_history([{"role": "user", "content": "oi"}]), [{"role": "user", "content": "oi"}])
        aborted = turn("faça X", [(call("run_command", command="ls"), "[exit 0]\n")], None) + [{"role": "user", "content": "esquece"}]
        out = context.compact_history(aborted)
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "user"])
        self.assertIn("turno interrompido", out[1]["content"])

    def test_current_turn_tool_messages_survive(self):
        history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "", "tool_calls": [call("list_dir")]},
                   {"role": "tool", "tool_name": "list_dir", "content": "arquivos"}]
        self.assertEqual(context.compact_history(history), history)


class StateBlockTests(unittest.TestCase):
    def test_empty_until_the_first_action(self):
        self.assertEqual(context.state_block([{"role": "system", "content": "s"}, {"role": "user", "content": "x"}], "x"), "")

    def test_lists_what_was_done_and_warns_about_repeated_failures(self):
        msgs = ([{"role": "system", "content": "s"}] + turn("compile", [(call("run_command", command="g++ a.cpp"), "[exit 1]\na.cpp:1: error: x"),
                                                                       (call("write_file", path="a.cpp", content="."), "escrito"),
                                                                       (call("run_command", command="g++ a.cpp"), "[exit 1]\na.cpp:2: error: y")], None))
        block = context.state_block(msgs, "compile")
        self.assertIn('Pedido: "compile"', block)
        self.assertIn("1. run_command g++ a.cpp → FALHOU (exit 1: a.cpp:1: error: x)", block)
        self.assertIn("2. write_file a.cpp → ok", block)
        self.assertIn("3. run_command g++ a.cpp → FALHOU (exit 1: a.cpp:2: error: y)", block)
        self.assertIn("Já falhou mais de uma vez: run_command g++ a.cpp", block)
        self.assertIn("não refaça o que já deu certo", block)

    def test_only_the_current_request_counts(self):
        msgs = [{"role": "system", "content": "s"}] + turn("antigo", [(call("list_dir"), "x")], "ok") + [{"role": "user", "content": "novo"}]
        self.assertEqual(context.state_block(msgs, "novo"), "")


class FitContextTests(unittest.TestCase):
    def big_conversation(self):
        msgs = [{"role": "system", "content": "SISTEMA"}]
        for n in range(6):
            msgs += turn(f"pedido antigo {n}", [], f"resposta antiga {n} " + "z" * 1500)
        msgs += turn("pedido ATUAL", [(call("run_command", command="a"), "[exit 0]\n" + "A" * 6000), (call("run_command", command="b"), "[exit 0]\n" + "B" * 6000)], None)
        return msgs

    def test_small_conversations_are_left_alone(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "oi"}]
        out, compacted = context.fit_context(msgs, [], 8192)
        self.assertEqual((out, compacted), (msgs, False))

    def test_big_conversations_are_shrunk_without_touching_system_or_the_current_request(self):
        msgs = self.big_conversation()
        before = json.dumps(msgs)
        out, compacted = context.fit_context(msgs, [], 4096)
        self.assertTrue(compacted)
        self.assertEqual(json.dumps(msgs), before)                                      # entrada intacta
        self.assertLessEqual(context.estimate_tokens(out, []), 4096 - context.RESERVE_TOKENS + 50)
        self.assertEqual(out[0]["content"], "SISTEMA")
        self.assertTrue(any(m.get("content", "").endswith("pedido ATUAL") for m in out))
        self.assertIn("B" * 500, out[-1]["content"])                                    # o resultado mais recente fica quase inteiro
        self.assertIn("omitidos", " ".join(m.get("content", "") for m in out))

    def test_old_turns_are_dropped_oldest_first_with_a_note(self):
        msgs = [{"role": "system", "content": "S"}]
        for n in range(8):
            msgs += turn(f"pedido {n}", [], f"resposta {n} " + "z" * 2500)
        msgs += [{"role": "user", "content": "ATUAL"}]
        out, compacted = context.fit_context(msgs, [], 4096)
        users = [m["content"] for m in out if m["role"] == "user"]
        self.assertTrue(compacted)
        self.assertEqual(users[-1], "ATUAL")
        self.assertNotIn("pedido 0", " ".join(users))                                  # o mais antigo saiu
        self.assertIn("pedido 7", " ".join(users))                                     # o mais novo ficou
        self.assertTrue(users[0].startswith("[Mensagens anteriores da conversa foram omitidas"))


class RunTurnContextTests(unittest.TestCase):
    def run_it(self, history, steps, **kw):
        it, sent, events = iter(steps), [], []

        def stream(msgs, tools):
            sent.append([dict(m) for m in msgs])
            return iter([next(it)])
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn(history, stream, events.append, lambda n, a: (True, "", None), Path(d), **kw)
        return sent, events

    def test_current_request_is_marked_and_old_turns_are_compacted(self):
        history = turn("antes", [(call("list_dir"), "x" * 3000)], "feito") + [{"role": "user", "content": "faça isto"}]
        sent, _ = self.run_it(history, [{"message": {"content": "ok"}}])
        msgs = sent[0]
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "assistant", "user"])
        self.assertTrue(msgs[-1]["content"].startswith("### Pedido atual do usuário (responda a ESTE"))
        self.assertTrue(msgs[-1]["content"].endswith("faça isto"))
        self.assertNotIn("x" * 100, json.dumps(msgs))
        self.assertIn("Ações executadas nesta resposta: list_dir", msgs[2]["content"])
        self.assertIn("Como ler a conversa", msgs[0]["content"])

    def test_first_message_has_no_marker(self):
        sent, _ = self.run_it([{"role": "user", "content": "oi"}], [{"message": {"content": "olá"}}])
        self.assertEqual(sent[0][-1]["content"], "oi")

    def test_state_block_appears_from_the_second_step_and_reports_failures(self):
        steps = [{"message": {"tool_calls": [call("run_command", command="g++ a.cpp")]}}, {"message": {"content": "pronto"}}]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "x").write_text("")
            sent, _ = self.run_it([{"role": "user", "content": "compile"}], steps)
        self.assertNotIn("estado do pedido atual.", json.dumps(sent[0], ensure_ascii=False))
        self.assertEqual(sent[0][0], sent[1][0])                                   # prompt de sistema idêntico (P1)
        last = sent[1][-1]
        self.assertEqual(last["role"], "tool")
        self.assertTrue(last["content"].startswith("[Resultado da ferramenta run_command que VOCÊ"))   # autoria primeiro
        self.assertIn("\n\n" + context.STATE_HEAD + '\nPedido: "compile"', last["content"])
        self.assertIn("1. run_command g++ a.cpp → FALHOU", last["content"])
        self.assertEqual([m["role"] for m in sent[1]], ["system", "user", "assistant", "tool"])   # nenhuma mensagem nova

    def test_images_found_in_an_old_turn_can_still_be_shown(self):
        history = (turn("busque", [(call("search_images", query="gato"), "1. [web] Gato\nhttps://cdn.org/gato.jpg")], "achei") +
                   [{"role": "user", "content": "mostre a primeira"}])
        steps = [{"message": {"tool_calls": [call("show_image", url="https://cdn.org/gato.jpg")]}}, {"message": {"content": "pronto"}}]
        from unittest import mock
        import web
        web._image_cache.clear()
        with mock.patch.object(web, "_request", return_value=("image/png", "utf-8", b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00\x00\x00\x10\x00\x00\x00\x10" + b"\x08\x02\x00\x00\x00")):
            sent, events = self.run_it(history, steps)
        tool_results = [e["message"]["content"] for e in events if e["type"] == "message" and e["message"]["role"] == "tool"]
        self.assertIn("16x16", tool_results[0])                                          # não foi recusada como URL desconhecida

    def test_usage_event_reports_the_estimate_and_compaction(self):
        history = turn("a", [], "r" * 20000) + [{"role": "user", "content": "b"}]
        _, events = self.run_it(history, [{"message": {"content": "ok"}}], num_ctx=4096)
        usage = [e for e in events if e["type"] == "usage"]
        self.assertEqual(len(usage), 1)
        self.assertTrue(usage[0]["compacted"])
        self.assertEqual(usage[0]["num_ctx"], 4096)
        self.assertLess(usage[0]["tokens"], 4096)

    def test_events_history_is_not_changed_by_compaction(self):
        history = turn("a", [(call("list_dir"), "r" * 100)], "ok") + [{"role": "user", "content": "b"}]
        copy = json.loads(json.dumps(history))
        self.run_it(history, [{"message": {"content": "ok"}}])
        self.assertEqual(history, copy)


if __name__ == "__main__":
    unittest.main()


class AttributionTests(unittest.TestCase):
    def test_tool_results_get_an_authorship_line_in_a_copy_only(self):
        msgs = turn("x", [(call("run_command", command="g++ a.cpp -o a"), "[exit 1]\nerro"), (call("list_dir"), "a.cpp")], "fim")
        before = json.dumps(msgs)
        out = context.attribute_tool_results(msgs)
        self.assertEqual(json.dumps(msgs), before)                       # entrada intacta
        tools = [m["content"] for m in out if m["role"] == "tool"]
        self.assertEqual(tools[0], "[Resultado da ferramenta run_command que VOCÊ (o assistente) executou: g++ a.cpp -o a]\n[exit 1]\nerro")
        self.assertEqual(tools[1], "[Resultado da ferramenta list_dir que VOCÊ (o assistente) executou]\na.cpp")
        self.assertEqual([m for m in out if m["role"] != "tool"], [m for m in msgs if m["role"] != "tool"])

    def test_turns_without_tools_are_untouched_and_pure_result_still_classifies(self):
        plain = turn("oi", [], "olá")
        self.assertEqual(context.attribute_tool_results(plain), plain)
        out = context.attribute_tool_results(turn("x", [(call("run_command", command="false"), "[exit 1]\nboom")], ""))
        self.assertEqual(context.action_outcome(out[-1]["content"].split("\n", 1)[1]), (False, "exit 1: boom"))

    def test_synthetic_calls_are_not_attributed(self):
        msgs = turn("x", [(call("system_note"), "Lembrete do sistema: ...")], "")
        self.assertEqual(context.attribute_tool_results(msgs), msgs)

    def test_run_turn_sends_attributed_results_but_emits_pure_ones(self):
        steps = [{"message": {"tool_calls": [call("run_command", command="false")]}}, {"message": {"content": "ok"}}]
        sent, events = [], []
        it = iter(steps)

        def stream(msgs, tools):
            sent.append([dict(m) for m in msgs])
            return iter([next(it)])
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn([{"role": "user", "content": "x"}], stream, events.append, lambda n, a: (True, "", None), Path(d))
        sent_tool = [m for m in sent[1] if m["role"] == "tool"][0]["content"]
        self.assertTrue(sent_tool.startswith("[Resultado da ferramenta run_command que VOCÊ (o assistente) executou: false]\n[exit 1]"))
        emitted = [e["message"] for e in events if e["type"] == "message" and e["message"]["role"] == "tool"][0]["content"]
        self.assertTrue(emitted.startswith("[exit 1]"))
        self.assertIn("VOCÊ", agent.DEFAULT_SYSTEM_PROMPT)


class SyntheticActionsTests(unittest.TestCase):
    def test_system_note_and_check_images_are_invisible_in_summaries_and_state(self):
        steps = [(call("run_command", command="false"), "[exit 1]\nboom"),
                 (call("check_images", urls=["u"]), "Erro: estas imagens não carregam"),
                 (call("system_note"), agent.GIVE_BACK_NUDGE)]
        hist = turn("a", steps, "fim") + turn("b", steps, "")[:1]
        compact = context.compact_history(hist)
        text = json.dumps(compact, ensure_ascii=False)
        self.assertIn("run_command false ✗", text)
        self.assertNotIn("system_note", text)
        self.assertNotIn("check_images", text)
        state = context.state_block(turn("b", steps, ""))
        self.assertIn("1. run_command false", state)
        self.assertNotIn("system_note", state)
        self.assertNotIn("check_images", state)
        self.assertEqual(len(context._collect_actions(turn("b", steps, ""))), 1)


BASH_BACK = "Rode isto:\n```bash\ng++ a.cpp -o a\n```"


class GiveBackNudgeTests(unittest.TestCase):
    def run_it(self, history, replies):
        it, sent, events = iter(replies), [], []

        def stream(msgs, tools):
            sent.append([dict(m) for m in msgs])
            return iter([next(it)])
        with tempfile.TemporaryDirectory() as d:
            agent.run_turn(history, stream, events.append, lambda n, a: (True, "", None), Path(d))
        return sent, [e["message"] for e in events if e["type"] == "message"]

    FAIL = {"message": {"tool_calls": [call("run_command", command="exit 3")]}}

    def test_heuristic(self):
        for yes in (BASH_BACK, "```sh\nls\n```", "```\nsudo apt install x\n```", "```\n$ ls\n```", "Tente rodar de novo", "Execute o comando abaixo",
                    "Digite no terminal: ls", "você pode rodar isso"):
            self.assertTrue(agent.gives_work_back(yes), yes)
        for no in ("Pronto, compilei.", "```python\nprint(1)\n```", "```\nolá mundo\n```", "```cpp\nint main(){}\n```"):
            self.assertFalse(agent.gives_work_back(no), no)

    def test_nudges_once_after_a_failure_and_continues(self):
        sent, msgs = self.run_it([{"role": "user", "content": "compile"}],
                                 [self.FAIL, {"message": {"content": BASH_BACK}}, {"message": {"content": BASH_BACK}}])
        roles = [(m["role"], (m.get("tool_calls") or [{}])[0].get("function", {}).get("name") or m.get("tool_name")) for m in msgs]
        self.assertEqual([r for r in roles if r[1] == "system_note"], [("assistant", "system_note"), ("tool", "system_note")])
        self.assertEqual(len(sent), 3)                                   # só 1 empurrão: a 3ª resposta encerra
        self.assertTrue(msgs[-2]["content"].startswith("Lembrete do sistema:") or msgs[-3]["content"].startswith("Lembrete do sistema:"))
        self.assertEqual(msgs[-1]["content"], BASH_BACK)

    def test_no_nudge_without_a_failure(self):
        ok = {"message": {"tool_calls": [call("run_command", command="true")]}}
        sent, msgs = self.run_it([{"role": "user", "content": "x"}], [ok, {"message": {"content": BASH_BACK}}])
        self.assertEqual(len(sent), 2)
        self.assertNotIn("system_note", json.dumps(msgs))

    def test_failure_already_fixed_does_not_count(self):
        ok = {"message": {"tool_calls": [call("run_command", command="true")]}}
        usage = "Pronto, compilei. Para abrir:\n```bash\n./programa\n```"          # ensina a usar depois de corrigir: legítimo
        sent, msgs = self.run_it([{"role": "user", "content": "x"}], [self.FAIL, ok, {"message": {"content": usage}}])
        self.assertEqual(len(sent), 3)
        self.assertNotIn("system_note", json.dumps(msgs))

    def test_failure_in_a_previous_request_does_not_count(self):
        hist = turn("antes", [(call("run_command", command="false"), "[exit 1]\nx")], "feito") + [{"role": "user", "content": "e agora?"}]
        sent, _ = self.run_it(hist, [{"message": {"content": BASH_BACK}}])
        self.assertEqual(len(sent), 1)

    def test_no_nudge_when_the_answer_does_not_give_work_back(self):
        sent, msgs = self.run_it([{"role": "user", "content": "x"}], [self.FAIL, {"message": {"content": "Não consegui, o arquivo não existe."}}])
        self.assertEqual(len(sent), 2)
        self.assertNotIn("system_note", json.dumps(msgs))
