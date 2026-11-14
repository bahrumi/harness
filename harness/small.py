"""Ajudas para modelos pequenos: conserto de chamadas de ferramenta, detecção de loop,
checagem de sintaxe depois de editar e corte de leituras antigas do contexto."""
import ast
import difflib
import hashlib
import json
import re
import shutil
import subprocess
import warnings
from pathlib import Path

# ---------------------------------------------------------------- conserto de chamadas

NAME_ALIASES = {
    "read": "read_file", "cat": "read_file", "open_file": "read_file", "view_file": "read_file", "view": "read_file",
    "write": "write_file", "create_file": "write_file", "save_file": "write_file",
    "edit": "edit_file", "str_replace": "edit_file", "replace": "edit_file", "str_replace_editor": "edit_file",
    "replace_in_file": "edit_file", "apply_patch": "edit_file",
    "shell": "bash", "sh": "bash", "run": "bash", "exec": "bash", "execute": "bash", "terminal": "bash",
    "run_command": "bash", "execute_command": "bash", "run_shell_command": "bash", "run_terminal_cmd": "bash",
    "ls": "list_dir", "list_directory": "list_dir", "list_files": "list_dir",
    "search": "grep", "search_files": "grep", "find": "glob", "find_files": "glob",
    "todo": "todo_write", "todos": "todo_write", "update_todos": "todo_write",
    "fetch": "web_fetch", "fetch_url": "web_fetch", "search_web": "web_search",
}

PARAM_ALIASES = {
    "file_path": "path", "filepath": "path", "filename": "path", "file_name": "path", "file": "path",
    "dir": "path", "directory": "path", "target_file": "path",
    "cmd": "command", "script": "command", "code": "command",
    "old_str": "old_string", "old_text": "old_string", "old": "old_string", "search": "old_string",
    "new_str": "new_string", "new_text": "new_string", "new": "new_string", "replace": "new_string",
    "replacement": "new_string",
    "text": "content", "contents": "content", "file_content": "content", "data": "content",
    "regex": "pattern", "q": "query", "search_query": "query", "link": "url", "tasks": "todos", "items": "todos",
}


def fix_name(name, known):
    """Nome de ferramenta válido mais próximo do que o modelo escreveu (ou None)."""
    if name in known:
        return name
    n = re.sub(r"^(functions?|tools?)[.:/]", "", str(name or "").strip()).lower().replace("-", "_")
    if n in known:
        return n
    if NAME_ALIASES.get(n) in known:
        return NAME_ALIASES[n]
    near = difflib.get_close_matches(n, list(known), 1, 0.75)
    return near[0] if near else None


def loose_json(text):
    """Lê um objeto JSON mesmo com cercas de código, aspas simples ou vírgula sobrando (ou None)."""
    if not isinstance(text, str):
        return None
    text = re.sub(r"^```\w*\s*|\s*```$", "", text.strip())
    for candidate in (text, re.sub(r",\s*([}\]])", r"\1", text)):
        try:
            return json.loads(candidate)
        except ValueError:
            pass
        try:
            return ast.literal_eval(candidate)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            pass
    return None


def fix_args(args, schema):
    """Arruma argumentos quase certos: JSON quebrado, nomes parecidos e tipos trocados."""
    params = schema["function"]["parameters"]
    props, required = params.get("properties", {}), params.get("required", [])
    if isinstance(args, dict) and "_raw" in args and len(args) == 1:
        args = args["_raw"]
    if isinstance(args, str):
        parsed = loose_json(args)
        if isinstance(parsed, dict):
            args = parsed
        elif len(required) == 1 and props.get(required[0], {}).get("type") == "string":
            args = {required[0]: args}  # ex.: bash recebeu só o texto do comando
        else:
            return {"_raw": args}
    if not isinstance(args, dict):
        return args
    out = {}
    for key, value in args.items():
        k = key
        if k not in props:
            alias = PARAM_ALIASES.get(str(k).lower())
            if alias in props and alias not in args:
                k = alias
            else:
                near = difflib.get_close_matches(str(k), list(props), 1, 0.8)
                if near and near[0] not in args:
                    k = near[0]
        kind = props.get(k, {}).get("type")
        if kind == "integer" and isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            value = int(value)
        elif kind == "boolean" and isinstance(value, str) and value.strip().lower() in ("true", "false"):
            value = value.strip().lower() == "true"
        elif kind == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        elif kind == "array" and isinstance(value, str):
            parsed = loose_json(value)
            if isinstance(parsed, list):
                value = parsed
        out[k] = value
    return out


def repair_call(call, tool_map):
    """Conserta no lugar o nome e os argumentos de uma chamada. Devolve True se mudou algo."""
    fn = call["function"]
    before = (fn.get("name"), json.dumps(fn.get("arguments"), sort_keys=True, default=str))
    name = fix_name(fn.get("name"), tool_map)
    if name:
        fn["name"] = name
        fn["arguments"] = fix_args(fn.get("arguments") or {}, tool_map[name].schema)
    return before != (fn.get("name"), json.dumps(fn.get("arguments"), sort_keys=True, default=str))


def missing_args(args, schema):
    """Mensagem de erro que ensina a chamada certa quando falta argumento obrigatório (ou '')."""
    fn = schema["function"]
    props, required = fn["parameters"].get("properties", {}), fn["parameters"].get("required", [])
    missing = [r for r in required if args.get(r) is None]
    if not missing:
        return ""
    usage = ", ".join(f"{k}{'' if k in required else ' (opcional)'}" for k in props)
    return (f"Erro: faltou o argumento obrigatório {', '.join(repr(m) for m in missing)} em {fn['name']}. "
            f"Argumentos de {fn['name']}: {usage}. Repita a chamada com todos os obrigatórios.")


def infer_edit_path(args, recent):
    """edit_file sem 'path': usa o arquivo mexido há pouco que contém old_string (modelo pequeno esquece o path)."""
    old = args.get("old_string")
    if args.get("path") or not isinstance(old, str) or not old:
        return
    for p in reversed(recent):
        try:
            if old in Path(p).read_text("utf-8", "replace"):
                args["path"] = p
                return
        except OSError:
            continue


def workdir_listing(workdir, limit=40):
    """Arquivos e pastas do topo da pasta de trabalho, para o modelo não chutar caminhos."""
    try:
        entries = sorted(Path(workdir).iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return ""
    names = [p.name + ("/" if p.is_dir() else "") for p in entries if not p.name.startswith(".") or p.name == ".github"]
    if not names:
        return "(empty)"
    more = f", ... (+{len(names) - limit} more)" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


# ---------------------------------------------------------------- texto em loop

def is_repeating(text, unit=60, times=4):
    """O fim do texto é o mesmo trecho repetido várias vezes (modelo preso em loop)?"""
    tail = text[-4000:]
    if len(tail) < unit * times:
        return False
    return tail.count(tail[-unit:]) >= times


# ---------------------------------------------------------------- chamadas em loop

def _sig(name, args):
    return name + ":" + json.dumps(args, sort_keys=True, default=str)


class LoopGuard:
    """Percebe quando o modelo repete a mesma chamada sem nada mudar e o avisa em vez de rodar de novo."""

    def __init__(self):
        self.history = []  # (assinatura, hash do resultado)
        self.edit_fails = {}  # caminho -> falhas seguidas de edit_file

    def check(self, name, args):
        """Texto para devolver no lugar de executar, ou None para executar normalmente."""
        sig = _sig(name, args)
        h = self.history
        if len(h) >= 2 and h[-1] == h[-2] and h[-1][0] == sig:
            return ("Chamada repetida: você já fez exatamente esta chamada 2 vezes seguidas e o resultado foi o "
                    "mesmo, então ela não foi executada de novo. Repetir não vai mudar nada. Use o resultado que "
                    "você já tem e faça algo diferente: outra ferramenta, outros argumentos, ou responda ao usuário.")
        if len(h) >= 4 and h[-1] == h[-3] and h[-2] == h[-4] and h[-2][0] == sig and h[-1] != h[-2]:
            return ("Chamadas em círculo: você está alternando entre as mesmas duas chamadas e os resultados não "
                    "mudam, então esta não foi executada. Pare, releia os resultados que já tem e tente outro caminho.")
        return None

    def record(self, name, args, text, error):
        """Guarda a chamada feita; devolve uma dica extra para juntar ao resultado (ou '')."""
        self.history.append((_sig(name, args), hashlib.md5(text.encode("utf-8", "replace")).hexdigest()))
        del self.history[:-8]
        if name != "edit_file":
            return ""
        path = str((args or {}).get("path"))
        if not error:
            self.edit_fails.pop(path, None)
            return ""
        if "old_string" not in text:
            return ""  # outro tipo de erro (ex.: arquivo não existe): a dica abaixo só atrapalharia
        self.edit_fails[path] = self.edit_fails.get(path, 0) + 1
        if self.edit_fails[path] >= 2:
            return ("\nDica: o edit_file já falhou mais de uma vez neste arquivo. Leia o arquivo de novo com "
                    "read_file e copie o trecho exatamente como está (sem os números de linha), usando um "
                    "old_string menor; se o arquivo for pequeno, reescreva-o inteiro com write_file.")
        return ""


# ---------------------------------------------------------------- checagem depois de editar

def syntax_check(path):
    """Confere a sintaxe do arquivo recém-escrito. Devolve '' se está tudo certo ou se não há como checar."""
    path = Path(path)
    ext = path.suffix.lower()
    try:
        if ext == ".py":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                compile(path.read_text("utf-8", "replace"), str(path), "exec")
        elif ext == ".json":
            json.loads(path.read_text("utf-8", "replace"))
        elif ext in (".js", ".mjs", ".cjs") and shutil.which("node"):
            r = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, timeout=15)
            if r.returncode:
                return _syntax_note(r.stderr.strip()[-600:])
        elif ext in (".sh", ".bash") and shutil.which("bash"):
            r = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, timeout=15)
            if r.returncode:
                return _syntax_note(r.stderr.strip()[-600:])
    except SyntaxError as e:
        return _syntax_note(f"linha {e.lineno}: {e.msg}: {(e.text or '').strip()}")
    except ValueError as e:
        return _syntax_note(str(e))
    except (OSError, subprocess.SubprocessError):
        return ""
    return ""


def _syntax_note(detail):
    return f"\nERRO DE SINTAXE no arquivo depois desta alteração: {detail}\nCorrija antes de continuar."


# ---------------------------------------------------------------- leituras antigas

def stale_reads(stored, start=0):
    """Índices de resultados de read_file que já não valem: o mesmo arquivo foi lido inteiro de novo ou
    reescrito depois. Tirá-los do contexto libera espaço sem perder informação."""
    calls = {}
    for m in stored[start:]:
        for c in m.get("tool_calls") or []:
            calls[c.get("id")] = (c["function"].get("name"), c["function"].get("arguments") or {})
    stale, newer = set(), set()  # newer: arquivos com versão mais nova já vista (andando de trás para a frente)
    for i in range(len(stored) - 1, start - 1, -1):
        m = stored[i]
        if m.get("role") != "tool" or m.get("_error") or m.get("_images"):
            continue
        name, args = calls.get(m.get("tool_call_id"), (None, {}))
        if not isinstance(args, dict) or not args.get("path"):
            continue
        path = str(args["path"])
        if name == "read_file":
            if path in newer:
                stale.add(i)
            elif not args.get("offset") and not args.get("limit"):
                newer.add(path)
        elif name == "write_file":
            newer.add(path)
    return stale
