"""Perfis do modelo: uma pasta por perfil, com dois arquivos independentes.

profiles/<nome>/avatar.png       foto, só para a interface (nunca vai para o modelo)
profiles/<nome>/personality.md   personalidade: o ÚNICO texto do perfil que o modelo recebe
profiles/<nome>/model.txt        (opcional) nome do modelo do Ollama que este perfil usa; sem o arquivo vale o padrão
profiles/<nome>/vision_model.txt (opcional) modelo de imagem: vê as imagens e as descreve para o agente (E8)

(avatar_original.* guarda a foto original reduzida, só para reabrir o editor de recorte.)
O nome da pasta é o nome do perfil. Dá para editar os arquivos à mão: o servidor lê a personalidade a cada mensagem.
"""
import base64
import re
import shutil
from pathlib import Path

import web

MAX_PERSONALITY = 20_000
MAX_IMAGE_BYTES = 1_500_000
NAME_RE = re.compile(r"^\w[\w .\-]{0,39}$")
MODEL_RE = re.compile(r"^\w[\w.:/@+\-]{0,199}$")      # ex.: qwen3:8b, hf.co/user/repo:Q4_K_M
DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$")
KEEP = object()   # "não mexer" (diferente de None, que remove)


class ProfileError(Exception):
    pass


def _image_from_data_url(data_url: str):
    m = DATA_URL_RE.match(data_url) if isinstance(data_url, str) else None
    if not m:
        raise ProfileError("imagem inválida (use PNG, JPEG ou WebP)")
    try:
        raw = base64.b64decode(m.group(2), validate=True)
    except ValueError:
        raise ProfileError("imagem inválida") from None
    info = web.image_info(raw)
    if len(raw) > MAX_IMAGE_BYTES or not info or info[0] not in ("image/png", "image/jpeg", "image/webp"):
        raise ProfileError("imagem inválida ou grande demais")
    return raw, {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}[info[0]]


class Profiles:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def _dir(self, pid) -> Path:
        pid = (pid or "").strip() if isinstance(pid, str) else ""
        if not NAME_RE.fullmatch(pid) or pid != pid.rstrip(" ."):
            raise ProfileError("nome inválido (use letras, números, espaço, ponto, hífen ou _; até 40 caracteres)")
        d = (self.root / pid).resolve()
        if d.parent != self.root:
            raise ProfileError("nome inválido")
        return d

    def _file(self, pid, stem):
        d = self._dir(pid)
        return next(iter(sorted(d.glob(stem + ".*"))), None) if d.is_dir() else None

    def avatar_file(self, pid):
        return self._file(pid, "avatar")

    def original_file(self, pid):
        return self._file(pid, "avatar_original")

    def list(self):
        if not self.root.is_dir():
            return []
        out = []
        for d in sorted((p for p in self.root.iterdir() if p.is_dir() and NAME_RE.fullmatch(p.name)), key=lambda p: p.name.lower()):
            av = self.avatar_file(d.name)
            out.append({"id": d.name, "name": d.name, "avatar": bool(av), "v": av.stat().st_mtime_ns if av else 0, "model": self.model(d.name),
                        "vision_model": self.vision_model(d.name)})
        return out

    def get(self, pid):
        d = self._dir(pid)
        if not d.is_dir():
            return None
        p = d / "personality.md"
        av = self.avatar_file(pid)
        return {"id": d.name, "name": d.name, "personality": p.read_text(encoding="utf-8", errors="replace") if p.is_file() else "",
                "avatar": bool(av), "original": bool(self.original_file(pid)), "v": av.stat().st_mtime_ns if av else 0,
                "model": self.model(pid), "vision_model": self.vision_model(pid)}

    def personality(self, pid) -> str:
        """Texto que vai para o modelo ('' se o perfil não existe, é inválido ou está vazio)."""
        try:
            p = self._dir(pid) / "personality.md"
            return p.read_text(encoding="utf-8", errors="replace").strip() if p.is_file() else ""
        except (ProfileError, OSError):
            return ""

    def _model_file(self, pid, name) -> str:
        try:
            f = self._dir(pid) / name
            text = f.read_text(encoding="utf-8", errors="replace").strip() if f.is_file() else ""
        except (ProfileError, OSError):
            return ""
        return text if MODEL_RE.fullmatch(text) else ""

    def model(self, pid) -> str:
        """Modelo do Ollama deste perfil ('' = usar o padrão)."""
        return self._model_file(pid, "model.txt")

    def vision_model(self, pid) -> str:
        """Modelo de imagem deste perfil ('' = nenhum: o agente vê as imagens, se puder)."""
        return self._model_file(pid, "vision_model.txt")

    def save(self, pid, personality=KEEP, avatar=KEEP, original=KEEP, model=KEEP, vision_model=KEEP):
        d = self._dir(pid)

        def check(value):
            if value is KEEP or value in (None, ""):
                return value
            value = value.strip() if isinstance(value, str) else value
            if not isinstance(value, str) or not MODEL_RE.fullmatch(value):
                raise ProfileError("nome de modelo inválido (ex.: qwen3:8b ou hf.co/usuario/repo:Q4_K_M)")
            return value
        model, vision_model = check(model), check(vision_model)
        if personality is not KEEP and (not isinstance(personality, str) or len(personality) > MAX_PERSONALITY):
            raise ProfileError(f"personalidade inválida ou maior que {MAX_PERSONALITY} caracteres")
        images = {}
        for stem, val in (("avatar", avatar), ("avatar_original", original)):
            if val is not KEEP:
                images[stem] = None if val is None else _image_from_data_url(val)
        d.mkdir(parents=True, exist_ok=True)
        for name, value in (("model.txt", model), ("vision_model.txt", vision_model)):
            if value is KEEP:
                continue
            if value:
                (d / name).write_text(value + "\n", encoding="utf-8")
            else:
                (d / name).unlink(missing_ok=True)
        if personality is not KEEP:
            (d / "personality.md").write_text(personality, encoding="utf-8")
        elif not (d / "personality.md").exists():
            (d / "personality.md").write_text("", encoding="utf-8")
        for stem, img in images.items():
            for old in d.glob(stem + ".*"):
                old.unlink()
            if img:
                (d / f"{stem}.{img[1]}").write_bytes(img[0])

    def delete(self, pid):
        d = self._dir(pid)
        if not d.is_dir():
            raise ProfileError("perfil não encontrado")
        shutil.rmtree(d)
