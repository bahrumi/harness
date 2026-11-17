"""Configurações persistidas em data/settings.json."""
import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("HARNESS_DATA", ROOT / "data")).resolve()
STATIC_DIR = ROOT / "static"

MODES = ("readonly", "ask", "edits", "auto")


def _default_ollama_url():
    host = os.environ.get("OLLAMA_HOST", "").strip()
    if not host:
        return "http://127.0.0.1:11434"
    if host.startswith("0.0.0.0"):
        host = host.replace("0.0.0.0", "127.0.0.1", 1)
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    if host.count(":") < 2:  # sem porta
        host += ":11434"
    return host


DEFAULTS = {
    "backend": "local",  # local (llama.cpp gerenciado pelo harness) | ollama | openai (servidor já rodando)
    "local_model": "",  # id do catálogo (harness/catalog.py) usado no modo local
    "llama_server": "",  # caminho de um llama-server próprio (vazio = o instalado pelo harness ou o do PATH)
    "llama_args": "",  # opções extras para o llama-server (ex.: --rpc 192.168.0.20:50052)
    "ollama_url": _default_ollama_url(),
    "openai_url": "http://127.0.0.1:8080/v1",  # servidor compatível com OpenAI
    "openai_key": "",  # chave, se o servidor pedir (a maioria dos locais não pede)
    "model": "",
    "workdir": str(Path.home()),
    "mode": "ask",  # readonly | ask | edits | auto
    "num_ctx": 32768,
    "temperature": None,  # None = padrão do modelo
    "think": True,
    "max_steps": 100,
    "command_timeout": 180,
    "internet": True,
    "max_image_side": 1568,
    "keep_images": 4,  # quantas imagens recentes continuam no contexto
    "auto_continue": 3,  # quantas vezes seguidas pedir para o modelo continuar quando ele para no meio
    "auto_compact": True,  # resumir a conversa antes de estourar o contexto
    "compact_at": 75,  # % da janela de contexto que dispara o resumo
    "keep_alive": "30m",
    "extra_prompt": "",
    "think_budget": 2000,  # tokens de raciocínio por passo antes de cortar e refazer sem raciocínio (0 = sem limite)
    "loop_guard": True,  # não repetir a mesma chamada de ferramenta quando nada mudou
    "verify_edits": True,  # checar a sintaxe do arquivo depois de cada edição
    "lean_tools": True,  # esconder ferramentas que não servem no momento
    "focus_guard": True,  # lembrar o objetivo quando o modelo se perde (erros seguidos, passos sem progresso)
    "verify_before_done": True,  # pedir para testar quando o modelo alterou código e quer encerrar sem rodar nada
    "user_name": "",  # usado na saudação da tela inicial
}

_TYPES = {
    "num_ctx": int, "max_steps": int, "command_timeout": int, "max_image_side": int,
    "keep_images": int, "think": bool, "internet": bool, "auto_compact": bool, "compact_at": int, "auto_continue": int,
    "think_budget": int, "loop_guard": bool, "verify_edits": bool, "lean_tools": bool,
    "focus_guard": bool, "verify_before_done": bool,
}


def _to_bool(value):
    """bool("false") é True em Python; aqui "false", "0", "não"... viram False."""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "não", "nao")
    return bool(value)


class Settings:
    def __init__(self, path=None):
        self.path = Path(path) if path else DATA_DIR / "settings.json"
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                self._data.update({k: v for k, v in saved.items() if k in DEFAULTS})
                if "backend" not in saved:
                    self._data["backend"] = "ollama"  # instalação de antes do modo local: continua no Ollama
            except (OSError, ValueError):
                pass

    def __getitem__(self, key):
        with self._lock:
            return self._data[key]

    def all(self):
        with self._lock:
            return dict(self._data)

    def update(self, changes):
        clean = {}
        for key, value in changes.items():
            if key not in DEFAULTS:
                continue
            if key == "mode" and value not in MODES:
                raise ValueError(f"modo inválido: {value}")
            if key == "temperature":
                value = None if value in (None, "") else float(value)
            elif key in _TYPES and value is not None:
                value = _to_bool(value) if _TYPES[key] is bool else _TYPES[key](value)
            if key == "workdir":
                p = Path(str(value)).expanduser()
                if not p.is_dir():
                    raise ValueError(f"pasta não existe: {p}")
                value = str(p.resolve())
            if key == "backend" and value not in ("local", "ollama", "openai"):
                raise ValueError(f"backend inválido: {value}")
            if key in ("ollama_url", "openai_url"):
                value = str(value).rstrip("/")
            clean[key] = value
        with self._lock:
            self._data.update(clean)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
            return dict(self._data)
