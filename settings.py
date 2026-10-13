"""Configurações do servidor que valem para tudo (inclusive o proxy de imagens): settings.json local, fora do git.

  tor           pesquisas, leitura de páginas e imagens pelo Tor (padrão: ligado; TOR=0 muda o padrão)
  tor_commands  run_command sob torsocks quando o Tor está ligado (padrão: desligado)

O arquivo é lido a cada uso (pode ser editado à mão); campos ausentes ou inválidos no arquivo valem o padrão.
"""
import json
import os
import tempfile
import threading
from pathlib import Path

KEYS = ("tor", "tor_commands")


class SettingsError(Exception):
    pass


class Settings:
    def __init__(self, path, default_tor: bool = True, socks: str = "127.0.0.1:9050"):
        self.path = Path(path)
        self.socks = socks                       # vem de TOR_SOCKS; não é gravado no arquivo
        self.defaults = {"tor": bool(default_tor), "tor_commands": False}
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        return {k: data[k] if isinstance(data.get(k), bool) else self.defaults[k] for k in KEYS}

    def get(self) -> dict:
        return self._read()

    @property
    def tor(self) -> bool:
        return self._read()["tor"]

    @property
    def tor_commands(self) -> bool:
        return self._read()["tor_commands"]

    def update(self, changes) -> dict:
        if not isinstance(changes, dict):
            raise SettingsError("corpo inválido (esperava um objeto JSON)")
        unknown = [k for k in changes if k not in KEYS]
        if unknown:
            raise SettingsError(f"configuração desconhecida: {', '.join(map(str, unknown))}")
        for k, v in changes.items():
            if not isinstance(v, bool):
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
