"""Prompt de sistema global (vale para todos os perfis), guardado num arquivo editável.

Sem o arquivo, vale o padrão do projeto (DEFAULT_SYSTEM_PROMPT em agent.py). O servidor lê o arquivo a cada
mensagem, então editar à mão também funciona. Salvar um texto igual ao padrão (ou vazio) apaga o arquivo, para o
prompt continuar acompanhando as melhorias do padrão.
"""
from pathlib import Path

MAX_CHARS = 30_000


class SystemPromptError(Exception):
    pass


class SystemPrompt:
    def __init__(self, path):
        self.path = Path(path)

    def custom(self):
        """Texto personalizado, ou None se vale o padrão."""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return text if text.strip() else None

    def save(self, text, default: str):
        if not isinstance(text, str) or len(text) > MAX_CHARS:
            raise SystemPromptError(f"prompt inválido ou maior que {MAX_CHARS} caracteres")
        if not text.strip() or text.strip() == default.strip():
            self.path.unlink(missing_ok=True)
        else:
            self.path.write_text(text, encoding="utf-8")
