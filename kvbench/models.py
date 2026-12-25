"""Model KV geometry, weight footprint, and GPU templates.

Everything that turns "model X on GPU Y with TP=N" into bytes:

  KV bytes per token = 2 (K,V) x KV layers x KV heads x head_dim x KV dtype bytes
  object bytes       = KV bytes per token x chunk tokens / (TP x layer groups)
                       (one object per chunk per rank, or per layer group with layer-wise transfer)
  HBM KV per node    = (HBM per GPU - weights per GPU - runtime reserve) x GPUs

Weights and KV have separate data types (e.g. gpt-oss ships MXFP4 weights; KV may be BF16 or FP8).
Verify geometry against each model's config.json before publishing results.
"""
from __future__ import annotations

import json
import os
import re

GiB = 1024 ** 3
TRACE_BLOCK_TOKENS = 512  # AIPerf agentic-code hash_ids are 512-token blocks

# name: KV layers, KV heads, head_dim, parameters, default weight bytes/param, note
MODELS = {
    "mistral-small-24b": (40, 8, 128, 24e9, 2.0, "Mistral Small 3 24B dense, Apache 2.0"),
    "mixtral-8x22b": (56, 8, 128, 141e9, 2.0, "Mixtral 8x22B MoE, Apache 2.0"),
    # 36 layers alternate full / 128-token sliding window; only the 18 full layers grow with
    # context. The fixed sliding-window state (~4.5 MiB/sequence at 16-bit) is not stored per chunk.
    "gpt-oss-120b": (18, 8, 64, 117e9, 0.55, "gpt-oss-120b MoE, Apache 2.0, MXFP4 weights"),
    "dense-320k": (80, 8, 128, 70e9, 2.0, "Parametric large dense (Llama-3.1-70B-like geometry)"),
    # Llama-3.1-Nemotron-70B-Instruct: same KV geometry as Llama-3.1-70B (80 layers, 8 KV heads,
    # head_dim 128). BF16 KV is 320 KiB/token. At TP=4 a 256-token chunk is four 20 MiB rank objects.
    "llama-3.1-nemotron-70b": (80, 8, 128, 70e9, 2.0,
                              "Llama-3.1-Nemotron-70B-Instruct-HF, Llama-3.1-70B KV geometry"),
    # Harness self-test only: tiny objects so tests run against a mock S3 in memory.
    "tiny-test": (2, 1, 64, 1e8, 2.0, "TEST ONLY - not a real model"),
}

# CLI aliases that argparse and --model accept. Values are canonical MODELS keys.
MODEL_ALIASES = {
    "nemotron-70b": "llama-3.1-nemotron-70b",
    "nvidia/Llama-3.1-Nemotron-70B-Instruct-HF": "llama-3.1-nemotron-70b",
}

_GPU_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gpuprofiles")


def canonical_model(model: str) -> str:
    """Resolve a --model name or alias to a MODELS key."""
    if model in MODELS:
        return model
    if model in MODEL_ALIASES:
        return MODEL_ALIASES[model]
    raise KeyError(model)


def model_choices() -> list[str]:
    """Canonical model names plus CLI aliases, for argparse --model."""
    return list(MODELS) + [a for a in MODEL_ALIASES if a not in MODELS]


def kv_bytes_per_token(model: str, kv_bytes: int = 2) -> int:
    layers, heads, hdim = MODELS[canonical_model(model)][:3]
    return 2 * layers * heads * hdim * kv_bytes


def object_bytes(model: str, chunk_tokens: int, tp: int, kv_bytes: int = 2, layer_groups: int = 1) -> int:
    """One object = one chunk, one TP rank, one layer group (layer_groups > 1 models layer-wise transfer)."""
    total = kv_bytes_per_token(canonical_model(model), kv_bytes) * chunk_tokens
    if total % (tp * layer_groups):
        raise ValueError(f"chunk bytes {total} not divisible by TP={tp} x layer groups={layer_groups}")
    return total // (tp * layer_groups)


def object_key(prefix: str, model: str, chunk_tokens: int, tp: int, block: int, sub: int, rank: int) -> str:
    return f"{prefix}/{model}/c{chunk_tokens}tp{tp}/{block % 1024:04d}/{block}_{sub}_r{rank}"


# ---------------- GPU templates ----------------
def load_gpus() -> dict[str, dict]:
    gpus = {}
    for fn in sorted(os.listdir(_GPU_DIR)):
        if fn.endswith(".json"):
            with open(os.path.join(_GPU_DIR, fn)) as fh:
                d = json.load(fh)
            d.setdefault("name", fn[:-5])
            d.setdefault("aliases", [])
            gpus[d["name"]] = d
    return gpus


def normalize_gpu(label: str) -> str:
    """'H100x8 TP8 BF16', 'h100', 'HGX B200' -> profile name."""
    s = (label or "").strip()
    gpus = load_gpus()
    if s in gpus:
        return s
    up = s.upper()
    for name, g in gpus.items():
        if up == name.upper() or any(up == a.upper() for a in g["aliases"]):
            return name
    compact = re.sub(r"\s+", "", up)
    for name in sorted(gpus, key=len, reverse=True):  # longest first: H100-NVL before H100
        if compact.startswith(name.upper().replace(" ", "")):
            return name
    raise ValueError(f"unknown GPU {label!r}; known: {', '.join(gpus)}")


def weights_per_gpu_gib(model: str, tp: int, weight_bytes: float | None = None) -> float:
    params, wb = MODELS[canonical_model(model)][3], MODELS[canonical_model(model)][4]
    return params * (weight_bytes if weight_bytes is not None else wb) / tp / GiB


def node_kv_capacity(gpu: str, model: str, tp: int, gpus: float | None = None,
                     weight_bytes: float | None = None) -> dict:
    """HBM KV capacity (GiB) for one client node representing `gpus` GPUs (default TP)."""
    g = load_gpus()[normalize_gpu(gpu)]
    gpus = float(gpus or tp)
    w = weights_per_gpu_gib(model, tp, weight_bytes)
    per_gpu = g["hbm_per_gpu_gib"] - w - g["runtime_reserve_per_gpu_gib"]
    if per_gpu <= 0:
        raise SystemExit(f"{g['name']} has no KV headroom for {model} at TP={tp}: "
                         f"HBM {g['hbm_per_gpu_gib']} - weights {w:.1f} - reserve "
                         f"{g['runtime_reserve_per_gpu_gib']} GiB per GPU")
    return {
        "gpu": g["name"], "gpus_per_node": gpus, "weights_per_gpu_gib": round(w, 2),
        "hbm_kv_gib": round(per_gpu * gpus, 2),
    }


if __name__ == "__main__":
    print(f"{'model':18} {'KiB/token':>9} {'256-tok chunk MiB':>18} {'TP8 object MiB':>15}")
    for m in MODELS:
        b = kv_bytes_per_token(m)
        print(f"{m:18} {b/1024:9.1f} {b*256/2**20:18.2f} {b*256/8/2**20:15.3f}")
