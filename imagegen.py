"""Geração de imagens pelo ComfyUI local (E12). Só stdlib.

O ComfyUI roda na própria máquina (`python main.py --listen 127.0.0.1 --lowvram`) e o harness fala com ele só por
loopback, sem proxies das variáveis de ambiente e sem seguir redirecionamentos: não é uma saída nova para a internet.
`COMFYUI_URL` (padrão http://127.0.0.1:8188) que não seja loopback é recusada.

Fluxo de uma geração (`generate`): o servidor descarrega os modelos do Ollama da VRAM (`before`), manda o grafo (o
txt2img padrão, ou o fluxo personalizado do `imagegen_workflow.json`) para `POST /prompt`, acompanha `GET
/history/<id>` até a imagem sair, baixa por `GET /view` e confere o conteúdo (PNG/JPEG/WebP, `web.image_info`). No fim,
sempre (sucesso, erro, tempo esgotado ou navegador fechado), `POST /free` devolve a VRAM ao Ollama. Navegador fechado:
`POST /interrupt` (e o pedido sai da fila) antes.
"""
import datetime
import ipaddress
import json
import os
import random
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import web

COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
# Fluxo personalizado (formato API exportado do ComfyUI). Fica fora do git e longe das tools (agent.protected_paths).
WORKFLOW_FILE = Path(os.environ.get("IMAGEGEN_WORKFLOW") or Path(__file__).parent / "imagegen_workflow.json")
OUTPUT_DIR = "imagens-geradas"              # dentro da pasta de trabalho da sessão
IMAGE_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.(?:png|jpe?g|webp)$")
MIN_SIDE, MAX_SIDE, SIDE_STEP = 512, 1536, 64
MAX_PROMPT = 2000
MAX_SEED = 2 ** 64 - 1                      # o KSampler aceita 0..0xffffffffffffffff
MAX_IMAGE_BYTES = 50_000_000
POLL_INTERVAL = 1.0
REQUEST_TIMEOUT = 30
MARKERS = ("prompt", "negative_prompt", "width", "height", "seed", "steps", "cfg", "checkpoint")
MARKER_RE = re.compile(r"\{\{\s*([A-Za-z_]+)\s*\}\}")
DEFAULT_NEGATIVE = ("lowres, blurry, (worst quality:1.4), (low quality:1.4), jpeg artifacts, watermark, text, signature, "
                    "username, bad anatomy, bad hands, extra fingers, missing fingers, deformed, disfigured")
START_HINT = "Inicie o ComfyUI com `python main.py --listen 127.0.0.1 --lowvram` (veja o README)."


class ImageGenError(Exception):
    """Falha da geração, com uma mensagem clara em português (vai para o modelo como `Erro: …`)."""


class Cancelled(Exception):
    """O navegador saiu no meio da geração: o pedido foi interrompido no ComfyUI."""


def check_url(url: str) -> str:
    """A URL do ComfyUI, se for http(s) em loopback (127.0.0.0/8, ::1 ou localhost); senão ImageGenError."""
    parts = urllib.parse.urlsplit(str(url or "").strip())
    host = (parts.hostname or "").lower()
    ok = parts.scheme in ("http", "https") and not parts.username and not parts.password
    if ok and host != "localhost":
        try:
            ok = ipaddress.ip_address(host).is_loopback
        except ValueError:
            ok = False
    if not ok:
        raise ImageGenError(f"COMFYUI_URL precisa apontar para o ComfyUI nesta máquina (http://127.0.0.1:porta); "
                            f"recusei {url!r}: o harness não manda prompts para outro computador")
    try:
        parts.port
    except ValueError:
        raise ImageGenError(f"COMFYUI_URL com porta inválida: {url!r}") from None
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Um redirecionamento poderia levar a outro host: vira erro (o ComfyUI não redireciona a API)."""

    def redirect_request(self, *args, **kwargs):
        return None


# Local: sem proxies das variáveis de ambiente (como o opener do Ollama) e sem seguir redirecionamentos.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class ComfyHTTPError(ImageGenError):
    def __init__(self, status, body):
        self.status, self.body = status, body
        super().__init__(f"o ComfyUI respondeu {status}")


def _short(text, n=300) -> str:
    text = " ".join(str(text or "").split())
    return text[:n] + ("…" if len(text) > n else "")


class ComfyClient:
    """Cliente mínimo da API HTTP do ComfyUI (a mesma que a interface web dele usa)."""

    def __init__(self, base: str = None, timeout: float = REQUEST_TIMEOUT):
        self.base = check_url(base or COMFYUI_URL)
        self.timeout = timeout

    def _open(self, path, body=None, limit=2_000_000) -> bytes:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json"} if body is not None else {})
        try:
            with _opener.open(req, timeout=self.timeout) as resp:
                out = resp.read(limit + 1)
        except urllib.error.HTTPError as e:
            try:
                detail = e.read(200_000).decode("utf-8", "replace")
            except OSError:
                detail = ""
            raise ComfyHTTPError(e.code, detail) from None
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise ImageGenError(f"o ComfyUI não está acessível em {self.base} ({reason}). {START_HINT}") from None
        if len(out) > limit:
            raise ImageGenError(f"resposta grande demais do ComfyUI ({path.split('?')[0]})")
        return out

    def _json(self, path, body=None):
        raw = self._open(path, body)
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError:
            raise ImageGenError(f"o ComfyUI devolveu algo que não é JSON em {path.split('?')[0]}") from None

    def ping(self):
        """Confere se o ComfyUI responde (GET /queue, barato), antes de tirar o modelo do Ollama da VRAM."""
        self._json("/queue")

    def checkpoints(self) -> list:
        """Nomes dos checkpoints (models/checkpoints). GET /models/checkpoints; em versões antigas sem essa rota,
        a lista do nó CheckpointLoaderSimple em /object_info."""
        try:
            names = self._json("/models/checkpoints")
            if isinstance(names, list):
                return sorted({str(n) for n in names if isinstance(n, str)})
        except ComfyHTTPError:
            pass
        info = self._json("/object_info/CheckpointLoaderSimple") or {}
        try:
            spec = info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"]
        except (KeyError, TypeError):
            raise ImageGenError("não consegui ler a lista de checkpoints do ComfyUI") from None
        opts = spec[0] if isinstance(spec, list) and spec else []
        if opts == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):     # formato novo: ["COMBO", {"options": [...]}]
            opts = spec[1].get("options", [])
        return sorted({str(n) for n in opts if isinstance(n, str)}) if isinstance(opts, list) else []

    def submit(self, graph: dict, client_id: str) -> str:
        try:
            out = self._json("/prompt", {"prompt": graph, "client_id": client_id})
        except ComfyHTTPError as e:
            raise ImageGenError(prompt_error(e.body)) from None
        pid = out.get("prompt_id") if isinstance(out, dict) else None
        if not isinstance(pid, str) or not pid:
            raise ImageGenError("o ComfyUI não devolveu o prompt_id do pedido")
        bad = out.get("node_errors")
        if isinstance(bad, dict) and bad:
            raise ImageGenError(prompt_error(json.dumps(out)))
        return pid

    def history(self, pid: str):
        out = self._json("/history/" + urllib.parse.quote(pid, safe=""))
        entry = out.get(pid) if isinstance(out, dict) else None
        return entry if isinstance(entry, dict) else None

    def view(self, image: dict) -> bytes:
        q = urllib.parse.urlencode({"filename": image.get("filename", ""), "subfolder": image.get("subfolder", ""),
                                    "type": image.get("type", "output")})
        return self._open("/view?" + q, limit=MAX_IMAGE_BYTES)

    def free(self):
        self._open("/free", {"unload_models": True, "free_memory": True})

    def interrupt(self, pid: str = None):
        """Para a execução deste pedido (se estiver rodando) e o tira da fila (se ainda estiver esperando)."""
        self._open("/interrupt", {"prompt_id": pid} if pid else {})
        if pid:
            self._open("/queue", {"delete": [pid]})


def prompt_error(body: str) -> str:
    """A resposta 400 do POST /prompt ({"error": {...}, "node_errors": {id: {"errors": [...], "class_type"}}}) em
    uma frase para o modelo."""
    try:
        data = json.loads(body)
    except ValueError:
        return "o ComfyUI recusou o fluxo: " + (_short(body) or "erro sem detalhes")
    data = data if isinstance(data, dict) else {}
    parts = []
    err = data.get("error")
    if isinstance(err, dict):
        parts.append(_short(err.get("message") or err.get("type") or "", 150))
    elif err:
        parts.append(_short(err, 150))
    nodes = data.get("node_errors") if isinstance(data.get("node_errors"), dict) else {}
    for nid, n in list(nodes.items())[:3]:
        for e in (n.get("errors") or [])[:2] if isinstance(n, dict) else []:
            if isinstance(e, dict):
                parts.append(f"nó {nid} ({n.get('class_type', '?')}): {_short(e.get('message'), 120)}"
                             + (f" ({_short(e.get('details'), 200)})" if e.get("details") else ""))
    text = "o ComfyUI recusou o fluxo: " + ("; ".join(p for p in parts if p) or "erro sem detalhes")
    if "ckpt_name" in text or "checkpoint" in text.lower():
        text += (". O checkpoint configurado não existe no ComfyUI: avise o usuário para escolher um checkpoint "
                 "instalado no painel ⚙ (Geração de imagens); você não consegue corrigir isso")
    return text


def _execution_error(entry: dict) -> str:
    msgs = (entry.get("status") or {}).get("messages") or []
    for m in msgs:
        if isinstance(m, (list, tuple)) and len(m) == 2 and isinstance(m[1], dict):
            if m[0] == "execution_error":
                d = m[1]
                return (f"a geração falhou no ComfyUI (nó {d.get('node_id', '?')}, {d.get('node_type', '?')}): "
                        f"{_short(d.get('exception_message') or d.get('exception_type'), 400)}")
            if m[0] == "execution_interrupted":
                return "a geração foi interrompida no ComfyUI"
    return "a geração falhou no ComfyUI (sem detalhes no histórico)"


def output_image(entry: dict):
    """A imagem de saída de uma entrada do /history (a de um SaveImage, `type` "output"; senão a primeira que houver),
    None se ainda não há, ou ImageGenError se a execução falhou ou terminou sem imagem."""
    status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
    if status.get("status_str") == "error":
        raise ImageGenError(_execution_error(entry))
    found = []
    for out in (entry.get("outputs") or {}).values():
        for img in (out.get("images") or []) if isinstance(out, dict) else []:
            if isinstance(img, dict) and isinstance(img.get("filename"), str):
                found.append(img)
    found.sort(key=lambda i: i.get("type") != "output")
    if found:
        return found[0]
    if status.get("completed") or status.get("status_str") == "success":
        raise ImageGenError("o fluxo terminou sem imagem de saída (o fluxo precisa de um nó SaveImage)")
    return None


def build_graph(p: dict) -> dict:
    """Grafo txt2img padrão (formato API) para checkpoints completos (SD 1.5/SDXL)."""
    return {
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": p["checkpoint"]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": p["prompt"], "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": p["negative_prompt"], "clip": ["4", 1]}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": p["width"], "height": p["height"], "batch_size": 1}},
        "3": {"class_type": "KSampler", "inputs": {"seed": p["seed"], "steps": p["steps"], "cfg": p["cfg"],
                                                   "sampler_name": p["sampler"], "scheduler": p["scheduler"],
                                                   "denoise": 1.0, "model": ["4", 0], "positive": ["6", 0],
                                                   "negative": ["7", 0], "latent_image": ["5", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "harness", "images": ["8", 0]}},
    }


def fill_workflow(workflow, p: dict, used: set = None):
    """Troca os marcadores {{prompt}}, {{width}}… nos textos do fluxo (já lido do JSON: o escape fica por conta do
    json.dumps na hora de mandar). Um texto que é exatamente o marcador vira o valor com o tipo dele (número continua
    número); dentro de um texto maior, entra como texto. Marcador desconhecido: ImageGenError."""
    used = set() if used is None else used

    def one(m):
        name = m.group(1)
        if name not in MARKERS:
            raise ImageGenError(f"o fluxo personalizado tem um marcador desconhecido: {{{{{name}}}}} "
                                f"(conhecidos: {', '.join('{{' + k + '}}' for k in MARKERS)})")
        used.add(name)
        return str(p[name])

    def walk(v):
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, str):
            whole = MARKER_RE.fullmatch(v.strip())
            if whole and whole.group(1) in MARKERS:
                used.add(whole.group(1))
                return p[whole.group(1)]
            return MARKER_RE.sub(one, v)
        return v
    return walk(workflow)


def load_workflow(path: Path = None):
    """O fluxo personalizado (dict no formato API), ou None se o arquivo não existe."""
    path = Path(path or WORKFLOW_FILE)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise ImageGenError(f"não consegui ler o fluxo personalizado {path.name}: {e}") from None
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise ImageGenError(f"o fluxo personalizado {path.name} não é um JSON válido: {e}") from None
    if isinstance(data, dict) and isinstance(data.get("nodes"), list):
        raise ImageGenError(f"{path.name} está no formato da interface do ComfyUI; exporte com \"Export (API)\"")
    if not isinstance(data, dict) or not data or not all(isinstance(n, dict) and "class_type" in n for n in data.values()):
        raise ImageGenError(f"{path.name} não está no formato API do ComfyUI (um objeto de nós com class_type)")
    return data


def make_graph(p: dict, workflow_path: Path = None):
    """(grafo, marcadores usados, personalizado?)."""
    custom = load_workflow(workflow_path)
    if custom is None:
        return build_graph(p), set(MARKERS), False
    used = set()
    graph = fill_workflow(custom, p, used)
    if "prompt" not in used:
        raise ImageGenError("o fluxo personalizado não tem o marcador {{prompt}}: não há onde pôr o pedido")
    return graph, used, True


def _int(args, key, default, lo, hi, multiple=1):
    v = args.get(key)
    if v is None or v == "":
        return default
    if isinstance(v, str) and re.fullmatch(r"\s*-?\d+\s*", v):
        v = int(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int):
        raise ImageGenError(f"{key} precisa ser um número inteiro")
    if not lo <= v <= hi:
        raise ImageGenError(f"{key} precisa estar entre {lo} e {hi}")
    if v % multiple:
        raise ImageGenError(f"{key} precisa ser múltiplo de {multiple} (ex.: {round(v / multiple) * multiple})")
    return v


def parse_args(args: dict, cfg: dict) -> dict:
    """Argumentos da tool generate_image + as configurações (settings.json) -> parâmetros da geração."""
    if not isinstance(args, dict):
        raise ImageGenError("argumentos inválidos")
    prompt = args.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ImageGenError("informe o prompt (a descrição da imagem, em inglês)")
    if len(prompt) > MAX_PROMPT:
        raise ImageGenError(f"prompt longo demais (máximo {MAX_PROMPT} caracteres)")
    neg = args.get("negative_prompt")
    if neg is not None and not isinstance(neg, str):
        raise ImageGenError("negative_prompt precisa ser um texto")
    if neg and len(neg) > MAX_PROMPT:
        raise ImageGenError(f"negative_prompt longo demais (máximo {MAX_PROMPT} caracteres)")
    checkpoint = str(cfg.get("checkpoint") or "")
    if not checkpoint:
        raise ImageGenError("nenhum checkpoint escolhido: avise o usuário para escolher um no painel ⚙ "
                            "(Geração de imagens); você não consegue corrigir isso")
    return {
        "prompt": " ".join(prompt.split()),
        "negative_prompt": " ".join(neg.split()) if neg and neg.strip() else DEFAULT_NEGATIVE,
        "width": _int(args, "width", cfg["width"], MIN_SIDE, MAX_SIDE, SIDE_STEP),
        "height": _int(args, "height", cfg["height"], MIN_SIDE, MAX_SIDE, SIDE_STEP),
        "seed": _int(args, "seed", random.randint(0, 2 ** 32 - 1), 0, MAX_SEED),
        "steps": cfg["steps"], "cfg": cfg["cfg"], "sampler": cfg["sampler"], "scheduler": cfg["scheduler"],
        "checkpoint": checkpoint,
    }


def generate(p: dict, client: ComfyClient, cancelled=lambda: False, before=None, timeout: float = 300,
             poll: float = POLL_INTERVAL, sleep=time.sleep, workflow_path: Path = None):
    """Gera uma imagem. Devolve (bytes, (tipo, largura, altura), marcadores usados, personalizado?).

    `before()` roda depois de conferir que o ComfyUI responde e antes de mandar o pedido (o servidor tira os modelos
    do Ollama da VRAM). `cancelled()` é consultado a cada volta: se o navegador saiu, interrompe e levanta Cancelled.
    O POST /free roda sempre no fim, mesmo em erro."""
    graph, used, custom = make_graph(p, workflow_path)
    client.ping()                                     # fora do ar: erro claro, sem descarregar o Ollama à toa
    if before is not None:
        before()
    pid = None
    try:
        if cancelled():
            raise Cancelled()
        pid = client.submit(graph, uuid.uuid4().hex)
        deadline = time.monotonic() + timeout
        while True:
            if cancelled():
                _quiet(client.interrupt, pid)
                raise Cancelled()
            entry = client.history(pid)
            img = output_image(entry) if entry else None
            if img:
                break
            if time.monotonic() >= deadline:
                _quiet(client.interrupt, pid)
                raise ImageGenError(f"a geração passou de {int(timeout)} s e foi interrompida (a GPU pode estar "
                                    "ocupada, ou o fluxo é pesado demais; tente uma imagem menor)")
            sleep(poll)
        data = client.view(img)
        info = web.image_info(data)
        if not info or info[0] not in IMAGE_EXT:
            raise ImageGenError("o ComfyUI devolveu um arquivo que não é PNG, JPEG nem WebP")
        return data, info, used, custom
    finally:
        _quiet(client.free)


def _quiet(fn, *args):
    try:
        fn(*args)
    except ImageGenError:
        pass


def slug(text: str, n: int = 40) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", text)
    out = ""
    for w in words:
        if len(out) + len(w) + 1 > n:
            break
        out = f"{out}-{w}" if out else w
    return out or "imagem"


def file_name(prompt: str, ext: str, now=None) -> str:
    now = now or datetime.datetime.now()
    return f"{now:%Y%m%d-%H%M%S}-{slug(prompt)}{ext}"


def write_new(path: Path, data: bytes) -> Path:
    """Grava sem sobrescrever nem seguir links: se o nome existe, tenta -2, -3…"""
    path.parent.mkdir(parents=True, exist_ok=True)
    stem, ext = path.stem, path.suffix
    for i in range(1, 100):
        p = path if i == 1 else path.with_name(f"{stem}-{i}{ext}")
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return p
    raise ImageGenError("não consegui escolher um nome livre para a imagem")
