"""Modelos locais sem configuração: instala o llama.cpp, baixa modelos do Hugging Face e roda o llama-server.

- O llama.cpp vem das versões prontas do GitHub (ggml-org/llama.cpp), escolhidas pelo sistema e pela GPU:
  CUDA na NVIDIA, Vulkan na AMD/Intel, Metal no Mac, CPU sem GPU. Fica em data/llamacpp/ (sem instalador nem
  administrador). Se já houver um `llama-server` no PATH, ele é usado.
- Os modelos (GGUF) ficam em data/models/<id>/, baixados com retomada (se a internet cair, continua de onde parou).
- O llama-server é iniciado pelo próprio harness quando chega a primeira mensagem e trocado quando o modelo muda.
  A divisão GPU/RAM fica com o `--fit` do llama.cpp (ligado por padrão), que preenche a VRAM e manda o resto,
  primeiro os especialistas dos modelos MoE, para a RAM.
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import catalog as K
from . import hardware as HW

RELEASES_URL = os.environ.get("HARNESS_LLAMACPP_RELEASES",
                              "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15")
HF_URL = os.environ.get("HARNESS_HF_URL", "https://huggingface.co").rstrip("/")
EXE = "llama-server.exe" if os.name == "nt" else "llama-server"
MANAGER = None  # LocalManager criado pelo App (o agente usa este)


class LocalError(Exception):
    pass


# ---------------------------------------------------------------- escolha da versão do llama.cpp

def choose_assets(names, hw):
    """Arquivos da versão do llama.cpp para esta máquina (o principal e, na NVIDIA, as DLLs do CUDA)."""
    os_, arch, vendor = hw.get("os"), hw.get("arch"), hw.get("vendor")

    def find(rx):
        return next((n for n in names if re.fullmatch(rx, n)), None)

    def cuda(platform_rx, cudart_rx, ext):
        # CUDA 12 roda com drivers mais antigos; as RTX 50 (Blackwell) e drivers 580+ ficam com o 13
        try:
            new_driver = int((hw.get("driver") or "0").split(".")[0]) >= 580
        except ValueError:
            new_driver = False
        majors = ["13", "12"] if new_driver or "rtx 50" in (hw.get("gpu") or "").lower() else ["12", "13"]
        for major in majors:
            main = find(platform_rx.format(major=major) + ext)
            if main:
                ver = re.search(r"cuda-(\d+\.\d+)", main).group(1)
                rt = find(cudart_rx.format(ver=re.escape(ver)) + ext)
                return [main] + ([rt] if rt else [])
        return None

    if os_ == "windows":
        a = "arm64" if arch == "arm64" else "x64"
        if vendor == "nvidia":
            got = cuda(r"llama-.+-bin-win-cuda-{major}\.\d+-" + a, r"cudart-llama-bin-win-cuda-{ver}-" + a, r"\.zip")
            if got:
                return got
        if vendor in ("nvidia", "amd", "intel"):
            v = find(rf"llama-.+-bin-win-vulkan-{a}\.zip")
            if v:
                return [v]
        c = find(rf"llama-.+-bin-win-cpu-{a}\.zip")
        return [c] if c else []
    if os_ == "linux":
        a = "arm64" if arch == "arm64" else "x64"
        if vendor == "nvidia" and a == "x64":
            got = cuda(r"llama-.+-bin-ubuntu-cuda-{major}\.\d+-" + a, r"cudart-llama-.+-bin-ubuntu-cuda-{ver}-" + a,
                       r"\.tar\.gz")
            if got:
                return got
        if vendor in ("nvidia", "amd", "intel"):
            v = find(rf"llama-.+-bin-ubuntu-vulkan-{a}\.tar\.gz")
            if v:
                return [v]
        c = find(rf"llama-.+-bin-ubuntu-{a}\.tar\.gz")
        return [c] if c else []
    if os_ == "macos":
        m = find(rf"llama-.+-bin-macos-{'arm64' if arch == 'arm64' else 'x64'}\.tar\.gz")
        return [m] if m else []
    return []


def pick_release(releases, hw):
    """(tag, assets, opções) da versão mais nova que tem os arquivos desta máquina.

    O llama.cpp publica várias versões por dia: cria a versão e só depois envia os arquivos, um por um. A "última"
    pode estar sem o arquivo do seu sistema por alguns minutos, então olhamos as anteriores também."""
    if isinstance(releases, dict):
        releases = [releases]
    for rel in releases or []:
        if rel.get("draft"):
            continue  # as versões automáticas do llama.cpp vêm marcadas como "prerelease": essas valem
        assets = {a["name"]: a for a in rel.get("assets") or [] if a.get("state", "uploaded") == "uploaded"}
        options = [choose_assets(list(assets), hw)]
        if hw.get("vendor") and hw.get("os") != "macos":
            options.append(choose_assets(list(assets), dict(hw, vendor=None)))  # se a versão da GPU não abrir
        options = [o for i, o in enumerate(options) if o and o not in options[:i]]
        if options:
            return rel.get("tag_name") or "latest", assets, options
    return None, {}, []


# ---------------------------------------------------------------- downloads

_SSL = None


def _ssl_context():
    """Certificados para HTTPS. O Python do python.org no macOS não usa os do sistema: sem o certifi todo
    download falha com CERTIFICATE_VERIFY_FAILED."""
    global _SSL
    if _SSL is None:
        import ssl
        try:
            import certifi
            _SSL = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            _SSL = ssl.create_default_context()
    return _SSL


def _urlopen(req, timeout):
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise LocalError("o Python não encontrou os certificados de HTTPS. No Mac, rode o \"Install "
                             "Certificates.command\" da pasta do Python em Aplicativos, ou apague a pasta .venv e "
                             "rode ./run.sh de novo (ele instala o certifi).") from None
        raise


def _request(url, headers=None):
    h = {"User-Agent": "harness"}
    if "huggingface" in url and os.environ.get("HF_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["HF_TOKEN"]
    h.update(headers or {})
    return urllib.request.Request(url, headers=h)


def get_json(url, timeout=30):
    try:
        with _urlopen(_request(url), timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise LocalError(f"{url} respondeu {e.code}") from None
    except LocalError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise LocalError(f"falha ao acessar {url}: {e}") from None


def fetch(url, dest, on_bytes=None, cancel=None):
    """Baixa url para dest, retomando um .part que já exista. on_bytes(n) recebe os bytes novos."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    try:
        resp = _urlopen(_request(url, headers), 60)
    except urllib.error.HTTPError as e:
        if e.code == 416 and have:  # já estava completo
            part.replace(dest)
            return
        raise LocalError(f"download falhou ({e.code}): {url}") from None
    except LocalError:
        raise
    except (urllib.error.URLError, OSError) as e:
        raise LocalError(f"download falhou: {e}") from None
    with resp:
        mode = "ab" if have and resp.status == 206 else "wb"
        if mode == "wb" and have and on_bytes:
            on_bytes(-have)  # o servidor não aceitou retomar: recomeça
        length = resp.headers.get("Content-Length")
        expected = (have if mode == "ab" else 0) + int(length) if length and length.isdigit() else None
        with open(part, mode) as f:
            while True:
                if cancel is not None and cancel.is_set():
                    raise LocalError("cancelado")
                try:
                    chunk = resp.read(1 << 20)
                except (OSError, http.client.HTTPException) as e:
                    raise LocalError(f"a conexão caiu durante o download ({e}); tente de novo para continuar") from None
                if not chunk:
                    break
                f.write(chunk)
                if on_bytes:
                    on_bytes(len(chunk))
    if expected is not None and part.stat().st_size != expected:
        # a conexão fechou antes do fim sem erro: o .part fica para continuar depois
        raise LocalError("a conexão caiu durante o download; tente de novo para continuar de onde parou")
    part.replace(dest)


PARALLEL = 8  # conexões simultâneas por arquivo grande
PARALLEL_MIN = 64 << 20  # arquivos menores que isso vão por uma conexão só
SEGMENT_MIN = 8 << 20  # pedaço mínimo por conexão
CHUNK = 1 << 20  # bytes por leitura


class _NoRange(Exception):
    """O servidor ignorou o pedido de um pedaço do arquivo (respondeu o arquivo inteiro)."""


def partial_done(dest):
    """Bytes já baixados de um download interrompido de dest (em uma ou em várias conexões)."""
    dest = Path(dest)
    part, state = dest.with_name(dest.name + ".part"), dest.with_name(dest.name + ".part.json")
    try:
        st = json.loads(state.read_text("utf-8"))
        return st.get("prefix", 0) + sum(seg[2] for seg in st["segments"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        return part.stat().st_size
    except OSError:
        return 0


def fetch_parallel(url, dest, size, on_bytes=None, cancel=None, parts=PARALLEL):
    """Baixa um arquivo grande em `parts` pedaços ao mesmo tempo, cada um pela sua conexão.

    Servidores como o do Hugging Face limitam a velocidade de cada conexão; com várias, o download chega perto da
    velocidade da internet. O progresso de cada pedaço fica em <arquivo>.part.json, então dá para continuar depois
    de uma queda. Um .part antigo, de uma conexão só, é aproveitado como o começo do arquivo."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part, state_path = dest.with_name(dest.name + ".part"), dest.with_name(dest.name + ".part.json")
    state = None
    try:
        state = json.loads(state_path.read_text("utf-8"))
        if state.get("size") != size or not part.exists():
            state = None
    except (OSError, ValueError):
        pass
    if state is None:
        prefix = min(part.stat().st_size, size) if part.exists() else 0  # .part de uma conexão só
        rest = size - prefix
        n = max(1, min(parts, rest // SEGMENT_MIN or 1))
        step = -(-rest // n) if rest else 0
        segs = [[prefix + i * step, min(prefix + (i + 1) * step, size) - 1, 0] for i in range(n) if prefix + i * step < size]
        state = {"size": size, "prefix": prefix, "segments": segs}
        with open(part, "ab") as f:
            f.truncate(size)
        state_path.write_text(json.dumps(state), "utf-8")
    lock = threading.Lock()
    errors = []
    last_save = [time.time()]

    def save(force=False):
        with lock:
            if force or time.time() - last_save[0] > 2:
                last_save[0] = time.time()
                state_path.write_text(json.dumps(state), "utf-8")

    def worker(seg):
        tries = 0
        while seg[2] < seg[1] - seg[0] + 1:
            if cancel is not None and cancel.is_set():
                return
            start = seg[0] + seg[2]
            before = seg[2]
            try:
                resp = _urlopen(_request(url, {"Range": f"bytes={start}-{seg[1]}"}), 60)
                with resp, open(part, "r+b") as f:
                    if resp.status != 206:
                        raise _NoRange()
                    f.seek(start)
                    while seg[2] < seg[1] - seg[0] + 1:
                        if cancel is not None and cancel.is_set():
                            return
                        chunk = resp.read(min(CHUNK, seg[1] - seg[0] + 1 - seg[2]))
                        if not chunk:
                            break
                        f.write(chunk)
                        with lock:
                            seg[2] += len(chunk)
                        if on_bytes:
                            on_bytes(len(chunk))
                        save()
                if seg[2] == before:  # a conexão fechou sem entregar nada: conta como falha
                    raise LocalError("o servidor fechou a conexão sem enviar dados")
                tries = 0
            except _NoRange:
                errors.append(_NoRange())
                return
            except (urllib.error.URLError, OSError, http.client.HTTPException, LocalError) as e:
                tries += 1
                if tries > 4:
                    errors.append(LocalError(f"a conexão caiu durante o download ({e}); tente de novo para continuar"))
                    return
                time.sleep(min(2 ** tries, 10))

    threads = [threading.Thread(target=worker, args=(s,), daemon=True) for s in state["segments"]]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    save(force=True)
    if cancel is not None and cancel.is_set():
        raise LocalError("cancelado")
    if any(isinstance(e, _NoRange) for e in errors):
        # o servidor não entrega pedaços: recomeça por uma conexão só
        for p in (part, state_path):
            p.unlink(missing_ok=True)
        if on_bytes:
            on_bytes(-sum(s[2] for s in state["segments"]) - state.get("prefix", 0))
        return fetch(url, dest, on_bytes, cancel)
    if errors:
        raise errors[0]
    if any(s[2] != s[1] - s[0] + 1 for s in state["segments"]):
        raise LocalError("o download ficou incompleto; tente de novo para continuar de onde parou")
    state_path.unlink(missing_ok=True)
    part.replace(dest)


def model_files(model, tree):
    """Do conteúdo do repositório (lista do /tree), os arquivos a baixar: o GGUF (ou as partes dele) do primeiro
    quant disponível da lista do catálogo e, se o modelo tem visão, o mmproj F16."""
    ggufs = {f["path"]: f.get("size", 0) for f in tree if f.get("path", "").endswith(".gguf")}
    for q in model["quants"]:
        chosen = {p: s for p, s in ggufs.items()
                  if "mmproj" not in p.lower() and not p.startswith(("MTP/", "mtp")) and
                  (re.search(rf"(^|[-_/.]){re.escape(q)}([-_/.]|$)", p) or p.startswith(q + "/"))}
        if chosen:
            break
    else:
        return []
    files = sorted(chosen.items())
    if model.get("vision"):
        mm = next((p for p in ("mmproj-F16.gguf", "mmproj-BF16.gguf") if p in ggufs), None)
        if mm:
            files.append((mm, ggufs[mm]))
    return files


# ---------------------------------------------------------------- gerenciador

class LocalManager:
    def __init__(self, data_dir, settings=None):
        self.data_dir = Path(data_dir)
        self.bin_dir = self.data_dir / "llamacpp"
        self.models_dir = Path(os.environ.get("HARNESS_MODELS") or self.data_dir / "models")
        self.settings = settings
        self.jobs = {}  # id -> {"kind", "status", "done", "total", "error", "cancel"}
        self._lock = threading.Lock()
        self._hw = None
        self.proc = None
        self.server = {"state": "stopped", "model": None, "ctx": None, "port": None, "error": ""}
        self._log = None

    # ---- hardware
    def hardware(self, refresh=False):
        if self._hw is None or refresh:
            self._hw = HW.detect(self.models_dir if self.models_dir.exists() else self.data_dir)
        return self._hw

    # ---- llama.cpp
    def llama_server(self):
        """Caminho do llama-server: o das Configurações, o instalado pelo harness ou o do PATH."""
        custom = (self.settings["llama_server"] if self.settings else "") or ""
        if custom and Path(custom).is_file():
            return str(Path(custom))
        info = self.installed()
        if info and Path(info["exe"]).is_file():
            return info["exe"]
        return shutil.which("llama-server")

    def installed(self):
        try:
            return json.loads((self.bin_dir / "current.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def install(self):
        """Baixa e instala o llama.cpp em segundo plano (acompanhe em jobs['llama.cpp'])."""
        return self._start_job("llama.cpp", "install", self._install)

    def _install(self, job):
        hw = self.hardware()
        releases = get_json(RELEASES_URL)
        tag, assets, options = pick_release(releases, hw)
        if not options:
            rels = releases if isinstance(releases, list) else [releases]
            seen = sorted({a.get("name", "") for r in rels[:3] if isinstance(r, dict) for a in r.get("assets") or []
                           if {"macos": "macos", "linux": "ubuntu", "windows": "-win-"}.get(hw.get("os"), "?")
                           in a.get("name", "")})[:6]
            tags = [r.get("tag_name") for r in rels[:5] if isinstance(r, dict)]
            raise LocalError(f"não achei uma versão pronta do llama.cpp para {hw.get('os')}/{hw.get('arch')} nas "
                             f"últimas versões publicadas (versões: {tags or 'nenhuma'}; arquivos parecidos: "
                             f"{seen or 'nenhum'}). Tente de novo em alguns minutos, ou instale o llama.cpp à mão e "
                             "aponte o caminho do llama-server nas Configurações.")
        errors = []
        for names in options:
            try:
                return self._install_assets(job, tag, assets, names)
            except LocalError as e:
                if job["cancel"].is_set():
                    raise
                errors.append(f"{names[0]}: {e}")
        raise LocalError("; ".join(errors))

    def _install_assets(self, job, tag, assets, names):
        job["total"], job["done"] = sum(assets[n].get("size", 0) for n in names), 0
        job["status_text"] = ""
        dest = self.bin_dir / tag
        tmp = self.bin_dir / "downloads"
        for n in names:
            fetch(assets[n]["browser_download_url"], tmp / n, lambda b: self._add(job, b), job["cancel"])
        job["status_text"] = "extraindo…"
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        for n in names:
            _extract(tmp / n, dest)
        exe = next((p for p in dest.rglob(EXE) if p.is_file()), None)
        if not exe:
            raise LocalError("o pacote baixado não tem o llama-server")
        if os.name != "nt":
            for p in exe.parent.iterdir():
                if p.is_file() and (p.name.startswith("llama-") or p.suffix in (".so", ".dylib") or ".so." in p.name):
                    p.chmod(p.stat().st_mode | 0o755)
            # a biblioteca do CUDA pode ter vindo numa pasta separada: junta tudo ao lado do executável
            for lib in dest.rglob("*"):
                if lib.is_file() and lib.parent != exe.parent and (".so" in lib.name or lib.suffix in (".dll", ".dylib")):
                    shutil.copy2(lib, exe.parent / lib.name)
        else:
            for dll in dest.rglob("*.dll"):
                if dll.parent != exe.parent:
                    shutil.copy2(dll, exe.parent / dll.name)
        ok, out = _check_exe(exe)
        if not ok:
            raise LocalError(f"o llama-server instalado não abriu: {out[-400:]}")
        (self.bin_dir / "current.json").write_text(json.dumps(
            {"tag": tag, "exe": str(exe), "assets": names, "ts": time.time()}), "utf-8")
        shutil.rmtree(tmp, ignore_errors=True)

    # ---- modelos
    def model_dir(self, mid):
        return self.models_dir / mid

    def downloaded(self, mid):
        try:
            info = json.loads((self.model_dir(mid) / "model.json").read_text("utf-8"))
        except (OSError, ValueError):
            return None
        files = [self.model_dir(mid) / f for f in info.get("files", [])]
        return info if files and all(f.is_file() for f in files) else None

    def downloaded_ids(self):
        return [m["id"] for m in K.CATALOG if self.downloaded(m["id"])]

    def download(self, mid):
        model = K.BY_ID.get(mid)
        if not model:
            raise LocalError(f"modelo desconhecido: {mid}")
        return self._start_job(mid, "download", lambda job: self._download(job, model))

    def _download(self, job, model):
        tree = get_json(f"{HF_URL}/api/models/{model['repo']}/tree/main?recursive=true")
        files = model_files(model, tree)
        if not files:
            raise LocalError(f"não achei os arquivos de {model['name']} no Hugging Face")
        job["total"] = sum(s for _, s in files)
        disk = shutil.disk_usage(self.models_dir.parent if not self.models_dir.exists() else self.models_dir).free
        if disk < job["total"] - self._partial_bytes(model["id"]) + (1 << 30):
            raise LocalError(f"espaço em disco insuficiente: precisa de {job['total'] / 1e9:.1f} GB")
        d = self.model_dir(model["id"])
        for path, size in files:
            target = d / Path(path).name
            if target.is_file():
                self._add(job, target.stat().st_size)
                continue
            self._add(job, partial_done(target))
            url = f"{HF_URL}/{model['repo']}/resolve/main/{path}"
            if size >= PARALLEL_MIN:
                fetch_parallel(url, target, size, lambda b: self._add(job, b), job["cancel"])
            else:
                fetch(url, target, lambda b: self._add(job, b), job["cancel"])
        main = [Path(p).name for p, _ in files if "mmproj" not in p.lower()]
        mmproj = next((Path(p).name for p, _ in files if "mmproj" in p.lower()), None)
        (d / "model.json").write_text(json.dumps({"id": model["id"], "repo": model["repo"], "files": main +
                                                  ([mmproj] if mmproj else []), "main": main[0], "mmproj": mmproj,
                                                  "ts": time.time()}), "utf-8")

    def _partial_bytes(self, mid):
        """Bytes já no disco deste modelo (arquivos completos e downloads interrompidos)."""
        d = self.model_dir(mid)
        if not d.exists():
            return 0
        done = sum(f.stat().st_size for f in d.glob("*.gguf"))
        return done + sum(partial_done(f.with_name(f.name[:-5])) for f in d.glob("*.gguf.part"))

    def delete(self, mid):
        if self.server.get("model") == mid:
            self.stop()
        job = self.jobs.get(mid)
        if job and job["status"] == "running":
            job["cancel"].set()
        shutil.rmtree(self.model_dir(mid), ignore_errors=True)
        self.jobs.pop(mid, None)

    # ---- tarefas em segundo plano
    def _start_job(self, key, kind, fn):
        with self._lock:
            old = self.jobs.get(key)
            if old and old["status"] == "running":
                return old
            job = {"kind": kind, "status": "running", "done": 0, "total": 0, "error": "", "status_text": "",
                   "cancel": threading.Event(), "started": time.time()}
            self.jobs[key] = job

        def run():
            try:
                fn(job)
                job["status"] = "done"
            except LocalError as e:
                job["status"], job["error"] = ("cancelled" if job["cancel"].is_set() else "error"), str(e)
            except Exception as e:  # noqa: BLE001 - o erro aparece na interface
                job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"

        threading.Thread(target=run, daemon=True).start()
        return job

    def _add(self, job, n):
        with self._lock:
            job["done"] += n

    def cancel(self, key):
        job = self.jobs.get(key)
        if job and job["status"] == "running":
            job["cancel"].set()

    def jobs_view(self):
        with self._lock:
            return {k: {kk: vv for kk, vv in v.items() if kk != "cancel"} for k, v in self.jobs.items()}

    # ---- servidor
    def url(self):
        return f"http://127.0.0.1:{self.server['port']}/v1" if self.server.get("port") else "http://127.0.0.1:1/v1"

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def ensure_running(self, mid, ctx, stop_event=None, on_status=None, timeout=900):
        """Garante o llama-server rodando com este modelo e contexto (inicia ou troca). Devolve a URL /v1."""
        if not mid:
            raise LocalError("nenhum modelo local escolhido. Abra Modelos e baixe um (o recomendado fica no topo).")
        info = self.downloaded(mid)
        if not info:
            raise LocalError(f"o modelo '{mid}' ainda não foi baixado. Abra Modelos para baixar.")
        s = self.server
        if self.running() and s["model"] == mid and s["ctx"] == ctx and s["state"] == "ready":
            return self.url()
        if not (self.running() and s["model"] == mid and s["ctx"] == ctx):
            self.start(mid, ctx)
        name = K.BY_ID.get(mid, {}).get("name", mid)
        start = time.time()
        while True:
            if self._healthy():
                s["state"] = "ready"
                return self.url()
            if not self.running():
                s["state"] = "error"
                s["error"] = self.log_tail(1500)
                raise LocalError("o llama-server fechou ao carregar o modelo. Últimas linhas do log:\n" + self.log_tail(800))
            if stop_event is not None and stop_event.is_set():
                raise LocalError("interrompido enquanto o modelo carregava")
            if time.time() - start > timeout:
                raise LocalError("o modelo demorou demais para carregar")
            if on_status:
                on_status(f"carregando {name} na memória… ({int(time.time() - start)}s)")
            time.sleep(1)

    def start(self, mid, ctx):
        self.stop()
        exe = self.llama_server()
        if not exe:
            raise LocalError("o llama.cpp não está instalado. Abra Modelos e clique em Instalar.")
        info = self.downloaded(mid)
        d = self.model_dir(mid)
        port = _free_port()
        argv = [exe, "-m", str(d / info["main"]), "--jinja", "-c", str(int(ctx)), "-np", "1",
                "--host", "127.0.0.1", "--port", str(port), "--alias", mid]
        if info.get("mmproj") and (d / info["mmproj"]).is_file():
            argv += ["--mmproj", str(d / info["mmproj"])]
        extra = (self.settings["llama_args"] if self.settings else "") or ""
        argv += extra.split()
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self._log = open(self.bin_dir / "server.log", "wb")
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        env = dict(os.environ)
        if sys.platform.startswith("linux"):
            env["LD_LIBRARY_PATH"] = str(Path(exe).parent) + os.pathsep + env.get("LD_LIBRARY_PATH", "")
        self.proc = subprocess.Popen(argv, stdout=self._log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     cwd=str(Path(exe).parent), env=env, **kwargs)
        self.server.update(state="starting", model=mid, ctx=int(ctx), port=port, error="", started=time.time())

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self._log:
            self._log.close()
            self._log = None
        self.server.update(state="stopped", port=None)

    def _healthy(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.server['port']}/health", timeout=2) as r:
                return r.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def log_tail(self, n=2000):
        try:
            return (self.bin_dir / "server.log").read_bytes()[-n:].decode("utf-8", "replace")
        except OSError:
            return ""

    def status(self):
        s = dict(self.server)
        if s["state"] in ("starting", "ready") and not self.running():
            s["state"] = "error"
            s["error"] = s.get("error") or self.log_tail(1500)
            self.server.update(state="error", error=s["error"])
        return s

    # ---- visão geral para a interface
    def overview(self, ctx):
        hw = self.hardware()
        rows = K.rank(hw, ctx)
        for r in rows:
            r["downloaded"] = bool(self.downloaded(r["id"]))
        inst = self.installed()
        exe = self.llama_server()
        return {"hardware": hw, "hardware_text": HW.summary(hw), "models": rows,
                "llamacpp": {"exe": exe, "tag": (inst or {}).get("tag") if inst and exe == inst.get("exe") else None,
                             "system": bool(exe) and not (inst and exe == inst.get("exe"))},
                "jobs": self.jobs_view(), "server": self.status(), "models_dir": str(self.models_dir)}


def _extract(archive, dest):
    archive = Path(archive)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.namelist():
                if os.path.isabs(m) or ".." in Path(m).parts:
                    raise LocalError(f"arquivo suspeito no pacote: {m}")
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                if os.path.isabs(m.name) or ".." in Path(m.name).parts or (m.issym() and os.path.isabs(m.linkname)):
                    raise LocalError(f"arquivo suspeito no pacote: {m.name}")
            if hasattr(tarfile, "data_filter"):
                t.extractall(dest, filter="data")
            else:
                t.extractall(dest)


def _check_exe(exe):
    try:
        r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=30, cwd=str(Path(exe).parent),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
