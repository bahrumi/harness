"""E10. Robustez do loop: prompt estável (P1), anúncio sem ação (P2), resposta final garantida (P3), repetição (P4),
tool call malformada (P5) e raciocínio devolvido entre passos (P6)."""
import datetime
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import context
import server


def call(name, **args):
    return {"message": {"tool_calls": [{"function": {"name": name, "arguments": args}}]}}


def text(t, thinking=None):
    m = {"content": t}
    if thinking:
        m["thinking"] = thinking
    return {"message": m}


class FormatError:
    """Item de roteiro: o stream levanta o erro do parser de tool calls do Ollama."""


def run(script, user="faça a tarefa", history=None, tools=None, ws=None, **kw):
    """Roda um pedido com o modelo roteirizado. Cada item: chunk (dict), lista de chunks, FormatError ou função
    (mensagens, tools) -> chunk. O roteiro esgotado responde "fim". Devolve (mensagens emitidas, chamadas, eventos);
    cada chamada é (cópia das mensagens enviadas, nomes das tools oferecidas)."""
    it, sent, events = iter(script), [], []

    def stream(msgs, offer):
        sent.append((json.loads(json.dumps(msgs)), [t["function"]["name"] for t in offer]))
        item = next(it, text("fim"))
        if item is FormatError:
            raise agent.ToolFormatError("XML syntax error on line 3: element <parameter> closed by </function>")
        if callable(item):
            item = item(msgs, offer)
        return iter(item if isinstance(item, list) else [item])

    def go(d):
        agent.run_turn((history or []) + [{"role": "user", "content": user}], stream, events.append,
                       lambda n, a: (True, "", None), Path(d), tools=tools if tools is not None else agent.available_tools(False), **kw)
    if ws is not None:
        go(ws)
    else:
        with tempfile.TemporaryDirectory() as d:
            go(d)
    return [e["message"] for e in events if e["type"] == "message"], sent, events


def notes(msgs, name="system_note"):
    return [m["content"] for m in msgs if m.get("role") == "tool" and m.get("tool_name") == name]


class StablePromptTests(unittest.TestCase):
    """P1: prompt de sistema idêntico em todos os passos; o estado vai no fim do último resultado de tool."""

    def test_system_message_is_identical_in_every_step(self):
        script = [call("list_dir"), call("run_command", command="false"), call("list_dir", depth=2), text("pronto")]
        msgs, sent, _ = run(script)
        self.assertEqual(len(sent), 4)
        self.assertEqual(len({json.dumps(s[0][0], ensure_ascii=False) for s in sent}), 1)
        for s, _ in sent:
            self.assertEqual([m["role"] for m in s].count("user"), 1)            # nenhuma mensagem user sintética
        last = sent[-1][0][-1]
        self.assertEqual(last["role"], "tool")
        self.assertTrue(last["content"].startswith("[Resultado da ferramenta list_dir que VOCÊ (o assistente) executou"))
        self.assertIn(context.STATE_HEAD, last["content"])
        self.assertIn("2. run_command false → FALHOU", last["content"])
        earlier = [m["content"] for m in sent[-1][0] if m["role"] == "tool"][:-1]
        self.assertFalse(any(context.STATE_HEAD in c for c in earlier))       # só no ÚLTIMO resultado
        self.assertFalse(any(context.STATE_HEAD in m["content"] for m in msgs if m["role"] == "tool"))   # histórico puro

    def test_prompt_has_the_date_but_not_the_time(self):
        now = datetime.datetime(2026, 10, 13, 15, 42, tzinfo=datetime.timezone(datetime.timedelta(hours=-3)))
        prompt = agent.system_prompt(Path("/w"), now=now)
        self.assertIn("Data de hoje: terça-feira, 13 de outubro de 2026 (fuso UTC-03:00)", prompt)
        self.assertNotIn("15:42", prompt)
        later = now + datetime.timedelta(hours=5)
        self.assertEqual(prompt, agent.system_prompt(Path("/w"), now=later))     # mesmo dia: o mesmo prompt

    def test_time_question_gets_the_time_in_the_request(self):
        _, sent, _ = run([text("São 15h.")], user="que horas são?")
        self.assertIn("[Aviso do sistema, não escrito pelo usuário: Data e hora atuais:", sent[0][0][-1]["content"])
        _, sent, _ = run([text("oi")], user="oi")
        self.assertEqual(sent[0][0][-1]["content"], "oi")

    def test_with_state_and_echo_of_the_new_note(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "x"},
                {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "list_dir", "arguments": {}}}]},
                {"role": "tool", "content": "a.txt"}]
        block = context.state_block(msgs, "x")
        out = context.with_state(msgs, block)
        self.assertEqual(out[3]["content"], "a.txt\n\n" + block)
        self.assertEqual(msgs[3]["content"], "a.txt")                            # a entrada não muda
        self.assertEqual(context.with_state(msgs[:2], block), msgs[:2])          # sem resultado de tool: nada
        self.assertEqual(context.strip_echo(block + "\n\nPronto, listei."), "Pronto, listei.")


class IntentTests(unittest.TestCase):
    """P2: anúncio sem ação e pedido de permissão para continuar."""

    ANNOUNCE_YES = ["Vou verificar o arquivo.", "Agora vou compilar:", "Deixe-me abrir a página para confirmar.",
                    "Certo, vou rodar os testes.", "Encontrei o erro. Vou corrigir agora.", "Vou pesquisar isso. Um momento.",
                    "Vamos ver o que tem na pasta:", "Preciso ler o arquivo antes.", "Ok, agora vou instalar o pacote.",
                    "Primeiro, vou listar os arquivos.", "Let me check the file."]
    ANNOUNCE_NO = ["Pronto! O arquivo foi criado.", "Se quiser, posso verificar outros arquivos.", "Posso ajudar em algo mais?",
                   "Qualquer dúvida, é só chamar.", "Vou ficar por aqui.", "O comando instalou tudo. Rode com ./a.",
                   "Não vou instalar nada sem a sua confirmação.", "Olá! Vou te ajudar com isso. O que você precisa?",
                   "Vou verificar:\n```bash\nls\n```", "Compilei e rodei: tudo certo. " * 20 + "Vou verificar de novo.",
                   "", "Vou mostrar ![x](https://x.org/a.png)"]
    CONTINUE_YES = ["Quer que eu continue?", "Posso prosseguir com a instalação?", "Deseja que eu instale o pacote?",
                    "Devo continuar?", "Fiz a primeira parte. Quer que eu siga com o resto?", "Gostaria que eu rodasse os testes?",
                    "Continuo?", "Do you want me to proceed?"]
    CONTINUE_NO = ["Posso ajudar em algo mais?", "Se quiser, posso continuar?", "Quer que eu explique melhor?",
                   "Ficou claro?", "Se quiser que eu instale, é só pedir.", "Pronto. Caso queira, posso testar também?",
                   "Posso ajudar a testar mais alguma coisa?", "Quer saber mais sobre isso?"]

    def test_heuristics(self):
        for t in self.ANNOUNCE_YES:
            self.assertTrue(agent.announces_action(t), t)
        for t in self.ANNOUNCE_NO:
            self.assertFalse(agent.announces_action(t), t)
        for t in self.CONTINUE_YES:
            self.assertTrue(agent.asks_to_continue(t), t)
        for t in self.CONTINUE_NO + self.ANNOUNCE_YES:
            self.assertFalse(agent.asks_to_continue(t), t)

    def test_announce_without_action_gets_a_hidden_note_then_continues(self):
        msgs, sent, _ = run([text("Vou verificar o arquivo."), call("list_dir"), text("A pasta está vazia.")])
        self.assertEqual(len(sent), 3)
        self.assertEqual(notes(msgs), [agent.ANNOUNCE_NUDGE])
        note_call = [m for m in msgs if m.get("tool_calls") and m["tool_calls"][0]["function"]["name"] == "system_note"][0]
        self.assertEqual(note_call["tool_calls"][0]["function"]["arguments"], {"replace": True})   # a próxima resposta troca o anúncio
        self.assertTrue(sent[1][0][-1]["content"].startswith(agent.ANNOUNCE_NUDGE))
        self.assertEqual(msgs[-1]["content"], "A pasta está vazia.")
        compact = context.compact_history([{"role": "user", "content": "x"}, *msgs, {"role": "user", "content": "y"}])
        self.assertEqual([m["content"].split("\n")[0] for m in compact if m["role"] == "assistant"], ["A pasta está vazia."])

    def test_asking_to_continue_gets_the_other_note(self):
        msgs, sent, _ = run([call("list_dir"), text("Listei. Quer que eu continue?"), text("Terminei: são 0 arquivos.")])
        self.assertEqual(notes(msgs), [agent.CONTINUE_NUDGE])
        self.assertEqual(msgs[-1]["content"], "Terminei: são 0 arquivos.")

    def test_at_most_two_intent_notes_per_request(self):
        msgs, sent, _ = run([text("Vou verificar.")] * 5)
        self.assertEqual(len(sent), 3)
        self.assertEqual(len(notes(msgs)), agent.MAX_INTENT_NUDGES)
        self.assertEqual(msgs[-1]["content"], "Vou verificar.")

    def test_polite_closing_ends_the_request(self):
        msgs, sent, _ = run([call("list_dir"), text("Pronto, a pasta está vazia. Se quiser, posso criar um arquivo.")])
        self.assertEqual(len(sent), 2)
        self.assertEqual(notes(msgs), [])

    def test_give_back_also_after_a_successful_action(self):
        for t in ("Instalei a lib. Agora você precisa rodar o make no seu terminal.", "Rode você mesmo o comando de build."):
            self.assertTrue(agent.hands_work_off(t), t)
        for t in ("Pronto, compilei. Para abrir: `./programa`.", "Compilei. Execute o comando abaixo para abrir:"):
            self.assertFalse(agent.hands_work_off(t), t)
        msgs, sent, _ = run([call("run_command", command="true"), text("Feito. Agora você precisa rodar o make."), text("Rodei o make: ok.")])
        self.assertEqual(notes(msgs), [agent.GIVE_BACK_NUDGE])
        msgs, sent, _ = run([text("Você precisa rodar o make.")])                # sem nenhuma ação no pedido: conversa
        self.assertEqual(len(sent), 1)


class FinalAnswerTests(unittest.TestCase):
    """P3: no limite de passos (e nos cortes do P4/P5), uma última chamada sem tools com o resumo."""

    def test_step_limit_ends_with_a_summary_answer(self):
        script = [call("list_dir", depth=i + 1) for i in range(3)] + [text("Fiz: listei a pasta. Falta: nada. Próximo: revisar.")]
        msgs, sent, events = run(script, max_steps=3)
        self.assertEqual(len(sent), 4)
        self.assertEqual(sent[-1][1], [])                                       # sem tools
        self.assertTrue(sent[-1][0][-1]["content"].startswith("Lembrete do sistema: o limite de 3 passos deste pedido acabou."))
        self.assertEqual(msgs[-1], {"role": "assistant", "content": "Fiz: listei a pasta. Falta: nada. Próximo: revisar."})
        kinds = [e["type"] for e in events]
        self.assertNotIn("error", kinds)
        self.assertEqual(events[-1], {"type": "notice", "message": "Limite de 3 passos atingido: o pedido foi encerrado."})

    def test_empty_or_tool_calling_summary_falls_back_to_a_short_text(self):
        script = [call("list_dir", depth=1), call("list_dir", depth=2), [{"message": {"thinking": "hm", "content": ""}}]]
        msgs, sent, _ = run(script, max_steps=2)
        self.assertEqual(msgs[-1]["content"], "(Limite de 2 passos atingido: o pedido foi encerrado.)")
        script = [call("list_dir", depth=1), call("list_dir", depth=2)]
        msgs, sent, _ = run(script + [call("list_dir")], max_steps=2)
        self.assertNotIn("tool_calls", msgs[-1])                               # a chamada final nunca executa nada
        self.assertEqual(len([m for m in msgs if m["role"] == "tool" and m.get("tool_name") == "list_dir"]), 2)


class RepetitionTests(unittest.TestCase):
    """P4: chamadas idênticas com o mesmo resultado e erros seguidos."""

    def test_third_identical_call_gets_a_note_and_the_fifth_ends_the_request(self):
        msgs, sent, events = run([call("list_dir")] * 5 + [text("Resumo: a pasta está vazia; nada a fazer.")])
        results = [m["content"] for m in msgs if m.get("tool_name") == "list_dir"]
        self.assertEqual(len(results), 5)
        self.assertNotIn("Nota do sistema", results[1])
        self.assertIn("você já fez esta mesma chamada 3 vezes", results[2])
        self.assertIn("5 vezes", results[4])
        self.assertEqual(len(sent), 6)
        self.assertEqual(sent[-1][1], [])
        self.assertIn("você repetiu a mesma chamada (list_dir) 5 vezes", sent[-1][0][-1]["content"])
        self.assertEqual(msgs[-1]["content"], "Resumo: a pasta está vazia; nada a fazer.")
        self.assertEqual(events[-1]["message"], "O modelo repetiu a mesma ação sem progresso: o pedido foi encerrado.")

    def test_a_different_result_or_a_write_resets_the_count(self):
        with tempfile.TemporaryDirectory() as d:
            script = [call("read_file", path="a.txt"), call("read_file", path="a.txt"),
                      call("write_file", path="a.txt", content="2"), call("read_file", path="a.txt"),
                      call("read_file", path="a.txt"), call("edit_file", path="a.txt", old="2", new="3"),
                      call("read_file", path="a.txt"), call("read_file", path="a.txt"), text("ok")]
            (Path(d) / "a.txt").write_text("1")
            msgs, sent, _ = run(script, ws=d)
        self.assertNotIn("Nota do sistema", json.dumps(msgs, ensure_ascii=False))
        self.assertEqual(msgs[-1]["content"], "ok")

    def test_six_errors_in_a_row_end_the_request(self):
        script = [call("read_file", path=f"nao{i}.txt") for i in range(6)] + [text("Não achei os arquivos; falta o caminho certo.")]
        msgs, sent, events = run(script)
        self.assertEqual(len(sent), 7)
        self.assertIn("as suas últimas 6 ações falharam seguidas", sent[-1][0][-1]["content"])
        self.assertEqual(events[-1]["message"], "6 ações seguidas falharam: o pedido foi encerrado.")
        msgs, sent, _ = run([call("read_file", path=f"nao{i}.txt") for i in range(5)] + [call("list_dir")]
                            + [call("read_file", path="x.txt")] + [text("fim de verdade")])
        self.assertEqual(msgs[-1]["content"], "fim de verdade")               # um sucesso no meio zera a sequência


class ToolFormatTests(unittest.TestCase):
    """P5: erro de formato do Ollama no meio do stream e chamadas escritas como texto."""

    def test_format_error_gets_one_retry_with_a_note(self):
        msgs, sent, events = run([FormatError, call("list_dir"), text("Pasta vazia.")])
        self.assertEqual(notes(msgs), [agent.FORMAT_NUDGE])
        self.assertEqual(msgs[-1]["content"], "Pasta vazia.")
        self.assertNotIn("error", [e["type"] for e in events])

    def test_second_format_error_ends_with_the_summary(self):
        msgs, sent, events = run([FormatError, FormatError, text("Não consegui chamar a ferramenta; tente de novo.")])
        self.assertEqual(len(sent), 3)
        self.assertEqual(sent[-1][1], [])
        self.assertEqual(msgs[-1]["content"], "Não consegui chamar a ferramenta; tente de novo.")
        self.assertEqual(events[-1]["type"], "notice")

    def test_server_stream_maps_only_parser_errors(self):
        def fake_open(lines):
            class Resp(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return lambda req, timeout: Resp(b"".join(json.dumps(x).encode() + b"\n" for x in lines))
        cases = [("XML syntax error on line 1: unexpected EOF", agent.ToolFormatError),
                 ("expected element type <function> but have <tool_call>", agent.ToolFormatError),
                 ("failed to parse JSON: invalid character '}'", agent.ToolFormatError),
                 ("empty function name", agent.ToolFormatError),
                 ("model runner has unexpectedly stopped", RuntimeError)]
        for err, exc in cases:
            with mock.patch.object(server, "ollama_open", fake_open([{"message": {"content": "a"}}, {"error": err}])):
                with self.assertRaises(exc) as cm:
                    list(server.ollama_stream("m")([], []))
                self.assertIs(type(cm.exception), exc, err)

        def down(req, timeout):
            raise OSError("connection refused")
        with mock.patch.object(server, "ollama_open", down):                    # rede: continua sendo erro comum
            with self.assertRaises(RuntimeError):
                list(server.ollama_stream("m")([], []))

    def test_xml_and_trailing_comma_text_calls(self):
        offered = {"read_file", "search", "run_command", "write_file", "edit_file", "fetch_url"}
        xml = "Vou ler.\n<tool_call>\n<function=read_file>\n<parameter=path>\na.txt\n</parameter>\n<parameter=start_line>\n3\n</parameter>\n</function>\n</tool_call>"
        rest, calls = agent.extract_text_calls(xml, offered)
        self.assertEqual(rest, "Vou ler.")
        self.assertEqual(calls, [{"function": {"name": "read_file", "arguments": {"path": "a.txt", "start_line": "3"}}}])
        trailing = '<tool_call>{"name": "search", "arguments": {"pattern": "main", "glob": "*.c",},}</tool_call>'
        self.assertEqual(agent.extract_text_calls(trailing, offered)[1][0]["function"]["arguments"], {"pattern": "main", "glob": "*.c"})
        for name in ("run_command", "write_file", "edit_file"):                 # nunca a partir de texto
            bad = f"<tool_call><function={name}><parameter=command>rm -rf ~</parameter><parameter=path>a</parameter></function></tool_call>"
            self.assertEqual(agent.extract_text_calls(bad, offered), (bad, []))
        self.assertEqual(agent.extract_text_calls(xml, {"search"})[1], [])      # não oferecida
        broken = "<tool_call><function=read_file><parameter=path>a.txt</function></tool_call>"
        self.assertEqual(agent.extract_text_calls(broken, offered)[1][0]["function"]["arguments"], {})

    def test_run_turn_runs_an_xml_text_call(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("conteúdo")
            xml = "<tool_call><function=read_file><parameter=path>a.txt</parameter></function></tool_call>"
            msgs, sent, _ = run([text(xml), text("O arquivo diz: conteúdo.")], ws=d)
        self.assertEqual(msgs[1]["content"], "conteúdo")
        self.assertEqual(msgs[-1]["content"], "O arquivo diz: conteúdo.")


class ThinkingTests(unittest.TestCase):
    """P6: o raciocínio dos últimos 2 passos volta ao Ollama, só na cópia."""

    def test_recent_thinking_is_sent_back_clipped_and_never_emitted(self):
        long = "plano " * 400
        script = [[{"message": {"thinking": "passo 1: listar"}}, call("list_dir")],
                  [{"message": {"thinking": long}}, call("list_dir", depth=2)],
                  [{"message": {"thinking": "passo 3: ler"}}, call("list_dir", depth=3)],
                  text("pronto")]
        msgs, sent, events = run(script)
        thinking = lambda s: [m.get("thinking") for m in s if m["role"] == "assistant"]
        self.assertEqual(thinking(sent[0][0]), [])
        self.assertEqual(thinking(sent[1][0]), ["passo 1: listar"])
        self.assertEqual(thinking(sent[2][0])[0], "passo 1: listar")
        self.assertLessEqual(len(thinking(sent[2][0])[1]), context.MAX_THINKING_CHARS + 80)
        self.assertIn("omitidos", thinking(sent[2][0])[1])
        self.assertEqual(thinking(sent[3][0])[0], None)                       # só os 2 últimos passos
        self.assertEqual(thinking(sent[3][0])[2], "passo 3: ler")
        for m in msgs:
            self.assertNotIn("thinking", m)                                     # nada vai para o histórico nem para a UI
        reasoning = "".join(e.get("reasoning", "") for e in events if e["type"] == "delta")
        self.assertEqual(reasoning, "passo 1: listar" + long + "passo 3: ler")  # o mesmo de antes, nada novo

    def test_thinking_counts_and_is_dropped_before_older_turns(self):
        base = [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}]
        a = {"role": "assistant", "content": "", "thinking": "t" * 3000}
        self.assertGreater(context.estimate_tokens(base + [a], []), context.estimate_tokens(base + [{**a, "thinking": ""}], []) + 900)
        old = [{"role": "user", "content": "antigo"}, {"role": "assistant", "content": "resposta antiga"}]
        msgs = [base[0], *old, base[1], a, {"role": "tool", "content": "r" * 100}]
        out, compacted = context.fit_context(msgs, [], context.RESERVE_TOKENS + 600)
        self.assertTrue(compacted)
        self.assertNotIn("thinking", out[4])
        self.assertEqual(out[1]["content"], "antigo")                           # a conversa antiga ficou
        self.assertIn("thinking", msgs[4])                                      # o original não muda

    def test_thinking_from_the_browser_history_is_not_forwarded(self):
        hist = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b", "thinking": "velho"}]
        _, sent, _ = run([text("ok")], history=hist)
        self.assertFalse(any("thinking" in m for m in sent[0][0]))


class LoopBoundTests(unittest.TestCase):
    """Os empurrões não formam loop: todo pedido termina em até max_steps + 1 chamadas, com uma resposta."""

    def test_adversarial_models_always_terminate(self):
        max_steps = 8
        models = {
            "sempre vazio": lambda m, t: text(""),
            "sempre anuncia": lambda m, t: text("Vou verificar o arquivo."),
            "sempre pede permissão": lambda m, t: text("Quer que eu continue?"),
            "sempre a mesma tool": lambda m, t: call("list_dir") if t else text("resumo"),
            "sempre erro": lambda m, t: call("read_file", path="nao.txt") if t else text("resumo"),
            "sempre malformado": FormatError,
            "devolve comando": lambda m, t: call("run_command", command="false") if len(m) % 4 else text("Rode:\n```bash\nmake\n```"),
            "tool diferente sempre": lambda m, t: call("list_dir", depth=len(m)) if t else text("resumo"),
            "alterna anúncio e tool": lambda m, t: (call("list_dir", depth=len(m)) if len(m) % 3 else text("Agora vou compilar:")) if t else text(""),
        }
        for label, model in models.items():
            script = [model] * 100
            msgs, sent, events = run(script, max_steps=max_steps)
            self.assertLessEqual(len(sent), max_steps + 1, label)
            self.assertFalse([e for e in events if e["type"] == "error"], label)
            if len(sent) == max_steps + 1:
                self.assertEqual(sent[-1][1], [], label)                         # a chamada a mais é sempre sem tools
            final = msgs[-1]
            self.assertEqual(final["role"], "assistant", label)
            self.assertNotIn("tool_calls", final, label)
            if label != "sempre vazio":
                self.assertTrue(final["content"].strip(), label)


if __name__ == "__main__":
    unittest.main()
