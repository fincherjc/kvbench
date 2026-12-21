"""Shape-invariant virtual-node tiering.

The workload is defined over V virtual inference nodes (one GPU server each), never over the
P physical benchmark client hosts that execute it:

  HBM KV per virtual node    Hv  = GPU KV pool from the GPU profile (models.node_kv_capacity:
                                   HBM - weights - runtime reserve), unless --hbm-kv-gib overrides it
  host DRAM per virtual node Hs  = host_dram_gib_per_8gpu x (GPUs per virtual node / 8)
  DRAM KV per virtual node   Dv  = min(--dram-kv-mult x Hv, kv_dram_fraction x Hs)
                                   (--dram-kv-mult default 2.0, kv_dram_fraction default 0.5)
                                   unless --dram-kv-gib overrides it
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

DEFAULT_DRAM_KV_MULT = 2.0
DEFAULT_KV_DRAM_FRACTION = 0.5


class TopologyError(SystemExit):
    pass


def default_dram_kv(hbm_kv_gib: float, gpus_per_vnode: float, profile: dict,
                    mult: float = DEFAULT_DRAM_KV_MULT) -> dict:
    """min(mult x GPU KV pool, kv_dram_fraction x host DRAM of the GPU server), per virtual node."""
    if mult <= 0:
        raise TopologyError(f"--dram-kv-mult must be > 0, got {mult}")
    frac = float(profile.get("kv_dram_fraction", DEFAULT_KV_DRAM_FRACTION))
    host8 = float(profile["host_dram_gib_per_8gpu"])
    host = host8 * gpus_per_vnode / 8.0
    by_pool = mult * round(hbm_kv_gib, 1)   # the GPU KV pool as recorded in the schedule meta
    by_host = frac * host
    return {
        "dram_kv_mult": mult,
        "kv_dram_fraction": frac,
        "host_dram_gib_per_8gpu": host8,
        "host_dram_gib_per_vnode": round(host, 3),
        "dram_from_kv_pool_gib": round(by_pool, 3),
        "dram_host_cap_gib": round(by_host, 3),
        "dram_kv_gib_per_vnode": round(min(by_pool, by_host), 3),
        "dram_source": (f"min({mult:g} x GPU KV pool {hbm_kv_gib:.1f} GiB, "
                        f"{frac:g} x host DRAM {host:.0f} GiB per virtual node)"),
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
