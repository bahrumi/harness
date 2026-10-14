"""Configurações do servidor que valem para tudo (inclusive o proxy de imagens): settings.json local, fora do git.

  tor           pesquisas, leitura de páginas e imagens pelo Tor (padrão: ligado; TOR=0 muda o padrão)
  tor_commands  run_command sob torsocks quando o Tor está ligado (padrão: desligado)
  safe_search   busca segura (SafeSearch) no DuckDuckGo e no Bing (padrão: ligada; desligada = sem filtro)
  sampling      opções de amostragem mandadas ao Ollama no chat (padrão: {} = não manda nada, vale o Modelfile)

O arquivo é lido a cada uso (pode ser editado à mão); campos ausentes ou inválidos no arquivo valem o padrão.
"""
import json
import os
import tempfile
import threading
from pathlib import Path

KEYS = ("tor", "tor_commands", "safe_search")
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
        self.defaults = {"tor": bool(default_tor), "tor_commands": False, "safe_search": True}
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
    def safe_search(self) -> bool:
        return self._read()["safe_search"]

    @property
    def sampling(self) -> dict:
        return self._read()["sampling"]

    def update(self, changes) -> dict:
        if not isinstance(changes, dict):
            raise SettingsError("corpo inválido (esperava um objeto JSON)")
        unknown = [k for k in changes if k not in KEYS and k != "sampling"]
        if unknown:
            raise SettingsError(f"configuração desconhecida: {', '.join(map(str, unknown))}")
        changes = dict(changes)
        for k, v in changes.items():
            if k == "sampling":
                changes[k] = parse_sampling(v)          # substitui o objeto inteiro
            elif not isinstance(v, bool):
                raise SettingsError(f"{k} precisa ser true ou false")
        with self._lock:
            data = {**self._read(), **changes}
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
