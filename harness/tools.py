"""Ferramentas do agente.

Cada ferramenta tem um esquema (enviado ao modelo), um tipo de permissão e uma função
`run(ctx, args) -> ToolResult`. O tipo decide quando é preciso pedir aprovação:

- read : só lê (arquivos, busca, imagens, print da tela)          -> nunca pede
- edit : cria/altera arquivos                                       -> pede em "ask"
- exec : roda comandos/processos                                    -> pede em "ask" e "edits"
- net  : acessa a internet                                          -> pede em "ask"
"""
import base64
import difflib
import fnmatch
import html
import html.parser
import io
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

IS_WINDOWS = os.name == "nt"
IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
                ".pytest_cache", ".next", "dist", "build", ".cache", ".idea", ".tox", "target"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
MAX_TOOL_OUTPUT = 30000  # caracteres que voltam ao modelo


@dataclass
class ToolResult:
    text: str
    images: list = field(default_factory=list)  # caminhos de imagens para anexar ao contexto
    error: bool = False
    diff: str = ""  # mostrado na interface


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    workdir: Path
    session_dir: Path
    settings: dict
    vision: bool
    stop_event: threading.Event
    emit_output: callable = None  # emit_output(texto) -> saída ao vivo para a interface
    processes: "ProcessRegistry" = None
    todos_cb: callable = None
    owner: str = None  # id da conversa: cada conversa só vê os próprios processos em segundo plano


# ---------------------------------------------------------------- utilidades

def resolve_path(ctx, p):
    if not p:
        raise ToolError("caminho vazio")
    path = Path(os.path.expandvars(str(p))).expanduser()
    if not path.is_absolute():
        path = ctx.workdir / path
    elif not path.exists() and len(path.parts) > 1:
        # modelo pequeno às vezes trata a pasta de trabalho como raiz: "/src/a.py" querendo dizer "src/a.py"
        rel = Path(*path.parts[1:])
        if len(path.parts) == 2 or not Path(*path.parts[:2]).exists() or (ctx.workdir / rel).exists():
            path = ctx.workdir / rel
    return path.resolve()


def is_inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


_ANSI_RX = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()][0-9A-B]|\r(?!\n)")


def strip_ansi(text):
    """Tira cores e códigos de controle do terminal (só gastam contexto e sujam a interface)."""
    return _ANSI_RX.sub("", text)


def clip(text, limit=MAX_TOOL_OUTPUT):
    if len(text) <= limit:
        return text
    half = limit // 2
    cut = len(text) - limit
    return f"{text[:half]}\n\n[... {cut} caracteres omitidos ...]\n\n{text[-half:]}"


def save_image(ctx, data, ext=".png", prefix="img"):
    """Grava bytes de imagem na pasta da sessão, reduzindo se for grande. Devolve o caminho."""
    img_dir = ctx.session_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    data, ext = shrink_image(data, ext, ctx.settings.get("max_image_side", 1568))
    path = img_dir / (name + ext)
    path.write_bytes(data)
    return path


def shrink_image(data, ext=".png", max_side=1568):
    """Reduz a imagem para caber em max_side (precisa do Pillow; sem ele devolve igual)."""
    try:
        from PIL import Image
    except ImportError:
        return data, ext
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return data, ext
    changed = False
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side))
        changed = True
    if img.format not in ("PNG", "JPEG") or changed:
        if img.mode not in ("RGB", "RGBA", "L"):
            img = img.convert("RGBA")
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue(), ".png"
    return data, ".jpg" if img.format == "JPEG" else ".png"


def _need_vision(ctx):
    if not ctx.vision:
        raise ToolError("o modelo atual não tem visão (capability 'vision'); não dá para ver imagens")


def _need_internet(ctx):
    if not ctx.settings.get("internet", True):
        raise ToolError("o acesso à internet está desligado nas configurações")


# ---------------------------------------------------------------- shell

def shell_argv(command):
    if IS_WINDOWS:
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
    return [shell, "-c", command]


def shell_env():
    env = dict(os.environ)
    env.update({"PAGER": "cat", "GIT_PAGER": "cat", "TERM": "dumb", "PYTHONUNBUFFERED": "1",
                "GIT_TERMINAL_PROMPT": "0", "DEBIAN_FRONTEND": "noninteractive", "NO_COLOR": "1"})
    return env


def _popen(command, cwd, stdout):
    kwargs = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(shell_argv(command), cwd=str(cwd), stdin=subprocess.DEVNULL,
                            stdout=stdout, stderr=subprocess.STDOUT, env=shell_env(), **kwargs)


def kill_tree(proc):
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run_command(command, cwd, timeout, stop_event, on_output=None):
    """Roda um comando e devolve (saída, código, motivo) com motivo em {None,'timeout','stopped'}."""
    proc = _popen(command, cwd, subprocess.PIPE)
    chunks = []
    finished = threading.Event()  # depois do retorno, o leitor só esvazia o pipe (não guarda mais nada)

    def reader():
        read = proc.stdout.read1 if hasattr(proc.stdout, "read1") else proc.stdout.read
        try:
            while True:
                raw = read(4096)
                if not raw:
                    break
                if not finished.is_set():
                    chunks.append(strip_ansi(raw.decode("utf-8", "replace")))
        except (ValueError, OSError):
            pass  # pipe fechado
        finally:
            try:
                proc.stdout.close()
            except (ValueError, OSError):
                pass

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    start = time.time()
    sent = 0
    reason = None
    while True:
        if proc.poll() is not None:
            break
        if stop_event is not None and stop_event.is_set():
            reason = "stopped"
            break
        if time.time() - start > timeout:
            reason = "timeout"
            break
        time.sleep(0.15)
        if on_output and len(chunks) > sent:
            on_output("".join(chunks[sent:]))
            sent = len(chunks)
    if reason:
        kill_tree(proc)
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        pass
    t.join(2)
    lingering = t.is_alive()
    finished.set()
    out = "".join(chunks)
    if lingering and not reason:
        # O comando terminou, mas deixou um processo filho (ex.: `servidor &`) com a saída aberta.
        # O leitor continua esvaziando o pipe em segundo plano, para esse processo não travar nem morrer.
        out += ("\n[aviso: o comando terminou mas deixou processo(s) rodando em segundo plano. "
                "Para servidores e watchers use bash com background=true, assim dá para ver o log com process_output]")
    if on_output and len(chunks) > sent:
        on_output("".join(chunks[sent:]))
    return out, proc.returncode, reason


class ProcessRegistry:
    """Processos em segundo plano (servidores de dev, watchers...)."""

    def __init__(self):
        self._procs = {}
        self._lock = threading.Lock()

    def start(self, command, cwd, log_dir, owner=None):
        log_dir.mkdir(parents=True, exist_ok=True)
        pid_key = uuid.uuid4().hex[:6]
        log_path = log_dir / f"proc_{pid_key}.log"
        log = open(log_path, "wb")
        proc = _popen(command, cwd, log)
        with self._lock:
            self._procs[pid_key] = {"proc": proc, "log": log_path, "command": command,
                                    "started": time.time(), "fh": log, "owner": owner}
        return pid_key

    def get(self, key, owner=None):
        with self._lock:
            info = self._procs.get(key)
        if not info or (owner is not None and info["owner"] != owner):
            raise ToolError(f"processo '{key}' não existe. Processos: {', '.join(self.keys(owner)) or 'nenhum'}")
        return info

    def keys(self, owner=None):
        """Ids dos processos (só os da conversa `owner`, se dada)."""
        with self._lock:
            return [k for k, v in self._procs.items() if owner is None or v["owner"] == owner]

    def output(self, key, tail_chars=8000, owner=None):
        info = self.get(key, owner)
        try:
            data = strip_ansi(info["log"].read_bytes().decode("utf-8", "replace"))
        except OSError:
            data = ""
        return data[-tail_chars:]

    def describe(self, owner=None):
        with self._lock:
            items = [(k, v) for k, v in self._procs.items() if owner is None or v["owner"] == owner]
        out = []
        for key, info in items:
            code = info["proc"].poll()
            status = "rodando" if code is None else f"terminou (código {code})"
            out.append({"id": key, "command": info["command"], "status": status, "pid": info["proc"].pid})
        return out

    def kill(self, key, owner=None):
        info = self.get(key, owner)
        kill_tree(info["proc"])
        info["fh"].close()
        return info["proc"].returncode

    def kill_all(self):
        for key in self.keys():
            try:
                self.kill(key)
            except ToolError:
                pass


# ---------------------------------------------------------------- ferramentas

def t_bash(ctx, a):
    command = (a.get("command") or "").strip()
    if not command:
        raise ToolError("comando vazio")
    cwd = resolve_path(ctx, a["cwd"]) if a.get("cwd") else ctx.workdir
    if not cwd.is_dir():
        raise ToolError(f"pasta não existe: {cwd}")
    if a.get("background"):
        key = ctx.processes.start(command, cwd, ctx.session_dir / "procs", ctx.owner)
        deadline = time.time() + 4
        while time.time() < deadline and not ctx.stop_event.is_set():
            time.sleep(0.25)
            if ctx.processes.get(key)["proc"].poll() is not None:
                break
        out = ctx.processes.output(key, 4000)
        code = ctx.processes.get(key)["proc"].poll()
        state = "ainda rodando" if code is None else f"já terminou com código {code}"
        return ToolResult(f"Processo em segundo plano id={key} ({state}).\n"
                          f"Use process_output/process_kill com esse id.\nSaída inicial:\n{out or '(nada ainda)'}")
    max_timeout = int(ctx.settings.get("command_timeout", 180))
    timeout = min(int(a.get("timeout") or max_timeout), max(max_timeout, 1800))
    out, code, reason = run_command(command, cwd, timeout, ctx.stop_event, ctx.emit_output)
    out = clip(out.rstrip()) or "(sem saída)"
    if reason == "timeout":
        out += f"\n[comando interrompido: passou de {timeout}s. Para servidores/watchers use background=true]"
    elif reason == "stopped":
        out += "\n[comando interrompido pelo usuário]"
    else:
        out += f"\n[código de saída: {code}]"
    return ToolResult(out, error=bool(reason) or code != 0)


def t_process_output(ctx, a):
    key = a.get("id", "")
    info = ctx.processes.get(key, ctx.owner)
    code = info["proc"].poll()
    state = "rodando" if code is None else f"terminou com código {code}"
    out = ctx.processes.output(key, int(a.get("tail_chars") or 8000), ctx.owner)
    return ToolResult(f"[{key}: {state}]\n" + (out or "(sem saída)"))


def t_process_kill(ctx, a):
    code = ctx.processes.kill(a.get("id", ""), ctx.owner)
    return ToolResult(f"processo {a.get('id')} encerrado (código {code})")


def t_process_list(ctx, a):
    procs = ctx.processes.describe(ctx.owner)
    if not procs:
        return ToolResult("nenhum processo em segundo plano")
    return ToolResult("\n".join(f"{p['id']}  pid={p['pid']}  {p['status']}  $ {p['command']}" for p in procs))


def t_read_file(ctx, a):
    path = resolve_path(ctx, a.get("path"))
    if not path.exists():
        raise ToolError(f"arquivo não existe: {path}")
    if path.is_dir():
        raise ToolError(f"{path} é uma pasta; use list_dir")
    if path.suffix.lower() in IMAGE_EXTS:
        return t_view_image(ctx, {"path": str(path)})
    raw = path.read_bytes()
    if b"\x00" in raw[:8192]:
        raise ToolError(f"{path} parece binário ({len(raw)} bytes)")
    lines = raw.decode("utf-8", "replace").splitlines()
    offset = max(int(a.get("offset") or 1), 1)
    limit = int(a.get("limit") or 2000)
    chunk = lines[offset - 1: offset - 1 + limit]
    if lines and offset > len(lines):
        raise ToolError(f"offset {offset} passa do fim do arquivo: {path} tem {len(lines)} linhas")
    body = "\n".join(f"{i:>6}\t{line[:2000]}" for i, line in enumerate(chunk, start=offset))
    total = len(lines)
    head = f"{path} ({total} linhas)"
    if offset > 1 or offset - 1 + limit < total:
        head += f" — mostrando {offset}-{offset - 1 + len(chunk)}; use offset/limit para o resto"
    return ToolResult(clip(head + "\n" + (body or "(arquivo vazio)"), 60000))


def _diff(old, new, path):
    d = difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{path.name}", f"b/{path.name}", lineterm="", n=3)
    return clip("\n".join(d), 20000)


def t_write_file(ctx, a):
    path = resolve_path(ctx, a.get("path"))
    content = a.get("content")
    if content is None:
        raise ToolError("falta 'content'")
    existed = path.is_file()
    old = path.read_text("utf-8", "replace") if existed else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    verb = "atualizado" if existed else "criado"
    return ToolResult(f"arquivo {verb}: {path} ({content.count(chr(10)) + 1} linhas)", diff=_diff(old, content, path))


def t_edit_file(ctx, a):
    path = resolve_path(ctx, a.get("path"))
    if not path.is_file():
        raise ToolError(f"arquivo não existe: {path} (para criar use write_file)")
    old_s, new_s = a.get("old_string"), a.get("new_string")
    if old_s is None or new_s is None:
        raise ToolError("precisa de old_string e new_string")
    if old_s == new_s:
        raise ToolError("old_string e new_string são iguais")
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        text = f.read()
    if old_s not in text and "\r\n" in text:  # arquivo com CRLF
        old_s, new_s = old_s.replace("\r\n", "\n").replace("\n", "\r\n"), new_s.replace("\r\n", "\n").replace("\n", "\r\n")
    count = text.count(old_s)
    if count == 0:
        hint = ""
        first = old_s.strip().splitlines()[0].strip() if old_s.strip() else ""
        if first:
            near = [i + 1 for i, line in enumerate(text.splitlines()) if first in line]
            if near:
                hint = f" A primeira linha aparece nas linhas {near[:5]}; confira espaços/indentação com read_file."
        raise ToolError("old_string não encontrado no arquivo." + hint)
    if count > 1 and not a.get("replace_all"):
        raise ToolError(f"old_string aparece {count} vezes; inclua mais contexto ou use replace_all=true")
    new_text = text.replace(old_s, new_s) if a.get("replace_all") else text.replace(old_s, new_s, 1)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(new_text)
    n = count if a.get("replace_all") else 1
    return ToolResult(f"editado: {path} ({n} substituição(ões))", diff=_diff(text, new_text, path))


def _walk(root, max_entries=100000):
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name
            n += 1
            if n >= max_entries:
                return


def t_list_dir(ctx, a):
    root = resolve_path(ctx, a.get("path") or ".")
    if not root.is_dir():
        raise ToolError(f"não é uma pasta: {root}")
    depth = min(int(a.get("depth") or 2), 6)
    lines, count = [str(root) + "/"], 0

    def rec(d, level, prefix):
        nonlocal count
        try:
            entries = sorted(d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as e:
            lines.append(prefix + f"[erro: {e}]")
            return
        for p in entries:
            if count >= 400:
                return
            count += 1
            if p.is_dir():
                if p.name in IGNORED_DIRS:
                    lines.append(f"{prefix}{p.name}/ (ignorada)")
                    continue
                lines.append(f"{prefix}{p.name}/")
                if level < depth:
                    rec(p, level + 1, prefix + "  ")
            else:
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                lines.append(f"{prefix}{p.name}  ({_human(size)})")

    rec(root, 1, "  ")
    if count >= 400:
        lines.append("[... lista cortada em 400 itens; use um caminho mais específico]")
    return ToolResult("\n".join(lines))


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def t_glob(ctx, a):
    root = resolve_path(ctx, a.get("path") or ".")
    pattern = a.get("pattern") or "*"
    matches = []
    for p in root.glob(pattern):
        if any(part in IGNORED_DIRS for part in p.relative_to(root).parts):
            continue
        matches.append(p)
        if len(matches) >= 2000:
            break
    matches.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    if not matches:
        return ToolResult(f"nada encontrado para '{pattern}' em {root}")
    shown = [str(p.relative_to(root)) + ("/" if p.is_dir() else "") for p in matches[:200]]
    extra = f"\n[... mais {len(matches) - 200}]" if len(matches) > 200 else ""
    return ToolResult(f"{len(matches)} resultado(s) em {root} (mais recentes primeiro):\n" + "\n".join(shown) + extra)


def t_grep(ctx, a):
    pattern = a.get("pattern")
    if not pattern:
        raise ToolError("falta 'pattern'")
    root = resolve_path(ctx, a.get("path") or ".")
    file_glob = a.get("glob")
    icase = bool(a.get("ignore_case"))
    max_results = 300
    rg = shutil.which("rg")
    if rg:
        cmd = [rg, "-n", "--no-heading", "--color=never", "--max-columns=300", "-M", "300"]
        if icase:
            cmd.append("-i")
        for d in IGNORED_DIRS:
            cmd += ["-g", f"!{d}/"]
        if file_glob:
            cmd += ["-g", file_glob]
        cmd += ["-e", pattern, str(root)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, errors="replace")
        except subprocess.TimeoutExpired:
            raise ToolError("busca demorou demais; restrinja o caminho ou o glob")
        if r.returncode == 2 and not r.stdout:
            raise ToolError(r.stderr.strip()[:500])
        lines = r.stdout.splitlines()
    else:
        try:
            rx = re.compile(pattern, re.I if icase else 0)
        except re.error as e:
            raise ToolError(f"regex inválida: {e}")
        lines = []
        files = [root] if root.is_file() else _walk(root)
        for f in files:
            if file_glob and not fnmatch.fnmatch(f.name, file_glob):
                continue
            try:
                if f.stat().st_size > 2_000_000:
                    continue
                with open(f, encoding="utf-8", errors="strict") as fh:
                    for i, line in enumerate(fh, 1):
                        if rx.search(line):
                            lines.append(f"{f}:{i}:{line.rstrip()[:300]}")
            except (UnicodeDecodeError, OSError):
                continue
            if len(lines) >= max_results * 2:
                break
    if not lines:
        return ToolResult(f"nenhuma ocorrência de /{pattern}/ em {root}")
    prefix = str(root) + os.sep
    lines = [line[len(prefix):] if line.startswith(prefix) else line for line in lines]
    extra = f"\n[... mais {len(lines) - max_results} linhas; refine a busca]" if len(lines) > max_results else ""
    return ToolResult(f"(caminhos relativos a {root})\n" + "\n".join(lines[:max_results]) + extra)


def t_view_image(ctx, a):
    _need_vision(ctx)
    src = (a.get("path") or a.get("url") or "").strip()
    if not src:
        raise ToolError("informe path ou url")
    if src.startswith(("http://", "https://")):
        _need_internet(ctx)
        data, ctype = _http_get(src, 15_000_000)
        if not ctype.startswith("image/"):
            raise ToolError(f"a URL não é uma imagem (content-type: {ctype})")
        ext = "." + ctype.split("/")[1].split(";")[0].replace("jpeg", "jpg")
    elif src.startswith("data:image/"):
        header, _, b64 = src.partition(",")
        data, ext = base64.b64decode(b64), ".png"
    else:
        path = resolve_path(ctx, src)
        if not path.is_file():
            raise ToolError(f"imagem não existe: {path}")
        data, ext = path.read_bytes(), path.suffix.lower()
        if ext == ".svg":
            raise ToolError("SVG não é suportado; converta para PNG ou abra num navegador com browser_screenshot")
    saved = save_image(ctx, data, ext, "view")
    return ToolResult(f"imagem carregada ({src}); ela está anexada logo abaixo para você ver.", images=[saved])


def _grab_with_command():
    """Captura com um programa do sistema; None se nenhum funcionar."""
    import tempfile
    tmp = Path(tempfile.gettempdir()) / f"harness_shot_{uuid.uuid4().hex}.png"
    candidates = []
    system = platform.system()
    if system == "Darwin":
        candidates = [["screencapture", "-x", str(tmp)]]
    elif system == "Linux":
        candidates = [["grim", str(tmp)], ["gnome-screenshot", "-f", str(tmp)], ["spectacle", "-b", "-n", "-o", str(tmp)],
                      ["scrot", "-o", str(tmp)], ["import", "-window", "root", str(tmp)]]
    elif system == "Windows":
        ps = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
              "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
              "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
              "$g=[System.Drawing.Graphics]::FromImage($bmp);"
              "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size);"
              f"$bmp.Save('{tmp}',[System.Drawing.Imaging.ImageFormat]::Png)")
        candidates = [["powershell.exe", "-NoProfile", "-Command", ps]]
    for cmd in candidates:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if tmp.exists() and tmp.stat().st_size > 0:
            data = tmp.read_bytes()
            tmp.unlink()
            return data
    return None


def _grab_with_library():
    """Captura com mss ou Pillow; None se nenhum funcionar."""
    try:
        import mss
        import mss.tools
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[0])
            return mss.tools.to_png(shot.rgb, shot.size)
    except Exception:
        pass
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(all_screens=True)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
    except Exception:
        return None


def _grab_screen():
    # No Wayland, mss e Pillow leem a tela do X (Xwayland) e devolvem uma imagem toda preta:
    # ali só os programas nativos (grim etc.) enxergam a tela de verdade.
    wayland = platform.system() == "Linux" and bool(os.environ.get("WAYLAND_DISPLAY"))
    grabbers = (_grab_with_command, _grab_with_library) if wayland else (_grab_with_library, _grab_with_command)
    for grab in grabbers:
        data = grab()
        if data:
            return data
    raise ToolError("não consegui tirar print. Instale as dependências opcionais (pip install mss Pillow) "
                    "ou uma ferramenta de captura (no Wayland: grim; no X11: gnome-screenshot, scrot). "
                    "Sem tela gráfica não há o que capturar.")


def t_screenshot(ctx, a):
    _need_vision(ctx)
    delay = float(a.get("delay") or 0)
    if delay > 0:
        time.sleep(min(delay, 10))
    saved = save_image(ctx, _grab_screen(), ".png", "screen")
    return ToolResult(f"print da tela salvo em {saved}; está anexado logo abaixo.", images=[saved])


def playwright_available():
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def t_browser_screenshot(ctx, a):
    _need_vision(ctx)
    url = (a.get("url") or "").strip()
    if not url:
        raise ToolError("falta 'url'")
    if not re.match(r"^(https?|file)://", url):
        url = "http://" + url
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "") and not url.startswith("file://"):
        _need_internet(ctx)
    from playwright.sync_api import sync_playwright
    logs = []
    with sync_playwright() as p:
        try:
            exe = os.environ.get("HARNESS_CHROMIUM")  # opcional: usar um Chromium já instalado
            browser = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        except Exception as e:
            raise ToolError(f"não consegui abrir o Chromium: {e}. Rode: python -m playwright install chromium")
        try:
            page = browser.new_page(viewport={"width": int(a.get("width") or 1280), "height": int(a.get("height") or 800)})
            page.on("console", lambda m: logs.append(f"[console.{m.type}] {m.text}"))
            page.on("pageerror", lambda e: logs.append(f"[erro na página] {e}"))
            try:
                resp = page.goto(url, wait_until="networkidle", timeout=30000)
            except Exception as e:
                raise ToolError(f"não consegui abrir {url}: {str(e).splitlines()[0]}")
            if a.get("wait_ms"):
                page.wait_for_timeout(min(int(a["wait_ms"]), 15000))
            data = page.screenshot(full_page=bool(a.get("full_page")))
            title = page.title()
            status = resp.status if resp else "?"
        finally:
            browser.close()
    saved = save_image(ctx, data, ".png", "browser")
    log_txt = "\n".join(logs[-40:]) or "(nenhuma mensagem no console)"
    return ToolResult(f"{url} — HTTP {status} — título: {title!r}\nConsole:\n{clip(log_txt, 6000)}\n"
                      "O print da página está anexado logo abaixo.", images=[saved])


class _TextExtractor(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "section", "article", "header", "footer"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip, self.links = [], 0, []
        self._href = None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "a":
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    def text(self):
        t = "".join(self.parts)
        t = re.sub(r"[ \t\r\f\v]+", " ", t)
        return re.sub(r"\n\s*\n+", "\n\n", t).strip()


def _http_get(url, max_bytes=3_000_000):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read(max_bytes), r.headers.get("Content-Type", "")
    except Exception as e:
        raise ToolError(f"falha ao baixar {url}: {e}")


def t_web_fetch(ctx, a):
    _need_internet(ctx)
    url = (a.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ToolError("a url precisa começar com http:// ou https://")
    data, ctype = _http_get(url)
    if ctype.startswith("image/"):
        return t_view_image(ctx, {"url": url})
    text = data.decode("utf-8", "replace")
    if "html" in ctype or text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        p = _TextExtractor()
        p.feed(text)
        text = p.text()
    return ToolResult(f"{url} ({ctype})\n\n" + clip(text, 25000))


def t_web_search(ctx, a):
    _need_internet(ctx)
    q = (a.get("query") or "").strip()
    if not q:
        raise ToolError("falta 'query'")
    data, _ = _http_get("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q))
    page = data.decode("utf-8", "replace")
    results = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)', page, re.S):
        href, title, rest = m.groups()
        if "uddg=" in href:
            href = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg", [href])[0])
        snip = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', rest, re.S)
        clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()
        results.append(f"- {clean(title)}\n  {href}\n  {clean(snip.group(1) if snip else '')}")
        if len(results) >= int(a.get("max_results") or 8):
            break
    if not results:
        return ToolResult("nenhum resultado (o buscador pode ter bloqueado a consulta); tente outra busca ou web_fetch direto")
    return ToolResult(f"Resultados para {q!r}:\n" + "\n".join(results))


def t_todo_write(ctx, a):
    todos = a.get("todos")
    if isinstance(todos, str):
        try:
            todos = json.loads(todos)
        except ValueError:
            raise ToolError("todos deve ser uma lista de {content, status}")
    if not isinstance(todos, list):
        raise ToolError("todos deve ser uma lista")
    clean = []
    for t in todos:
        if isinstance(t, str):
            t = {"content": t, "status": "pending"}
        status = t.get("status", "pending")
        if status not in ("pending", "in_progress", "completed"):
            status = "pending"
        clean.append({"content": str(t.get("content", "")).strip(), "status": status})
    if ctx.todos_cb:
        ctx.todos_cb(clean)
    marks = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
    return ToolResult("lista de tarefas atualizada:\n" + "\n".join(f"{marks[t['status']]} {t['content']}" for t in clean))


# ---------------------------------------------------------------- registro

def _schema(name, desc, props, required=()):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": list(required)}}}


S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}


def _p(base, desc):
    return dict(base, description=desc)


@dataclass
class Tool:
    name: str
    kind: str  # read | edit | exec | net
    run: callable
    schema: dict
    needs: tuple = ()  # 'vision', 'internet', 'playwright'


TOOLS = [
    Tool("bash", "exec", t_bash, _schema("bash",
         "Run a shell command in the working directory and return its output (stdout+stderr) and exit code. "
         f"Shell: {'PowerShell' if IS_WINDOWS else 'bash'}. Non-interactive: stdin is closed, so pass flags like -y. "
         "Each call starts a fresh shell in the working directory (use `cd dir && ...`). "
         "To start a server, watcher or any long-running process, use background=true (do NOT append `&` or use "
         "nohup): it returns an id at once, and process_output shows its logs. Then test it with a separate call, "
         "e.g. curl.",
         {"command": _p(S, "The command to run"),
          "timeout": _p(I, "Seconds before the command is killed (default from settings)"),
          "cwd": _p(S, "Directory to run in (default: working directory)"),
          "background": _p(B, "Start in background and return an id immediately")}, ["command"])),
    Tool("process_output", "read", t_process_output, _schema("process_output",
         "Read recent output of a background process started with bash(background=true).",
         {"id": _p(S, "Process id"), "tail_chars": _p(I, "How many trailing characters to return (default 8000)")}, ["id"])),
    Tool("process_kill", "exec", t_process_kill, _schema("process_kill", "Stop a background process.",
         {"id": _p(S, "Process id")}, ["id"])),
    Tool("process_list", "read", t_process_list, _schema("process_list", "List background processes.", {})),
    Tool("read_file", "read", t_read_file, _schema("read_file",
         "Read a text file with line numbers (also works for images: they are attached so you can see them). "
         "Use offset/limit for big files.",
         {"path": _p(S, "File path (absolute or relative to the working directory)"),
          "offset": _p(I, "First line, 1-based"), "limit": _p(I, "Max lines (default 2000)")}, ["path"])),
    Tool("write_file", "edit", t_write_file, _schema("write_file",
         "Create a file or overwrite it entirely. Parent folders are created. Prefer edit_file for small changes.",
         {"path": _p(S, "File path"), "content": _p(S, "Full file content")}, ["path", "content"])),
    Tool("edit_file", "edit", t_edit_file, _schema("edit_file",
         "Replace an exact snippet in a file. old_string must match the file exactly (including indentation) and be "
         "unique unless replace_all=true. Read the file first.",
         {"path": _p(S, "File path"), "old_string": _p(S, "Exact text to replace"),
          "new_string": _p(S, "Replacement text"), "replace_all": _p(B, "Replace every occurrence")},
         ["path", "old_string", "new_string"])),
    Tool("list_dir", "read", t_list_dir, _schema("list_dir", "Show a directory tree (ignores .git, node_modules, etc.).",
         {"path": _p(S, "Directory (default: working directory)"), "depth": _p(I, "Depth, default 2")})),
    Tool("glob", "read", t_glob, _schema("glob", "Find files by glob pattern, e.g. '**/*.py' or 'src/**/*.tsx'.",
         {"pattern": _p(S, "Glob pattern"), "path": _p(S, "Base directory (default: working directory)")}, ["pattern"])),
    Tool("grep", "read", t_grep, _schema("grep", "Search file contents with a regular expression (ripgrep syntax). "
         "Returns file:line:text.",
         {"pattern": _p(S, "Regex"), "path": _p(S, "File or directory (default: working directory)"),
          "glob": _p(S, "Only files matching this glob, e.g. '*.js'"), "ignore_case": _p(B, "Case insensitive")},
         ["pattern"])),
    Tool("view_image", "read", t_view_image, _schema("view_image",
         "Look at an image file or image URL. The image is attached to the conversation so you can see it.",
         {"path": _p(S, "Image path or http(s) URL")}, ["path"]), ("vision",)),
    Tool("screenshot", "read", t_screenshot, _schema("screenshot",
         "Take a screenshot of the user's whole screen and look at it.",
         {"delay": _p(I, "Seconds to wait before capturing (max 10)")}), ("vision",)),
    Tool("browser_screenshot", "net", t_browser_screenshot, _schema("browser_screenshot",
         "Open a URL in a headless Chromium, return a screenshot plus console errors. Great for checking web apps "
         "you are building (e.g. http://localhost:5173).",
         {"url": _p(S, "URL to open"), "full_page": _p(B, "Capture the whole page"),
          "width": _p(I, "Viewport width (1280)"), "height": _p(I, "Viewport height (800)"),
          "wait_ms": _p(I, "Extra wait after load")}, ["url"]), ("vision", "playwright")),
    Tool("web_fetch", "net", t_web_fetch, _schema("web_fetch", "Download a web page and return its text content.",
         {"url": _p(S, "http(s) URL")}, ["url"]), ("internet",)),
    Tool("web_search", "net", t_web_search, _schema("web_search", "Search the web (DuckDuckGo). Returns titles, URLs, snippets.",
         {"query": _p(S, "Search query"), "max_results": _p(I, "Default 8")}, ["query"]), ("internet",)),
    Tool("todo_write", "read", t_todo_write, _schema("todo_write",
         "Create/update your task list for multi-step work. Send the full list every time. "
         "Keep exactly one item in_progress while working.",
         {"todos": {"type": "array", "description": "Full task list", "items": {"type": "object", "properties": {
             "content": S, "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}},
             "required": ["content", "status"]}}}, ["todos"])),
]
TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def available_tools(vision, internet, mode, background=True):
    """background=False esconde as ferramentas de processo (enquanto não há processo em segundo plano)."""
    has_pw = playwright_available()
    out = []
    for t in TOOLS:
        if not background and t.name.startswith("process_"):
            continue
        if "vision" in t.needs and not vision:
            continue
        if "internet" in t.needs and not internet:
            continue
        if "playwright" in t.needs and not has_pw:
            continue
        if mode == "readonly" and t.kind in ("edit", "exec"):
            continue
        out.append(t)
    return out


DANGEROUS = [
    r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+(/|~|\$HOME|/\*|\.\.?)(\s|$)",
    r"\bmkfs(\.\w+)?\b", r"\bdd\b[^\n]*\bof=/dev/", r">\s*/dev/(sd|nvme|hd)", r"\b(shutdown|reboot|poweroff|halt)\b",
    r":\(\)\s*\{\s*:\|:&\s*\};:", r"\bchmod\s+-R\s+0?777\s+/(\s|$)", r"\bchown\s+-R\b[^\n]*\s/(\s|$)",
    r"\bsudo\b", r"\bgit\s+push\b[^\n]*(--force|-f)\b", r"\bgit\s+reset\s+--hard\b", r"\bgit\s+clean\s+-[a-z]*f",
    r"\bformat\s+[a-z]:", r"Remove-Item\b[^\n]*-Recurse[^\n]*\s[A-Za-z]:\\?(\s|$)", r"\bdiskpart\b",
    r"curl[^|\n]*\|\s*(sudo\s+)?(ba)?sh\b", r"wget[^|\n]*\|\s*(sudo\s+)?(ba)?sh\b",
]


def is_dangerous(command):
    return any(re.search(p, command or "", re.I) for p in DANGEROUS)


def needs_approval(tool, args, mode, workdir, always_allowed):
    """Devolve None (pode rodar), 'ask' (perguntar) ou 'deny' (proibido neste modo)."""
    if tool.name == "bash" and is_dangerous(args.get("command", "")):
        return "ask"  # mesmo no modo automático
    if tool.kind == "read":
        return None
    if mode == "readonly":
        return None if tool.kind == "net" else "deny"  # internet só lê: liberada, como diz o README
    if tool.name in always_allowed:
        return None
    if mode == "auto":
        return None
    if tool.kind == "edit":
        if mode == "edits":
            try:
                inside = is_inside(resolve_path(_FakeCtx(workdir), args.get("path")), workdir)
            except ToolError:
                inside = False
            return None if inside else "ask"
        return "ask"
    if tool.kind == "net":
        return None if mode == "edits" else "ask"
    return "ask"  # exec


class _FakeCtx:
    def __init__(self, workdir):
        self.workdir = Path(workdir)


def approval_preview(tool, args, workdir):
    """Texto/diff mostrado no pedido de aprovação."""
    try:
        if tool.name == "edit_file":
            path = resolve_path(_FakeCtx(workdir), args.get("path"))
            text = path.read_text("utf-8", "replace")
            old_s, new_s = args.get("old_string", ""), args.get("new_string", "")
            new_text = text.replace(old_s, new_s) if args.get("replace_all") else text.replace(old_s, new_s, 1)
            return _diff(text, new_text, path)
        if tool.name == "write_file":
            path = resolve_path(_FakeCtx(workdir), args.get("path"))
            old = path.read_text("utf-8", "replace") if path.is_file() else ""
            return _diff(old, args.get("content", ""), path)
    except Exception:
        pass
    return ""
