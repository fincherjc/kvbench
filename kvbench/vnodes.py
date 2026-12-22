"""Shape-invariant virtual-node tiering.

The workload is defined over V virtual inference nodes (one GPU server each), never over the
P physical benchmark client hosts that execute it:

  HBM KV per virtual node    Hv  = GPU KV pool from the GPU profile (models.node_kv_capacity:
                                   HBM - weights - runtime reserve), unless --hbm-kv-gib overrides it
  host DRAM per virtual node Hs  = host_dram_gib_per_8gpu x (GPUs per virtual node / 8)
  usable host DRAM per node  Hu  = 0.75 x Hs (HOST_DRAM_USABLE_FRAC: conservative share of host RAM
                                   left for KV after the OS, runtime and I/O buffers)
  DRAM KV per virtual node   Dv  = min(2 x GPU KV pool Hv, Hu), the SGLang HiCache 2x standard
                                   clipped at 75% of the platform's physical host DRAM, unless
                                   --dram-kv-gib overrides it
  session -> virtual node    crc32(session) % V (sticky) or a seeded draw over V (random)
  virtual node -> physical host  --nodes P physical clients, placement v % P (or --placement map)

Simulated DRAM is metadata for the tier simulation only: it is sized from the GPU server the
virtual node represents, never from the RAM of the physical clients. Because routing, tier sizes
and the tier simulation are all at virtual-node granularity, the aggregate storage I/O stream
depends on (trace, V, GPU server, seed, ...) and not on P. Physical hosts only decide which
node<p>.jsonl file carries a record.
"""
from __future__ import annotations

import hashlib
import json

GiB = 1024 ** 3



class TopologyError(SystemExit):
    pass


DRAM_KV_POOL_MULT = 2.0   # SGLang HiCache default: host DRAM KV tier = 2 x the GPU KV pool
HOST_DRAM_USABLE_FRAC = 0.75   # conservative cap: simulated DRAM KV <= 75% of physical host DRAM


def default_dram_kv(gpus_per_vnode: float, profile: dict, hbm_kv_gib: float) -> dict:
    """DRAM KV per virtual node = min(2 x GPU KV pool, 75% of the platform's physical host DRAM).

    The GPU KV pool is the node's simulated HBM KV (hbm_kv_gib). The clip at
    HOST_DRAM_USABLE_FRAC x host_dram_gib_per_8gpu x (GPUs per virtual node / 8) keeps the tier
    within the RAM the server can realistically give to KV cache, leaving headroom for the OS,
    the inference runtime and I/O buffers."""
    if "host_dram_gib_per_8gpu" not in profile:
        raise TopologyError(f"GPU profile {profile.get('name')!r} has no host_dram_gib_per_8gpu")
    host8 = float(profile["host_dram_gib_per_8gpu"])
    scale = gpus_per_vnode / 8.0
    host = host8 * scale
    usable_host = HOST_DRAM_USABLE_FRAC * host
    want = DRAM_KV_POOL_MULT * float(hbm_kv_gib)
    dram = min(want, usable_host)
    pct = f"{HOST_DRAM_USABLE_FRAC:.0%}"
    src = (f"{DRAM_KV_POOL_MULT:g} x GPU KV pool {float(hbm_kv_gib):.3f} GiB = {want:.3f} GiB"
           + (f", clipped at {pct} of host DRAM {host8:g} GiB x ({gpus_per_vnode:g} GPUs per node / 8)"
              f" = {usable_host:.3f} GiB"
              if want > usable_host else
              f" (within {pct} of host DRAM {host:.3f} GiB = {usable_host:.3f} GiB)"))
    return {
        "host_dram_gib_per_8gpu": host8,
        "host_dram_gib_per_vnode": round(host, 3),
        "host_dram_usable_frac": HOST_DRAM_USABLE_FRAC,
        "usable_host_dram_gib_per_vnode": round(usable_host, 3),
        "hbm_kv_gib_per_vnode": round(float(hbm_kv_gib), 3),
        "dram_kv_pool_mult": DRAM_KV_POOL_MULT,
        "dram_kv_gib_per_vnode": round(dram, 3),
        "dram_source": src,
    }


def parse_placement(spec: str | None, vnodes: int, hosts: int) -> list[int]:
    if not spec or spec == "mod":
        return [v % hosts for v in range(vnodes)]
    try:
        m = [int(x) for x in spec.split(",")]
    except ValueError:
        raise TopologyError(f"--placement {spec!r}: 'mod' or V comma-separated host indices")
    if len(m) != vnodes or any(h < 0 or h >= hosts for h in m):
        raise TopologyError(f"--placement needs {vnodes} host indices in 0..{hosts - 1}")
    if len(set(m)) != hosts:
        raise TopologyError("--placement leaves a client host with no virtual node")
    return m


def topology(vnodes: int, hosts: int | None, hbm_kv_gib: float, dram: dict, placement=None) -> dict:
    """Placement of V virtual nodes on P physical client hosts, plus the DRAM sizing fields."""
    if vnodes is None or vnodes < 1:
        raise TopologyError("--vnodes V must be >= 1 (the fixed virtual inference node count)")
    p = hosts if hosts is not None else 1
    if p < 1:
        raise TopologyError("--nodes P (physical client hosts) must be >= 1")
    place = parse_placement(placement, vnodes, p)
    return {
        "mode": "virtual-nodes",
        "vnodes": vnodes,
        "physical_hosts": p,
        "hbm_kv_gib_per_vnode": hbm_kv_gib,
        **dram,
        "total_dram_kv_gib": round(dram["dram_kv_gib_per_vnode"] * vnodes, 6),
        "placement": "explicit" if placement and placement != "mod" else "v mod P",
        "vnode_to_host": place,
        "vnodes_per_host": [place.count(h) for h in range(p)],
    }


def io_stream(records, meta) -> list:
    """The aggregate storage I/O stream of a schedule: every lookup, GET, PUT and DELETE on the
    local and shared storage tiers, as (time_ms, vnode, tier, op, block, bytes). Independent of
    which physical file holds a record. PUT times are the recorded put times; DELETE times are
    the record's del_t_ms."""
    blk = meta["bytes_per_token"] * meta["block_tokens"]
    out = []
    for r in records:
        v = r.get("vnode", r.get("node"))
        t = r["t_ms"]
        for tier in ("local", "shared"):
            for b in r.get(f"lookup_{tier}", []):
                out.append((t, v, tier, "lookup", b, blk))
            for b in r.get(f"get_{tier}", []):
                out.append((t, v, tier, "get", b, blk))
            for when, bs in r.get(f"put_{tier}", []):
                for b in bs:
                    out.append((when, v, tier, "put", b, blk))
            for b in r.get(f"del_{tier}", []):
                out.append((r.get("del_t_ms", t), v, tier, "delete", b, blk))
    order = {"lookup": 0, "get": 1, "put": 2, "delete": 3}
    out.sort(key=lambda e: (e[0], e[1], e[2], order[e[3]], e[4]))
    return out


def fingerprint(records, meta) -> str:
    h = hashlib.sha256()
    for e in io_stream(records, meta):
        h.update(json.dumps(e, separators=(",", ":")).encode() + b"\n")
    return h.hexdigest()
