"""Catálogo de modelos abertos (GGUF no Hugging Face) e a recomendação para a máquina.

A nota (`quality`, 0-100) é a estimativa do harness para trabalho de agente de código (usar ferramentas, editar,
seguir um plano), baseada em benchmarks públicos de cada modelo (SWE-bench, Terminal-Bench) em novembro de 2026.
É só uma ordem relativa: atualize aqui quando sair modelo melhor.

A recomendação estima, para cada modelo, se ele cabe (VRAM + RAM) e quantos tokens por segundo vai gerar. A
geração é limitada pela memória: a cada token o modelo lê os pesos ativos, da VRAM (rápida) ou da RAM (lenta). Em
modelos MoE só uma parte dos pesos é ativa por token, por isso um MoE de 35B com 3B ativos roda bem numa GPU de
16 GB com o resto na RAM, e um modelo denso de 27B no mesmo PC fica lento.
"""

CATALOG = [
    {"id": "qwen3.8-flash-next", "name": "Qwen3.8 Flash Next", "repo": "unsloth/Qwen3.8-Flash-Next-GGUF",
     "quants": ["UD-Q4_K_XL"], "size_gb": 111.3, "params_b": 125, "active_b": 6, "vision": True, "quality": 95,
     "ctx": 262144, "kv": 1.0, "note": "O melhor aberto para código que roda em casa; precisa de muita RAM (128 GB+)."},
    {"id": "qwen3.8-27b", "name": "Qwen3.8 27B", "repo": "unsloth/Qwen3.8-27B-GGUF",
     "quants": ["UD-Q4_K_XL", "UD-Q4_K_M"], "size_gb": 17.7, "params_b": 27.3, "active_b": 27.3, "vision": True,
     "quality": 90, "ctx": 262144, "kv": 0.8, "note": "Melhor agente de código de tamanho médio; pede GPU de 24 GB ou memória rápida."},
    {"id": "qwen3-coder-next", "name": "Qwen3 Coder Next (80B, 3B ativos)", "repo": "unsloth/Qwen3-Coder-Next-GGUF",
     "quants": ["UD-Q4_K_XL", "UD-Q4_K_M", "Q4_K_M"], "size_gb": 49.6, "params_b": 79.7, "active_b": 3,
     "vision": False, "quality": 82, "ctx": 262144, "kv": 0.8, "note": "Especialista em código; precisa de ~64 GB de memória."},
    {"id": "qwen3.6-27b", "name": "Qwen3.6 27B", "repo": "unsloth/Qwen3.6-27B-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 17.6, "params_b": 26.9, "active_b": 26.9, "vision": True,
     "quality": 80, "ctx": 262144, "kv": 0.8, "note": ""},
    {"id": "qwen3.6-35b-a3b", "name": "Qwen3.6 35B-A3B", "repo": "unsloth/Qwen3.6-35B-A3B-GGUF",
     "quants": ["UD-Q4_K_XL", "UD-Q4_K_M"], "size_gb": 22.4, "params_b": 34.7, "active_b": 3, "vision": True,
     "quality": 78, "ctx": 262144, "kv": 0.7, "note": "MoE rápido (3B ativos): ótimo custo-benefício como agente."},
    {"id": "gpt-oss-120b", "name": "gpt-oss 120B", "repo": "unsloth/gpt-oss-120b-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 63.0, "params_b": 116.8, "active_b": 5.1, "vision": False,
     "quality": 76, "ctx": 131072, "kv": 1.2, "note": ""},
    {"id": "north-mini-code", "name": "North Mini Code 1.0", "repo": "unsloth/North-Mini-Code-1.0-GGUF",
     "quants": ["UD-Q4_K_XL", "UD-Q4_K_M"], "size_gb": 19.3, "params_b": 30.5, "active_b": 3, "vision": False,
     "quality": 74, "ctx": 500000, "kv": 1.5, "note": "MoE focado em código."},
    {"id": "gemma-4-31b", "name": "Gemma 4 31B", "repo": "unsloth/gemma-4-31B-it-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 18.8, "params_b": 30.7, "active_b": 30.7, "vision": True,
     "quality": 72, "ctx": 262144, "kv": 1.5, "note": ""},
    {"id": "gemma-4-26b-a4b", "name": "Gemma 4 26B-A4B", "repo": "unsloth/gemma-4-26B-A4B-it-GGUF",
     "quants": ["UD-Q4_K_XL", "UD-Q4_K_M"], "size_gb": 17.0, "params_b": 25.2, "active_b": 4, "vision": True,
     "quality": 70, "ctx": 262144, "kv": 1.0, "note": "MoE leve, bom com ferramentas."},
    {"id": "devstral-small-2", "name": "Devstral Small 2 24B", "repo": "unsloth/Devstral-Small-2-24B-Instruct-2512-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 14.5, "params_b": 23.6, "active_b": 23.6, "vision": True,
     "quality": 66, "ctx": 393216, "kv": 5.0, "note": ""},
    {"id": "gpt-oss-20b", "name": "gpt-oss 20B", "repo": "unsloth/gpt-oss-20b-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 11.9, "params_b": 20.9, "active_b": 3.6, "vision": False,
     "quality": 58, "ctx": 131072, "kv": 0.6, "note": ""},
    {"id": "gemma-4-12b", "name": "Gemma 4 12B", "repo": "unsloth/gemma-4-12b-it-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 7.4, "params_b": 11.9, "active_b": 11.9, "vision": True,
     "quality": 52, "ctx": 262144, "kv": 1.0, "note": ""},
    {"id": "qwen3.5-9b", "name": "Qwen3.5 9B", "repo": "unsloth/Qwen3.5-9B-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 6.0, "params_b": 9.0, "active_b": 9.0, "vision": True,
     "quality": 50, "ctx": 262144, "kv": 0.5, "note": ""},
    {"id": "qwen3.5-4b", "name": "Qwen3.5 4B", "repo": "unsloth/Qwen3.5-4B-GGUF",
     "quants": ["UD-Q4_K_XL", "Q4_K_M"], "size_gb": 2.9, "params_b": 4.2, "active_b": 4.2, "vision": True,
     "quality": 36, "ctx": 262144, "kv": 0.4, "note": "Para máquinas fracas; limitado como agente."},
]
BY_ID = {m["id"]: m for m in CATALOG}

RAM_BANDWIDTH = 50  # GB/s, RAM dual-channel comum (DDR4-3200 ≈ 51; DDR5 é mais rápida)
EFFICIENCY = 0.6  # fração da banda que vira geração de fato
GOOD_SPEED = 10  # tokens/s a partir do qual o modelo é confortável como agente
MIN_SPEED = 5
MMPROJ_GB = 1.0  # o arquivo de visão (mmproj) carregado junto


def kv_gb(model, ctx):
    """Memória do contexto (cache KV) aproximada, em GB. `kv` no catálogo é o valor para 32k tokens: os modelos
    híbridos (Qwen 3.5+, que só guardam contexto em parte das camadas) e os de janela deslizante (Gemma, gpt-oss)
    gastam bem menos que um denso comum."""
    base = model.get("kv") or (0.5 + 0.08 * min(model["params_b"], 40))
    return base * ctx / 32768


def estimate(model, hw, ctx=32768, vision=False):
    """Se cabe e a velocidade estimada nesta máquina."""
    unified = hw.get("unified_memory")
    vram = max(hw.get("vram_gb") or 0, 0)
    ram = max(hw.get("ram_gb") or 0, 0)
    vram_free = max(vram - 1.0, 0) if vram >= 2 else 0  # o llama.cpp deixa ~1 GB de folga por GPU
    if unified:
        # Mac: CPU e GPU usam a mesma memória. A GPU pega ~2/3 dela (3/4 acima de 36 GB) e o que não couber roda
        # na CPU, lendo da mesma memória; o sistema e os programas abertos ficam com uns 6 GB.
        vram_free = max(ram * (0.75 if ram > 36 else 0.67) - 1, 0)
        ram_free = max(ram - 6 - vram_free, 0)
    else:
        ram_free = max(ram * 0.75 - 2, 0)  # sistema e programas abertos ficam com o resto
    extra = kv_gb(model, ctx) + 1.0 + (MMPROJ_GB if vision and model["vision"] else 0)
    need = model["size_gb"] + extra
    fits = need <= vram_free + ram_free
    gpu_part = min(max((vram_free - extra) / model["size_gb"], 0), 1) if vram_free else 0
    per_param = model["size_gb"] / model["params_b"]
    active = model["active_b"] * per_param  # GB lidos por token
    if model["active_b"] < model["params_b"]:  # MoE: a parte compartilhada vai para a GPU antes dos especialistas
        shared = active * 0.3 if vram_free else 0
        experts = active - shared
        on_gpu = shared + experts * gpu_part
    else:
        on_gpu = active * gpu_part
    on_cpu = active - on_gpu
    gpu_bw = hw.get("gpu_bandwidth") or 0
    cpu_bw = gpu_bw * 0.5 if unified and gpu_bw else RAM_BANDWIDTH  # no Mac a CPU lê a mesma memória rápida
    t = (on_gpu / gpu_bw if gpu_bw and on_gpu else 0) + on_cpu / cpu_bw
    speed = round(EFFICIENCY / t, 1) if t > 0 else 0
    disk = hw.get("disk_free_gb")
    return {"fits": fits, "need_gb": round(need, 1), "speed": speed if fits else 0,
            "gpu_percent": int(round(gpu_part * 100)), "disk_ok": disk is None or disk >= model["size_gb"] + 1}


def rank(hw, ctx=32768, catalog=CATALOG):
    """Modelos na ordem de recomendação: primeiro os que cabem e rodam bem (pela nota), depois os lentos e por
    último os que não cabem. O primeiro da lista é o recomendado."""
    rows = []
    for m in catalog:
        est = estimate(m, hw, ctx)
        if not est["fits"]:
            tier, label = 3, "não cabe"
        elif est["speed"] >= GOOD_SPEED:
            tier, label = 0, "roda bem"
        elif est["speed"] >= MIN_SPEED:
            tier, label = 1, "lento"
        else:
            tier, label = 2, "muito lento"
        rows.append(dict(m, **est, tier=tier, verdict=label))
    rows.sort(key=lambda r: (r["tier"], -r["quality"] if r["tier"] < 3 else r["need_gb"]))
    if rows and rows[0]["tier"] <= 1:
        rows[0]["recommended"] = True
    return rows
