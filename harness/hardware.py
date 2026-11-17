"""Detecta o hardware da máquina (GPU, memória de vídeo, RAM, sistema) só com a biblioteca padrão.

O resultado alimenta a recomendação de modelos (`catalog.py`) e a escolha da versão do llama.cpp (`local.py`).
Nada aqui é obrigatório: se uma detecção falha, o campo fica vazio e a recomendação usa valores conservadores.
"""
import os
import platform
import re
import shutil
import subprocess
import sys

# Largura de banda da memória de vídeo (GB/s) das placas mais comuns: decide a velocidade de geração.
GPU_BANDWIDTH = [
    ("5090", 1792), ("5080", 960), ("5070 ti", 896), ("5070", 672), ("5060 ti", 448), ("5060", 448),
    ("4090", 1008), ("4080", 717), ("4070 ti super", 672), ("4070 ti", 504), ("4070 super", 504), ("4070", 504),
    ("4060 ti", 288), ("4060", 272), ("3090", 936), ("3080 ti", 912), ("3080", 760), ("3070 ti", 608),
    ("3070", 448), ("3060 ti", 448), ("3060", 360), ("3050", 224), ("2080 ti", 616), ("2080", 448),
    ("2070", 448), ("2060", 336), ("1080 ti", 484), ("1080", 320), ("1070", 256), ("1660", 192),
    ("a6000", 768), ("a5000", 768), ("a4000", 448), ("titan", 672),
    ("9070 xt", 640), ("9070", 640), ("9060 xt", 320), ("7900 xtx", 960), ("7900 xt", 800), ("7900 gre", 576),
    ("7800 xt", 624), ("7700 xt", 432), ("7600", 288), ("6950", 576), ("6900", 512), ("6800", 512),
    ("6750", 432), ("6700", 384), ("6650", 280), ("6600", 224), ("5700", 448), ("vega", 484),
    ("590", 256), ("580", 256), ("570", 224), ("arc b580", 456), ("arc a770", 560), ("arc a750", 512),
]


def _run(argv, timeout=8):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def vendor_of(name):
    n = (name or "").lower()
    if any(k in n for k in ("nvidia", "geforce", "rtx", "gtx", "quadro", "tesla")):
        return "nvidia"
    if any(k in n for k in ("amd", "radeon", "rx ")):
        return "amd"
    if "intel" in n or "arc" in n:
        return "intel"
    if "apple" in n:
        return "apple"
    return "other"


def bandwidth_of(name):
    n = (name or "").lower()
    for key, bw in GPU_BANDWIDTH:
        if key in n:
            return bw
    return 250 if vendor_of(name) in ("nvidia", "amd") else 100


def apple_bandwidth(chip):
    """Banda da memória unificada dos chips Apple (GB/s), pelo nome (ex.: "Apple M4 Pro")."""
    n = (chip or "").lower()
    m = re.search(r"\bm(\d+)", n)
    gen = int(m.group(1)) if m else 0
    if "ultra" in n:
        return 800
    if "max" in n:
        return 500 if gen < 5 else 550
    if "pro" in n:
        return 200 if gen < 4 else 273 if gen == 4 else 300
    return 100 if gen < 4 else 120 if gen == 4 else 150


def parse_nvidia_smi(text):
    """Saída de `nvidia-smi --query-gpu=name,memory.total,memory.free,driver_version --format=csv,noheader,nounits`."""
    gpus = []
    for line in text.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            total = int(float(parts[1])) / 1024
        except ValueError:
            continue
        free = None
        if len(parts) > 2:
            try:
                free = int(float(parts[2])) / 1024
            except ValueError:
                pass
        gpus.append({"name": parts[0], "vendor": "nvidia", "vram_gb": round(total, 1),
                     "free_gb": round(free, 1) if free is not None else None,
                     "driver": parts[3] if len(parts) > 3 else ""})
    return gpus


def _nvidia():
    exe = shutil.which("nvidia-smi")
    if not exe and os.name == "nt":
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        exe = cand if os.path.exists(cand) else None
    if not exe:
        return []
    return parse_nvidia_smi(_run([exe, "--query-gpu=name,memory.total,memory.free,driver_version",
                                  "--format=csv,noheader,nounits"]))


def _linux_drm():
    """GPUs AMD/Intel no Linux pelo /sys (sem precisar de ROCm)."""
    gpus = []
    base = "/sys/class/drm"
    try:
        cards = sorted(c for c in os.listdir(base) if re.fullmatch(r"card\d+", c))
    except OSError:
        return gpus
    for c in cards:
        dev = os.path.join(base, c, "device")
        try:
            vendor = open(os.path.join(dev, "vendor")).read().strip()
        except OSError:
            continue
        if vendor == "0x10de":
            continue  # NVIDIA: o nvidia-smi informa melhor
        vram = 0
        try:
            vram = int(open(os.path.join(dev, "mem_info_vram_total")).read().strip()) / 1024 ** 3
        except (OSError, ValueError):
            pass
        name = {"0x1002": "AMD Radeon", "0x8086": "Intel"}.get(vendor, "GPU")
        try:
            for line in open(os.path.join(dev, "uevent")):
                if line.startswith("PCI_ID="):
                    name += f" ({line.split('=', 1)[1].strip()})"
        except OSError:
            pass
        if vram >= 1:  # gráfico integrado com pouca memória dedicada não ajuda
            gpus.append({"name": name, "vendor": vendor_of(name), "vram_gb": round(vram, 1), "free_gb": None})
    return gpus


def _windows_registry():
    """GPUs no Windows pelo registro (o WMI corta a memória em 4 GB)."""
    gpus = []
    try:
        import winreg
    except ImportError:
        return gpus
    root = r"SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        cls = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root)
    except OSError:
        return gpus
    i = 0
    while True:
        try:
            sub = winreg.EnumKey(cls, i)
        except OSError:
            break
        i += 1
        try:
            k = winreg.OpenKey(cls, sub)
            name = winreg.QueryValueEx(k, "DriverDesc")[0]
            try:
                mem = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]
            except OSError:
                mem = winreg.QueryValueEx(k, "HardwareInformation.MemorySize")[0]
                if isinstance(mem, bytes):
                    mem = int.from_bytes(mem[:8], "little")
        except OSError:
            continue
        vram = int(mem) / 1024 ** 3 if mem else 0
        if vendor_of(name) == "nvidia" or vram < 1:
            continue
        gpus.append({"name": name, "vendor": vendor_of(name), "vram_gb": round(vram, 1), "free_gb": None})
    return gpus


def ram_gb():
    """(total, disponível) em GB."""
    try:
        if sys.platform.startswith("linux"):
            info = {}
            for line in open("/proc/meminfo"):
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) / 1024 ** 2
            return round(info["MemTotal"], 1), round(info.get("MemAvailable", info["MemTotal"] / 2), 1)
        if sys.platform == "darwin":
            total = int(_run(["sysctl", "-n", "hw.memsize"]).strip() or 0) / 1024 ** 3
            return round(total, 1), round(total * 0.6, 1)
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MS()
            ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            return round(ms.ullTotalPhys / 1024 ** 3, 1), round(ms.ullAvailPhys / 1024 ** 3, 1)
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    return 0.0, 0.0


def detect(disk_path=None):
    system = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}.get(platform.system(), platform.system().lower())
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64" if machine in ("x86_64", "amd64") else machine
    total, avail = ram_gb()
    gpus = []
    apple = system == "macos" and arch == "arm64"
    if apple:
        # memória unificada: a GPU usa a mesma RAM (o macOS libera ~70% dela para a GPU)
        chip = _run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip() or "Apple Silicon"
        gpus = [{"name": chip, "vendor": "apple", "vram_gb": round(total * (0.75 if total > 36 else 0.67), 1),
                 "free_gb": None}]
    else:
        gpus = _nvidia()
        gpus += _windows_registry() if system == "windows" else _linux_drm() if system == "linux" else []
    disk = None
    try:
        disk = round(shutil.disk_usage(disk_path or os.getcwd()).free / 1024 ** 3, 1)
    except OSError:
        pass
    best = max(gpus, key=lambda g: g["vram_gb"], default=None)
    return {
        "os": system, "arch": arch, "cpu_threads": os.cpu_count() or 4,
        "ram_gb": total, "ram_free_gb": avail, "disk_free_gb": disk,
        "gpus": gpus, "unified_memory": apple,
        "gpu": best["name"] if best else None,
        "vendor": best["vendor"] if best else None,
        "vram_gb": round(sum(g["vram_gb"] for g in gpus if g["vendor"] == best["vendor"]), 1) if best else 0,
        "gpu_bandwidth": (apple_bandwidth(best["name"]) if apple else bandwidth_of(best["name"])) if best else 0,
        "driver": (best or {}).get("driver", ""),
    }


def summary(hw):
    parts = []
    if hw.get("gpu"):
        parts.append(f"{hw['gpu']} ({hw['vram_gb']:g} GB)" if not hw.get("unified_memory") else hw["gpu"])
    else:
        parts.append("sem GPU dedicada")
    parts.append(f"{hw['ram_gb']:g} GB de RAM")
    parts.append({"windows": "Windows", "macos": "macOS", "linux": "Linux"}.get(hw["os"], hw["os"]))
    return " · ".join(parts)
