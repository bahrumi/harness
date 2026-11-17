"""Configurações do servidor que valem para tudo (inclusive o proxy de imagens): settings.json local, fora do git.

  tor           pesquisas, leitura de páginas e imagens pelo Tor (padrão: ligado; TOR=0 muda o padrão)
  tor_commands  run_command sob torsocks quando o Tor está ligado (padrão: desligado)
  web           internet do agente (busca, páginas, imagens): desligada = nada sai para a internet (padrão: ligada)
  safe_search   busca segura (SafeSearch) no DuckDuckGo e no Bing (padrão: ligada; desligada = sem filtro)
  prospect      prospecção de clientes (E14): tools salvar_lead/buscar_leads e o catálogo no prompt (padrão: desligada)
  sampling      opções de amostragem mandadas ao Ollama no chat (padrão: {} = não manda nada, vale o Modelfile)
  imagegen      geração de imagens pelo ComfyUI local (E12): enabled (padrão: desligado), checkpoint, width/height,
                steps, cfg, sampler, scheduler, timeout (veja IMAGEGEN)

O arquivo é lido a cada uso (pode ser editado à mão); campos ausentes ou inválidos no arquivo valem o padrão.
"""
import json
import os
import re
import tempfile
import threading
from pathlib import Path

KEYS = ("tor", "tor_commands", "safe_search", "web", "prospect")
# chave -> (mínimo, máximo, só inteiro)
SAMPLING = {
    "temperature": (0, 2, False),
    "top_p": (0, 1, False),
    "top_k": (1, 200, True),
    "min_p": (0, 1, False),
    "presence_penalty": (0, 2, False),
    "repeat_penalty": (0.5, 2, False),
    "repeat_last_n": (-1, 8192, True),
}
# Recomendações da Qwen para o Qwen3 (para a interface oferecer como atalho; nada disso é aplicado sozinho).
SAMPLING_PRESETS = {
    "think": {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0},
    "no_think": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0},
}


class SettingsError(Exception):
    pass


# Geração de imagens (E12): chave -> (padrão, validador). O PUT mescla com o que já está gravado.
CKPT_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,255}$")
NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")


def _ig_int(lo, hi, multiple=1):
    def check(key, v):
        if isinstance(v, bool) or not isinstance(v, int):
            raise SettingsError(f"imagegen.{key} precisa ser um número inteiro")
        if not lo <= v <= hi:
            raise SettingsError(f"imagegen.{key} precisa estar entre {lo} e {hi}")
        if v % multiple:
            raise SettingsError(f"imagegen.{key} precisa ser múltiplo de {multiple}")
        return v
    return check


def _ig_number(lo, hi):
    def check(key, v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
            raise SettingsError(f"imagegen.{key} precisa ser um número")
        if not lo <= v <= hi:
            raise SettingsError(f"imagegen.{key} precisa estar entre {lo} e {hi}")
        return v
    return check


def _ig_bool(key, v):
    if not isinstance(v, bool):
        raise SettingsError(f"imagegen.{key} precisa ser true ou false")
    return v


def _ig_checkpoint(key, v):
    bad = not isinstance(v, str) or (v and (not CKPT_RE.match(v) or v.startswith(("/", "\\"))
                                            or ".." in re.split(r"[\\/]", v)))
    if bad:
        raise SettingsError("imagegen.checkpoint precisa ser o nome de um checkpoint do ComfyUI "
                            "(ex.: sd_xl_base_1.0.safetensors)")
    return v


def _ig_name(key, v):
    if not isinstance(v, str) or not NAME_RE.match(v):
        raise SettingsError(f"imagegen.{key} precisa ser um nome do ComfyUI (letras minúsculas, números e _)")
    return v


IMAGEGEN = {
    "enabled": (False, _ig_bool),
    "checkpoint": ("", _ig_checkpoint),
    "width": (1024, _ig_int(512, 1536, 64)),
    "height": (1024, _ig_int(512, 1536, 64)),
    "steps": (25, _ig_int(1, 100)),
    "cfg": (6.5, _ig_number(1, 30)),
    "sampler": ("dpmpp_2m", _ig_name),
    "scheduler": ("karras", _ig_name),
    "timeout": (300, _ig_int(30, 1800)),
}


def parse_imagegen(value, current: dict) -> dict:
    """Valida as mudanças em `imagegen` (objeto parcial) e devolve o objeto inteiro, mesclado com o atual."""
    if not isinstance(value, dict):
        raise SettingsError("imagegen precisa ser um objeto")
    unknown = [k for k in value if k not in IMAGEGEN]
    if unknown:
        raise SettingsError(f"opção de geração de imagens desconhecida: {', '.join(map(str, unknown))}")
    return {**current, **{k: IMAGEGEN[k][1](k, v) for k, v in value.items()}}


def _imagegen_from_file(value) -> dict:
    """Do arquivo: o que faltar ou for inválido vale o padrão, chave por chave."""
    out = {k: d for k, (d, _) in IMAGEGEN.items()}
    for k, v in (value.items() if isinstance(value, dict) else ()):
        if k in IMAGEGEN:
            try:
                out[k] = IMAGEGEN[k][1](k, v)
            except SettingsError:
                pass
    return out


def _sampling_value(key, v):
    """Valor validado, ou SettingsError. None = não mandar (vale o Modelfile)."""
    lo, hi, integer = SAMPLING[key]
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or (integer and not isinstance(v, int)):
        raise SettingsError(f"sampling.{key} precisa ser {'um número inteiro' if integer else 'um número'} (ou null)")
    if not lo <= v <= hi:
        raise SettingsError(f"sampling.{key} precisa estar entre {lo} e {hi}")
    return v


def parse_sampling(value) -> dict:
    """Valida o objeto `sampling` inteiro; chaves com null somem (não são mandadas)."""
    if not isinstance(value, dict):
        raise SettingsError("sampling precisa ser um objeto")
    unknown = [k for k in value if k not in SAMPLING]
    if unknown:
        raise SettingsError(f"opção de amostragem desconhecida: {', '.join(map(str, unknown))}")
    out = {k: _sampling_value(k, v) for k, v in value.items()}
    return {k: v for k, v in out.items() if v is not None}


def _sampling_from_file(value) -> dict:
    """Do arquivo (pode ter sido editado à mão): o que for inválido é ignorado, chave por chave."""
    out = {}
    for k, v in (value.items() if isinstance(value, dict) else ()):
        try:
            if k in SAMPLING and _sampling_value(k, v) is not None:
                out[k] = v
        except SettingsError:
            pass
    return out


class Settings:
    def __init__(self, path, default_tor: bool = True, socks: str = "127.0.0.1:9050"):
        self.path = Path(path)
        self.socks = socks                       # vem de TOR_SOCKS; não é gravado no arquivo
        self.defaults = {"tor": bool(default_tor), "tor_commands": False, "safe_search": True, "web": True,
                         "prospect": False}
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        out = {k: data[k] if isinstance(data.get(k), bool) else self.defaults[k] for k in KEYS}
        out["sampling"] = _sampling_from_file(data.get("sampling"))
        out["imagegen"] = _imagegen_from_file(data.get("imagegen"))
        return out

    def get(self) -> dict:
        return self._read()

    @property
    def tor(self) -> bool:
        return self._read()["tor"]

    @property
    def tor_commands(self) -> bool:
        return self._read()["tor_commands"]

    @property
    def web(self) -> bool:
        return self._read()["web"]

    @property
    def safe_search(self) -> bool:
        return self._read()["safe_search"]

    @property
    def prospect(self) -> bool:
        return self._read()["prospect"]

    @property
    def sampling(self) -> dict:
        return self._read()["sampling"]

    @property
    def imagegen(self) -> dict:
        return self._read()["imagegen"]

    def update(self, changes) -> dict:
        if not isinstance(changes, dict):
            raise SettingsError("corpo inválido (esperava um objeto JSON)")
        unknown = [k for k in changes if k not in KEYS and k not in ("sampling", "imagegen")]
        if unknown:
            raise SettingsError(f"configuração desconhecida: {', '.join(map(str, unknown))}")
        changes = dict(changes)
        for k, v in changes.items():
            if k == "sampling":
                changes[k] = parse_sampling(v)          # substitui o objeto inteiro
            elif k == "imagegen":
                parse_imagegen(v, {})                   # valida já (mescla com o gravado abaixo, com a trava)
            elif not isinstance(v, bool):
                raise SettingsError(f"{k} precisa ser true ou false")
        with self._lock:
            current = self._read()
            if "imagegen" in changes:
                changes["imagegen"] = parse_imagegen(changes["imagegen"], current["imagegen"])
            data = {**current, **changes}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                    f.write("\n")
                os.replace(tmp, self.path)       # escrita atômica: nunca fica um arquivo pela metade
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        return data
