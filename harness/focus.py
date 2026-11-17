"""Manter o modelo no objetivo durante um pedido longo.

O loop do agente chama `Progress.record(...)` depois de cada ferramenta e `Progress.reminder(...)` antes de cada
passo. Quando o modelo parece perdido, o lembrete vira uma mensagem "[harness] ..." no histórico, com o pedido do
usuário e o que falta. Os sinais:

- erros seguidos: várias ferramentas falharam em sequência -> parar e mudar de abordagem;
- passos sem progresso: muitas leituras/buscas sem alterar nada nem concluir tarefas -> reler o objetivo e agir
  (ou responder, se o pedido era só uma pergunta);
- poucos passos restantes -> priorizar terminar e resumir;
- código alterado e nada rodado depois -> verificar antes de encerrar (`needs_verification`).
"""
from pathlib import Path

CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".go", ".rs", ".java", ".kt", ".kts",
    ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".dart", ".lua", ".gd", ".sh", ".bash",
    ".ps1", ".sql", ".scala", ".ex", ".exs", ".zig",
}

ERROR_STREAK = 3  # ferramentas falhando em sequência antes do lembrete
IDLE_STEPS = 10  # passos sem progresso antes do lembrete


def goal_text(messages, limit=1500):
    """O pedido atual do usuário: a última mensagem dele que não foi escrita pelo harness."""
    for m in reversed(messages):
        if m.get("role") == "user" and not m.get("_auto") and not (m.get("content") or "").startswith("[harness]"):
            text = (m.get("content") or "").strip() or "(só imagem)"
            return text if len(text) <= limit else text[:limit] + " […]"
    return ""


def _pending(todos):
    return [t for t in todos or [] if t.get("status") != "completed"]


def _todo_lines(todos):
    return "\n".join(f"- [{t['status']}] {t['content']}" for t in _pending(todos))


class Progress:
    def __init__(self, max_steps):
        self.max_steps = max_steps
        self.error_streak = 0
        self.idle_steps = 0
        self.step_progress = False
        self.completed = 0  # itens concluídos na lista de tarefas
        self.code_edited = []  # arquivos de código alterados com sucesso neste pedido
        self.unverified = False  # houve edição de código e nenhum comando rodou depois
        self.budget_warned = False

    # ---- registro
    def record(self, name, kind, args, error, todos=None):
        if error:
            self.error_streak += 1
        else:
            self.error_streak = 0
        if not error and kind == "edit":
            self.step_progress = True
            path = str((args or {}).get("path") or "")
            if Path(path).suffix.lower() in CODE_EXTS:
                self.unverified = True
                if path not in self.code_edited:
                    self.code_edited.append(path)
        if name == "bash" and not (args or {}).get("background"):
            # rodou algo depois de editar (teste, build, o próprio programa): mesmo que falhe, foi verificado
            if self.unverified:
                self.step_progress = True
            self.unverified = False
        if todos is not None:
            done = sum(1 for t in todos if t.get("status") == "completed")
            if done > self.completed:
                self.step_progress = True
            self.completed = done

    def end_step(self):
        self.idle_steps = 0 if self.step_progress else self.idle_steps + 1
        self.step_progress = False

    # ---- lembretes
    def reminder(self, step, goal, todos):
        """(motivo, texto) de um lembrete para juntar ao histórico antes deste passo, ou None."""
        left = self.max_steps - step + 1
        goal_line = f"The user's request: {goal}" if goal else ""
        pending = _todo_lines(todos)
        todo_part = f"\nUnfinished items in your task list:\n{pending}" if pending else ""

        if self.error_streak >= ERROR_STREAK:
            n, self.error_streak = self.error_streak, 0
            return ("errors", f"[harness] Your last {n} tool calls failed. Stop repeating the same approach. Read the "
                    f"error messages carefully, check your assumptions (paths, names, the actual file contents) and "
                    f"try a different way. {goal_line}{todo_part}")
        if self.idle_steps >= IDLE_STEPS:
            n, self.idle_steps = self.idle_steps, 0
            return ("idle", f"[harness] You have taken {n} steps without changing anything or finishing a task item. "
                    f"Re-read the request and check you are still working towards it. {goal_line}{todo_part}\n"
                    "If you already have enough information, act now. If the request was only a question or an "
                    "analysis, give the answer instead of exploring further.")
        if not self.budget_warned and left <= max(3, self.max_steps // 10):
            self.budget_warned = True
            return ("budget", f"[harness] Only {left} steps left for this request. Prioritize: finish the most "
                    f"important part, verify it, then write the final summary (say clearly what is not done). "
                    f"{goal_line}{todo_part}")
        return None

    def needs_verification(self):
        return self.unverified and bool(self.code_edited)

    def verify_message(self):
        files = ", ".join(self.code_edited[-5:])
        return ("[harness] You changed code (" + files + ") but did not run anything after the last change. Before "
                "finishing, verify it: run the tests, the build, a syntax/type check or the program itself with bash, "
                "and fix what fails. If it cannot be verified here, say so in the final summary.")


def final_message(max_steps, goal, todos):
    pending = _todo_lines(todos)
    return ("[harness] The step limit for this request (" + str(max_steps) + ") was reached, so tools are disabled "
            "now. Write the final answer for the user: what was done, how it was verified, and what is still "
            "missing or failing" + (f" (unfinished items:\n{pending}\n)" if pending else "") + ". Be concise. "
            + (f"The request was: {goal}" if goal else ""))


LABELS = {  # texto curto mostrado na interface para cada lembrete
    "errors": "várias ferramentas falharam seguidas: pedindo outra abordagem",
    "idle": "muitos passos sem progresso: relembrando o objetivo",
    "budget": "poucos passos restantes: pedindo para priorizar e terminar",
    "verify": "código alterado sem verificação: pedindo para testar antes de encerrar",
}
