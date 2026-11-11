"""Resumo automático da conversa (compactação) antes de estourar a janela de contexto.

O histórico completo continua salvo e visível na interface. O que muda é o que vai para o modelo:
um resumo de tudo até `summary["upto"]`, seguido das mensagens recentes inteiras.
"""
import json
import time

SUMMARY_SYSTEM = """You compress the history of a coding agent's session so that the agent can continue the work \
with a fresh context window. You are given the earlier part of the conversation (user requests, the agent's \
messages, the tools it called and their results). Write a dense, factual summary that lets the agent continue \
WITHOUT the original messages. Do not call tools. Do not continue the task yourself."""

SUMMARY_INSTRUCTIONS = """Write the summary now, in the language the user writes in, using these sections \
(skip a section only if it is empty):

1. **User requests**: everything the user asked for, in order, including later corrections and preferences. Quote \
important instructions verbatim.
2. **Current state**: what has been done so far and what is working.
3. **Files**: every file created, modified or important to the task, with full paths and a line on what each \
contains or what changed (include key function/class names, ports, commands).
4. **Commands and environment**: build/test/run commands that work, installed dependencies, background processes \
(with their ids), relevant environment facts.
5. **Errors and fixes**: problems found and how they were solved; anything still failing, with the exact error.
6. **Decisions**: design choices and their reasons; approaches that were tried and abandoned.
7. **Pending**: what remains to do, in order.
8. **Next step**: the exact next action the agent was about to take.

Be specific (paths, names, numbers, error messages). No preamble."""


def _short(text, limit):
    text = text or ""
    if len(text) <= limit:
        return text
    head = int(limit * 0.6)
    return text[:head] + f"\n[... {len(text) - limit} chars omitted ...]\n" + text[-(limit - head):]


def transcript(messages, tool_limit=1500, text_limit=6000):
    lines = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            imgs = f" [+{len(m['_images'])} image(s)]" if m.get("_images") else ""
            lines.append(f"### USER{imgs}\n{_short(m.get('content', ''), text_limit)}")
        elif role == "assistant":
            parts = []
            if (m.get("content") or "").strip():
                parts.append(_short(m["content"], text_limit))
            for c in m.get("tool_calls") or []:
                fn = c.get("function", {})
                args = json.dumps(fn.get("arguments", {}), ensure_ascii=False)
                parts.append(f"→ called {fn.get('name')}({_short(args, max(tool_limit, 400))})")
            if parts:
                lines.append("### AGENT\n" + "\n".join(parts))
        elif role == "tool":
            status = "ERROR" if m.get("_error") else "ok"
            lines.append(f"### RESULT of {m.get('tool_name')} ({status})\n{_short(m.get('content', ''), tool_limit)}")
    return "\n\n".join(lines)


def choose_cut(messages, start, keep_tokens, estimate):
    """Índice a partir do qual as mensagens continuam inteiras. Nunca começa num resultado de ferramenta
    (ele precisa vir logo depois da chamada). Devolve None se não houver o que resumir."""
    total = 0
    cut = len(messages)
    for i in range(len(messages) - 1, start - 1, -1):
        total += estimate(messages[i])
        if total > keep_tokens and i < len(messages) - 1:
            break
        cut = i
    while cut > start and messages[cut].get("role") == "tool":
        cut -= 1
    # mantém pelo menos a última mensagem do usuário e o que veio depois, se couber em ~metade do contexto
    if cut - start < 2:
        return None
    return cut


def build_request(messages, previous_summary, num_ctx, chars_per_token):
    """Monta as mensagens do pedido de resumo, cabendo em ~65% da janela."""
    budget_chars = int(num_ctx * 0.65 * chars_per_token)
    header = ""
    if previous_summary:
        header = "# Summary of the conversation before this part\n" + previous_summary + "\n\n"
    for tool_limit, text_limit in ((1500, 6000), (500, 2500), (200, 1000)):
        body = transcript(messages, tool_limit, text_limit)
        if len(header) + len(body) <= budget_chars:
            break
    else:
        body = "[... the oldest part of this section was cut ...]\n" + body[-(budget_chars - len(header)):]
    user = f"{header}# Conversation to summarize\n\n{body}\n\n---\n{SUMMARY_INSTRUCTIONS}"
    return [{"role": "system", "content": SUMMARY_SYSTEM}, {"role": "user", "content": user}]


def summarize(client, model, messages, previous_summary, num_ctx, chars_per_token, think_supported,
              stop_event=None, keep_alive="30m", on_progress=None):
    payload = {"model": model, "messages": build_request(messages, previous_summary, num_ctx, chars_per_token),
               "options": {"num_ctx": num_ctx, "temperature": 0.2}, "keep_alive": keep_alive}
    if think_supported:
        payload["think"] = False
    out = []
    for chunk in client.chat_stream(payload, stop_event):
        piece = (chunk.get("message") or {}).get("content")
        if piece:
            out.append(piece)
            if on_progress:
                on_progress(len("".join(out)))
    text = "".join(out).strip()
    if text.startswith("<think>") and "</think>" in text:
        text = text.split("</think>", 1)[1].strip()
    return text


def make_summary_record(text, upto, at):
    return {"text": text, "upto": upto, "at": at, "ts": time.time()}
