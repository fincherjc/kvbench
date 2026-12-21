"""Client-memory-scaled, shape-invariant virtual-node tiering.

The workload is defined over V virtual inference nodes, never over the P physical benchmark
client hosts that execute it:

  usable aggregate client RAM   M   = sum(client_ram_gib)
  total simulated DRAM KV       Dt  = alpha * M
  DRAM KV per virtual node      Dv  = Dt / V
  HBM KV per virtual node       Hv  = from the GPU profile (models.node_kv_capacity for one
                                      GPU server of TP GPUs: HBM - weights - runtime reserve),
                                      unless --hbm-kv-gib overrides it
  session -> virtual node       crc32(session) % V (sticky) or a seeded draw over V (random)
  virtual node -> physical host placement map, default v % P (or an explicit map)

Because routing, tier sizes and the tier simulation are all at virtual-node granularity, the
aggregate storage I/O stream depends on (trace, V, M, alpha, seed, ...) and not on P or on how
M is split across hosts. Physical hosts only decide which node<p>.jsonl file carries a record.
"""
from __future__ import annotations

import hashlib
import json
import math

GiB = 1024 ** 3


class TopologyError(SystemExit):
    pass


def parse_client_ram(spec: str) -> list[float]:
    """'512,512' -> [512.0, 512.0]; '8x128' -> eight hosts of 128 GiB."""
    spec = str(spec).strip()
    try:
        if "x" in spec and "," not in spec:
            n, gib = spec.lower().split("x", 1)
            vals = [float(gib)] * int(n)
        else:
            vals = [float(x) for x in spec.split(",") if x.strip()]
    except ValueError:
        raise TopologyError(f"--client-ram-gib {spec!r}: use GiB per host, comma separated (512,512) or NxGIB (8x128)")
    if not vals or any(v <= 0 for v in vals):
        raise TopologyError(f"--client-ram-gib {spec!r}: need one positive GiB value per client host")
    return vals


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


def nearest_pow2(x: float) -> float:
    """Nearest power of two; an exact midpoint (e.g. 3072 between 2048 and 4096) rounds up.

    Python's round() is banker's rounding, so the midpoint is decided explicitly:
    x rounds up to 2^(e+1) when x >= 1.5 * 2^e, where 2^e <= x < 2^(e+1).
    """
    if x <= 0:
        raise TopologyError(f"cannot round {x} to a power of two")
    e = math.floor(math.log2(x))
    lo = 2.0 ** e
    if lo > x:            # log2 rounding guard
        lo /= 2
    elif lo * 2 <= x:
        lo *= 2
    return lo * 2 if x >= 1.5 * lo else lo


def dram_from_hbm(hbm_total_gib: float, mult: float = 2.0, round_pow2: bool = True) -> dict:
    """Default simulated DRAM per virtual node: mult x the node's total GPU HBM, rounded to the
    nearest power of two GiB. 8x H100 80 GiB: 640 -> 1280 -> 1024. 8x B200 192 GiB: 1536 -> 3072 -> 4096."""
    raw = mult * hbm_total_gib
    return {"dram_hbm_mult": mult, "dram_round_pow2": round_pow2, "hbm_total_gib_per_vnode": hbm_total_gib,
            "dram_raw_gib": raw, "dram_kv_gib_per_vnode": nearest_pow2(raw) if round_pow2 else raw}


def topology(client_ram, vnodes: int, alpha: float, hbm_per_vnode_gib: float, placement=None) -> dict:
    if vnodes is None or vnodes < 1:
        raise TopologyError("--client-ram-gib needs --vnodes V >= 1 (the fixed virtual inference node count)")
    if not 0 < alpha <= 1:
        raise TopologyError(f"--dram-alpha must be in (0, 1], got {alpha}")
    if client_ram is None:
        ram = []
    else:
        ram = parse_client_ram(client_ram) if isinstance(client_ram, str) else list(client_ram)
    p = len(ram) or 1   # no client RAM given: one nominal host, placement only
    place = parse_placement(placement, vnodes, p)
    total = alpha * sum(ram)
    per = [place.count(h) for h in range(p)]
    return {
        "mode": "virtual-nodes",
        "vnodes": vnodes,
        "physical_hosts": p,
        "client_ram_gib": ram,
        "aggregate_client_ram_gib": round(sum(ram), 6),
        "dram_alpha": alpha,
        "total_dram_kv_gib": round(total, 6),
        "dram_kv_gib_per_vnode": total / vnodes,
        "hbm_kv_gib_per_vnode": hbm_per_vnode_gib,
        "placement": "explicit" if placement and placement != "mod" else "v mod P",
        "vnode_to_host": place,
        "vnodes_per_host": per,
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
