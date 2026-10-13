"""Loop de agente: chama o modelo, executa as tools pedidas e repete até a resposta final."""
import json
import re
import subprocess
from pathlib import Path

MAX_OUTPUT = 8000

TOOLS = [
    {"type": "function", "function": {
        "name": "list_dir", "description": "Lista arquivos e pastas de um diretório do workspace.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Caminho relativo ao workspace (padrão: '.')"}}}}},
    {"type": "function", "function": {
        "name": "read_file", "description": "Lê um arquivo de texto do workspace.",
        "parameters": {"type": "object", "required": ["path"], "properties": {
            "path": {"type": "string", "description": "Caminho relativo ao workspace"}}}}},
    {"type": "function", "function": {
        "name": "write_file", "description": "Cria ou sobrescreve um arquivo de texto no workspace.",
        "parameters": {"type": "object", "required": ["path", "content"], "properties": {
            "path": {"type": "string", "description": "Caminho relativo ao workspace"},
            "content": {"type": "string", "description": "Conteúdo completo do arquivo"}}}}},
    {"type": "function", "function": {
        "name": "run_command", "description": "Executa um comando de shell no workspace e devolve a saída.",
        "parameters": {"type": "object", "required": ["command"], "properties": {
            "command": {"type": "string", "description": "Comando a executar"}}}}},
]

NEEDS_APPROVAL = {"run_command"}


class ToolError(Exception):
    pass


def _safe_path(workspace: Path, rel: str) -> Path:
    p = (workspace / (rel or ".")).resolve()
    if p != workspace and workspace not in p.parents:
        raise ToolError(f"caminho fora do workspace: {rel}")
    return p


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + f"\n… [{len(text) - MAX_OUTPUT} caracteres cortados]"


def run_tool(workspace: Path, name: str, args: dict) -> str:
    try:
        if name == "list_dir":
            d = _safe_path(workspace, args.get("path", "."))
            if not d.is_dir():
                raise ToolError(f"não é um diretório: {args.get('path', '.')}")
            items = sorted(d.iterdir(), key=lambda p: (p.is_file(), p.name))
            return "\n".join(p.name + ("/" if p.is_dir() else "") for p in items) or "(vazio)"
        if name == "read_file":
            f = _safe_path(workspace, args["path"])
            if not f.is_file():
                raise ToolError(f"arquivo não encontrado: {args['path']}")
            return _truncate(f.read_text(errors="replace"))
        if name == "write_file":
            f = _safe_path(workspace, args["path"])
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(args["content"])
            return f"{len(args['content'])} caracteres escritos em {args['path']}"
        if name == "run_command":
            r = subprocess.run(args["command"], shell=True, cwd=workspace, capture_output=True,
                               text=True, timeout=60, errors="replace")
            out = (r.stdout + r.stderr).strip()
            return _truncate(f"[exit {r.returncode}]\n{out}" if out else f"[exit {r.returncode}]")
        raise ToolError(f"tool desconhecida: {name}")
    except ToolError as e:
        return f"Erro: {e}"
    except subprocess.TimeoutExpired:
        return "Erro: comando excedeu 60s"
    except (KeyError, TypeError):
        return "Erro: argumentos inválidos"
    except OSError as e:
        return f"Erro: {e}"


def strip_think(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return re.sub(r"<think>.*", "", text, flags=re.S).strip()


def system_prompt(workspace: Path) -> str:
    return (f"Você é um assistente com acesso a ferramentas. Seu workspace é {workspace}; "
            "todos os caminhos são relativos a ele. Use as ferramentas quando precisar ler, criar "
            "arquivos ou executar comandos, e responda ao usuário quando terminar.")


def run_turn(history, stream, emit, approve, workspace: Path, max_steps: int = 15):
    """Roda um turno do agente.

    history  mensagens anteriores (user/assistant/tool)
    stream   callable(messages, tools) -> iterador de chunks da API /api/chat do Ollama
    emit     callable(evento) — 'delta' durante o streaming e 'message' a cada mensagem completa
    approve  callable(nome, args) -> (permitido, motivo), chamado antes de tools em NEEDS_APPROVAL
    """
    msgs = [{"role": "system", "content": system_prompt(workspace)}, *history]
    for _ in range(max_steps):
        content, thinking, calls = "", "", []
        for chunk in stream(msgs, TOOLS):
            m = chunk.get("message", {})
            if m.get("thinking"):
                thinking += m["thinking"]
                emit({"type": "delta", "reasoning": m["thinking"]})
            if m.get("content"):
                content += m["content"]
                emit({"type": "delta", "content": m["content"]})
            calls += m.get("tool_calls") or []

        reply = {"role": "assistant", "content": strip_think(content)}
        if calls:
            reply["tool_calls"] = calls
        msgs.append(reply)
        emit({"type": "message", "message": reply})
        if not calls:
            return

        for call in calls:
            fn = call.get("function", {})
            name, args = fn.get("name", ""), fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            allowed, note = approve(name, args) if name in NEEDS_APPROVAL else (True, "")
            if allowed:
                result = run_tool(workspace, name, args)
            else:
                result = f"Erro: execução negada. {note}".strip()
            tool_msg = {"role": "tool", "tool_name": name, "content": result}
            msgs.append(tool_msg)
            emit({"type": "message", "message": tool_msg})
    emit({"type": "error", "message": f"Limite de {max_steps} passos atingido."})
