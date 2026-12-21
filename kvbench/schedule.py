#!/usr/bin/env python3
"""Build per-node KV-cache I/O schedules from a multi-turn trace (no storage touched).

  schedule.py build --trace T.jsonl --model mixtral-8x22b --gpu H100 --hosts 16 --nodes 6 \
      --tiers both --local-cap-gib 3000 --shared-cap-gib 20000 --arrival-rate 0.2 --out sched/X
  schedule.py remap --src sched/X --targets 3 --out sched/X-3n

Each simulated GPU server has HBM and DRAM (LRU). Behind them sit the deep tiers:

  --tiers local    one store per GPU server (local NVMe); a session resumed on another server misses
  --tiers shared   one store for the whole fleet (S3 or NFS)
  --tiers both     local first, then shared (production-style stack)

A turn reuses the longest cached prefix of its context, looking in HBM, DRAM, local, shared in
that order; everything after the first miss is recomputed. Per turn the schedule records, per tier:
lookups (stat/HEAD), reads (GET), writes (PUT batches with their time) and deletes (evictions).

Load can be set two ways:
  session mode  --arrival-rate R: sessions arrive as a Poisson stream (R per second) and keep their
                real timeline (prefill, decode, think time). Concurrency = arrival rate x session
                lifetime. Use one schedule per rate; replay at --speedup 1. --sessions N picks or
                clones sessions to have enough.
  rate mode     --node-input-tps: rescale the whole trace timeline to a token rate per client.

Output: node<N>.jsonl (first line {"meta": ...}, then one turn per line) and summary.json.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import math
import os
import sys
import random
import zlib
from pathlib import Path

import traces
import vnodes

from models import (GiB, load_gpus, MODELS, TRACE_BLOCK_TOKENS, kv_bytes_per_token, node_kv_capacity,
                    normalize_gpu, object_bytes)

PRESETS = {
    # LMCache-style: every new chunk written to the deep tiers after prefill; shared hits promoted.
    "write-through": {"write_policy": "through", "shared_policy": "through", "promote": True},
    # Offload-on-eviction chain (HBM -> DRAM -> local -> shared), as in tiered block managers
    # such as Dynamo KVBM: deep tiers only see what falls out of the tier above.
    "evict-chain": {"write_policy": "writeback", "shared_policy": "evict", "promote": True},
}
CLONE_OFFSET = 10 ** 10


class LRU(collections.OrderedDict):
    def __init__(self, cap):
        super().__init__()
        self.cap = cap

    def touch(self, k):
        self.move_to_end(k)

    def add(self, k):
        if k in self:
            self.move_to_end(k)
            return []
        self[k] = None
        out = []
        while len(self) > self.cap:
            out.append(self.popitem(last=False)[0])
        return out


def read_sessions(path):
    sessions = collections.OrderedDict()
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt") as fh:
      for line in fh:
        if line.strip():
            r = json.loads(line)
            sessions.setdefault(r["session_id"], []).append(r)
    return sessions


def pick_sessions(sessions, n, rng):
    """First n sessions; if the trace has fewer, clone sessions with fresh block ids.
    Block ids shared by several sessions (common system prompts) stay shared across clones."""
    items = list(sessions.items())
    if not n or n <= len(items):
        return items[:n] if n else items
    count = collections.Counter(b for _, rows in items for b in {h for r in rows for h in r["hash_ids"]})
    shared_ids = {b for b, c in count.items() if c > 1}
    out = list(items)
    k = 1
    while len(out) < n:
        for sid, rows in items:
            if len(out) >= n:
                break
            clone = [dict(r, hash_ids=[h if h in shared_ids else h + k * CLONE_OFFSET for h in r["hash_ids"]])
                     for r in rows]
            out.append((f"{sid}#{k}", clone))
        k += 1
    return out


def load_turns(items, prefill_tps, decode_tps, starts):
    """Sessions -> turns with absolute start (ms) and full-context block list.
    starts: per-session first-turn time (ms) or None to use the trace timestamp."""
    turns, synth = [], 10 ** 15
    for idx, (sid, rows) in enumerate(items):
        ctx, t, out_acc = [], None, 0
        for i, r in enumerate(rows):
            if i == 0:
                t = starts[idx] if starts is not None else float(r.get("timestamp", 0.0))
            else:
                p = rows[i - 1]
                t += (p["input_length"] / prefill_tps + p["output_length"] / decode_tps) * 1000 \
                    + float(r.get("delay", 0.0))
            ctx = ctx + list(r["hash_ids"])
            turns.append({"sid": sid, "t_ms": t, "blocks": ctx, "isl": len(ctx) * TRACE_BLOCK_TOKENS})
            out_acc += r["output_length"]
            while out_acc >= TRACE_BLOCK_TOKENS:
                synth += 1
                ctx = ctx + [synth]
                out_acc -= TRACE_BLOCK_TOKENS
    turns.sort(key=lambda x: x["t_ms"])
    return turns


def default_prefill_tps(model, gpu, tp):
    try:
        import prefill
        c = prefill.resolve(model, gpu, tp)
        return round(32768 / c.T(32768)), os.path.basename(c.path)
    except SystemExit:
        return 20000.0, "default 20000 tok/s (no prefill curve)"


def build(a):
    rng = random.Random(a.seed)
    preset = PRESETS.get(a.preset, {})
    write_policy = a.write_policy or preset.get("write_policy", "through")
    shared_policy = a.shared_policy or preset.get("shared_policy", "through")
    promote = a.promote if a.promote is not None else preset.get("promote", True)
    use_local, use_shared = a.tiers in ("local", "both"), a.tiers in ("shared", "both")
    if use_local and not a.local_cap_gib:
        raise SystemExit("--tiers local/both needs --local-cap-gib (per GPU server)")
    if a.arrival_rate and a.node_input_tps:
        raise SystemExit("use either --arrival-rate (session mode) or --node-input-tps (rate mode)")

    gpu = normalize_gpu(a.gpu)
    vnode_mode = a.client_ram_gib is not None or a.vnodes is not None
    if vnode_mode:
        # virtual-node tiering: the simulation runs over V virtual inference nodes, one GPU server
        # each; --nodes / --hosts only describe the physical fleet in the legacy mode
        if a.dram_kv_gib is not None:
            raise SystemExit("--dram-kv-gib and --client-ram-gib both size DRAM; give one")
        gpus_per_node = float(a.tp)
        sim_nodes = a.vnodes
        cap = node_kv_capacity(gpu, a.model, a.tp, gpus_per_node, a.weight_bytes)
        hbm_gib = a.hbm_kv_gib if a.hbm_kv_gib is not None else cap["hbm_kv_gib"]
        if a.vnodes is None:
            raise SystemExit("virtual-node mode needs --vnodes V")
        ram_spec = a.client_ram_gib
        if a.dram_alpha is not None:
            if a.client_ram_gib is None:
                raise SystemExit("--dram-alpha sizes DRAM from client RAM; give --client-ram-gib")
            topo = vnodes.topology(ram_spec, a.vnodes, a.dram_alpha, hbm_gib, a.placement)
            topo["dram_source"] = "dram-alpha x aggregate client RAM (override)"
        else:
            topo = vnodes.topology(ram_spec, a.vnodes, 1.0, hbm_gib, a.placement)
            hbm_total = load_gpus()[gpu]["hbm_per_gpu_gib"] * gpus_per_node
            topo.update(vnodes.dram_from_hbm(hbm_total, a.dram_hbm_mult, a.dram_round_pow2))
            topo["dram_alpha"] = None
            topo["total_dram_kv_gib"] = round(topo["dram_kv_gib_per_vnode"] * a.vnodes, 6)
            topo["dram_source"] = (f"{a.dram_hbm_mult:g} x GPU HBM per virtual node"
                                   + (", nearest power of two GiB" if a.dram_round_pow2 else ""))
            if a.client_ram_gib is not None:
                # client RAM is only a physical headroom sanity check here
                agg_per_vnode = sum(topo["client_ram_gib"]) / a.vnodes
                if topo["dram_kv_gib_per_vnode"] > agg_per_vnode:
                    print(f"WARNING: simulated DRAM {topo['dram_kv_gib_per_vnode']:g} GiB/vnode exceeds client RAM "
                          f"{agg_per_vnode:g} GiB/vnode; the clients may not hold the simulated cache", file=sys.stderr)
                topo["client_ram_check_gib_per_vnode"] = round(agg_per_vnode, 3)
        dram_gib = topo["dram_kv_gib_per_vnode"]
        hosts = float(sim_nodes)                   # simulated GPU servers = virtual nodes
        local_gib = a.local_cap_gib or 0           # per virtual node
        phys_hosts = topo["physical_hosts"]
        place = topo["vnode_to_host"]
    else:
        if a.vnodes is not None or a.placement is not None:
            raise SystemExit("--vnodes / --placement need --client-ram-gib")
        if a.hosts:
            gpus_per_node = a.hosts * a.tp / a.nodes
        elif a.fleet_gpus:
            gpus_per_node = a.fleet_gpus / a.nodes
        else:
            gpus_per_node = a.gpus_per_node or a.tp
        sim_nodes = a.nodes
        hosts = gpus_per_node * a.nodes / a.tp
        hosts_per_node = gpus_per_node / a.tp
        cap = node_kv_capacity(gpu, a.model, a.tp, gpus_per_node, a.weight_bytes)
        hbm_gib = a.hbm_kv_gib if a.hbm_kv_gib is not None else cap["hbm_kv_gib"]
        dram_gib = a.dram_kv_gib if a.dram_kv_gib is not None else cap["dram_kv_gib"]
        local_gib = (a.local_cap_gib or 0) * hosts_per_node          # per client node
        phys_hosts = a.nodes
        place = list(range(a.nodes))
    blk_bytes = kv_bytes_per_token(a.model, a.kv_bytes) * TRACE_BLOCK_TOKENS
    nblk = lambda gib: max(1, int(gib * GiB // blk_bytes))
    prefill_tps, prefill_src = (a.prefill_tps, "--prefill-tps") if a.prefill_tps else \
        default_prefill_tps(a.model, gpu, a.tp)

    # ---- sessions and timeline ----
    if a.arrival_rate and a.duration_s and not a.sessions:
        a.sessions = math.ceil(a.arrival_rate * a.duration_s)
    trace_format = getattr(a, "trace_format", "auto") or "auto"
    if trace_format in ("auto", "aiperf", "mooncake") and             (trace_format != "auto" or traces.detect_format(a.trace) == "aiperf"):
        sessions_in, trace_format = read_sessions(a.trace), "aiperf"
    else:
        trace_format, _, sessions_in = traces.schedule_sessions(a.trace, trace_format)
    items = pick_sessions(sessions_in, a.sessions, rng)
    starts = None
    if a.arrival_rate:
        t, starts = 0.0, []
        for _ in items:
            starts.append(t)
            t += rng.expovariate(a.arrival_rate) * 1000
    elif a.stagger_s > 0:
        starts = [rng.uniform(0, a.stagger_s * 1000) for _ in items]
    turns = load_turns(items, prefill_tps, a.decode_tps, starts)
    if not turns:
        raise SystemExit("empty trace")
    t0 = turns[0]["t_ms"]
    span_ms = max(1.0, turns[-1]["t_ms"] - t0)
    scale = 1.0
    if a.node_input_tps > 0:
        scale = (sum(x["isl"] for x in turns) / sim_nodes / (span_ms / 1000)) / a.node_input_tps
    duration_s = span_ms * scale / 1000
    warm_ms, warm_end_ms = a.warmup_frac * duration_s * 1000, math.inf
    if a.arrival_rate:
        # steady state: after concurrency has built up (one mean session lifetime) and until the
        # last arrival (after that, live sessions only fall)
        first, last = {}, {}
        for x in turns:
            first.setdefault(x["sid"], x["t_ms"])
            last[x["sid"]] = x["t_ms"]
        life = sum(last[k] - first[k] for k in first) / len(first)
        arrivals_end = max(first.values()) - t0
        warm_ms, warm_end_ms = min(life, 0.5 * arrivals_end), arrivals_end

    # ---- tiers ----
    H = [LRU(nblk(hbm_gib)) for _ in range(sim_nodes)]
    D = [LRU(nblk(dram_gib) if dram_gib > 0 else 0) for _ in range(sim_nodes)]
    L = [LRU(nblk(local_gib)) for _ in range(sim_nodes)] if use_local else None
    Lav = [dict() for _ in range(sim_nodes)] if use_local else None
    S = LRU(nblk(a.shared_cap_gib) if a.shared_cap_gib else 10 ** 15) if use_shared else None
    Sav = {} if use_shared else None
    vis = float(a.store_visibility_ms)

    meta = {
        "version": 3, "model": a.model, "gpu": gpu, "tp": a.tp, "kv_bytes": a.kv_bytes,
        "chunk_tokens": a.chunk_tokens, "layer_groups": a.layer_groups, "block_tokens": TRACE_BLOCK_TOKENS,
        "bytes_per_token": kv_bytes_per_token(a.model, a.kv_bytes),
        "object_bytes": object_bytes(a.model, a.chunk_tokens, a.tp, a.kv_bytes, a.layer_groups),
        "objects_per_block_per_rank": TRACE_BLOCK_TOKENS // a.chunk_tokens * a.layer_groups,
        "nodes": a.nodes, "hosts": round(hosts, 3), "gpus_per_node": round(gpus_per_node, 3),
        "hbm_kv_gib": round(hbm_gib, 1), "dram_kv_gib": round(dram_gib, 1),
        "tiers": a.tiers, "local_cap_gib_per_host": a.local_cap_gib, "local_cap_gib_per_node": round(local_gib, 1),
        "shared_cap_gib": a.shared_cap_gib, "weights_per_gpu_gib": cap["weights_per_gpu_gib"],
        "preset": a.preset, "write_policy": write_policy, "shared_policy": shared_policy, "promote": promote,
        "routing": a.routing, "store_visibility_ms": vis, "mode": "sessions" if a.arrival_rate else "rate",
        "arrival_rate": a.arrival_rate, "time_scale": scale, "duration_s_at_1x": round(duration_s, 3),
        "warmup_s_at_1x": round(warm_ms / 1000, 3), "stagger_s": a.stagger_s,
        "scored_window_s": [round(warm_ms / 1000, 1), round(min(warm_end_ms, duration_s * 1000) / 1000, 1)],
        "prefill_tps": prefill_tps, "prefill_source": prefill_src, "decode_tps": a.decode_tps,
        "trace": os.path.basename(a.trace), "sessions": len(items), "seed": a.seed,
    }
    if vnode_mode:
        # node<p>.jsonl files are physical hosts; records keep their virtual node in "vnode"
        meta.update(nodes=phys_hosts, hosts=phys_hosts, gpus_per_node=gpus_per_node,
                    local_cap_gib_per_node=round(local_gib, 3), topology=topo,
                    trace_format=trace_format, trace_sha256=traces.sha256_file(a.trace))
    elif trace_format != "aiperf":
        meta.update(trace_format=trace_format, trace_sha256=traces.sha256_file(a.trace))
    os.makedirs(a.out, exist_ok=True)
    for old in Path(a.out).glob("node*.jsonl"):
        old.unlink()
    outs = [open(os.path.join(a.out, f"node{n}.jsonl"), "w") for n in range(phys_hosts)]
    all_recs = []
    for f in outs:
        f.write(json.dumps({"meta": meta}) + "\n")

    tok = collections.Counter()
    ops = collections.Counter()
    wops = collections.Counter()      # ops of turns in the scored window
    sess = {}
    recompute_by_min = collections.Counter()
    occupancy = []  # (t, local blocks total, shared blocks)

    def put_local(n, b, when, rec):
        if b in L[n]:
            L[n].touch(b)
            return
        Lav[n][b] = when
        rec["put_local"].setdefault(round(when, 3), []).append(b)
        ops["put_local"] += 1
        for ev in L[n].add(b):
            Lav[n].pop(ev, None)
            rec["del_local"].append(ev)
            ops["del_local"] += 1
            if use_shared and shared_policy == "evict":
                put_shared(ev, rec["t_ms"], rec)

    def put_shared(b, when, rec):
        if b in Sav:
            return
        Sav[b] = when
        rec["put_shared"].setdefault(round(when, 3), []).append(b)
        ops["put_shared"] += 1
        for ev in S.add(b):
            Sav.pop(ev, None)
            rec["del_shared"].append(ev)
            ops["del_shared"] += 1

    def put_deep(n, b, when, rec):
        """New or evicted KV enters the first deep tier (local if present, else shared)."""
        if use_local:
            put_local(n, b, when, rec)
            if use_shared and shared_policy == "through":
                put_shared(b, when, rec)
        elif use_shared:
            put_shared(b, when, rec)

    for rid, x in enumerate(turns):
        n = zlib.crc32(x["sid"].encode()) % sim_nodes if a.routing == "sticky" else rng.randrange(sim_nodes)
        t = (x["t_ms"] - t0) * scale
        before = ops.copy()
        rec = {"rid": rid, "sid": x["sid"], "t_ms": round(t, 3), "warm": warm_ms <= t <= warm_end_ms, "isl": x["isl"],
               "lookup_local": [], "lookup_shared": [], "get_local": [], "get_shared": [],
               "put_local": {}, "put_shared": {}, "del_local": [], "del_shared": []}
        hh = hd = hl = hs = 0
        blocks = x["blocks"]
        i = len(blocks)
        for j, b in enumerate(blocks):
            if b in H[n]:
                H[n].touch(b); hh += 1
                continue
            if b in D[n]:
                D[n].touch(b); hd += 1
                continue
            if use_local:
                rec["lookup_local"].append(b)
                if b in L[n] and Lav[n][b] <= t:
                    L[n].touch(b); rec["get_local"].append(b); hl += 1
                    continue
            if use_shared:
                rec["lookup_shared"].append(b)
                if Sav.get(b, math.inf) + vis <= t:
                    S.touch(b); rec["get_shared"].append(b); hs += 1
                    continue
            i = j
            break
        recompute = blocks[i:]
        durable_t = t + len(recompute) * TRACE_BLOCK_TOKENS / prefill_tps * 1000
        for b in blocks:                         # context now in HBM; HBM evictions spill to DRAM
            for e in H[n].add(b):
                for e2 in D[n].add(e) if dram_gib > 0 else [e]:
                    if write_policy == "writeback":
                        put_deep(n, e2, t, rec)
        if write_policy == "through":
            for b in recompute:
                put_deep(n, b, durable_t, rec)
        if use_local and promote:
            for b in rec["get_shared"]:
                put_local(n, b, t, rec)
        rec["put_local"] = sorted([k, v] for k, v in rec["put_local"].items())
        rec["put_shared"] = sorted([k, v] for k, v in rec["put_shared"].items())
        rec["del_t_ms"] = round(durable_t, 3)    # evictions land after this turn's loads (pinned blocks)
        rec.update(hit_hbm=hh * TRACE_BLOCK_TOKENS, hit_dram=hd * TRACE_BLOCK_TOKENS,
                   hit_local=hl * TRACE_BLOCK_TOKENS, hit_shared=hs * TRACE_BLOCK_TOKENS,
                   recompute=len(recompute) * TRACE_BLOCK_TOKENS, node=n)
        if vnode_mode:
            rec["vnode"] = n
            rec["node"] = place[n]
        outs[place[n]].write(json.dumps(rec) + "\n")
        if vnode_mode:
            all_recs.append(rec)
        tok.update(hbm=hh, dram=hd, local=hl, shared=hs, recompute=len(recompute))
        ops.update(lookup_local=len(rec["lookup_local"]), lookup_shared=len(rec["lookup_shared"]),
                   get_local=hl, get_shared=hs, resumes=bool(hl or hs))
        if rec["warm"]:
            wops.update(ops - before)
        recompute_by_min[int(t // 60000)] += len(recompute) * TRACE_BLOCK_TOKENS
        last_put = max([t] + [p[0] for p in rec["put_local"] + rec["put_shared"]])
        s = sess.setdefault(x["sid"], [t, last_put])
        s[1] = max(s[1], last_put, durable_t)
        if rid % 50 == 0:
            occupancy.append((sum(len(l) for l in L) if use_local else 0, len(S) if use_shared else 0))
    for f in outs:
        f.close()

    # ---- summary ----
    total = sum(tok.values()) or 1
    span_s = max(duration_s, 1e-9)
    w_lo, w_hi = warm_ms, min(warm_end_ms, duration_s * 1000)
    win_s = max((w_hi - w_lo) / 1000, 1e-9)
    live = sorted([(st, 1) for st, _ in sess.values()] + [(en, -1) for _, en in sess.values()])
    cur = peak = 0
    for _, d in live:
        cur += d
        peak = max(peak, cur)
    mean_live = sum(max(0.0, min(en, w_hi) - max(st, w_lo)) for st, en in sess.values()) / 1000 / win_s
    gpu_mean = sum(recompute_by_min.values()) / span_s / hosts / prefill_tps
    gpu_peak = max(recompute_by_min.values(), default=0) / 60 / hosts / prefill_tps
    gb = lambda nb: round(nb * blk_bytes / 1e9, 3)
    occ_l = [o[0] for o in occupancy] or [0]
    occ_s = [o[1] for o in occupancy] or [0]
    summary = {
        "meta": meta, "turns": len(turns), "sessions": len(sess),
        "concurrency": {"mean_live_sessions": round(mean_live, 1), "peak_live_sessions": peak,
                        "sessions_per_host_mean": round(mean_live / hosts, 2),
                        "resumes_per_s": round(wops["resumes"] / win_s, 3),
                        "note": "mean and rates over the scored (steady-state) window"},

        "token_share": {k: round(v / total, 4) for k, v in tok.items()},
        "resume_turn_share": round(ops["resumes"] / len(turns), 4),
        "gpu_feasibility": {"prefill_tps_per_host": prefill_tps, "mean_util": round(gpu_mean, 3),
                            "peak_minute_util": round(gpu_peak, 3),
                            "feasible": gpu_peak <= 1.0,
                            "note": "share of each GPU server's prefill capacity this load needs"},
        "tiers": {},
    }
    if use_local:
        summary["tiers"]["local"] = {
            "cap_GiB_per_host": a.local_cap_gib, "peak_used_GiB_per_host": round(max(occ_l) * blk_bytes / GiB / hosts, 3),
            "read_GBps_per_host": round(gb(wops["get_local"]) / win_s / hosts, 3),
            "write_GBps_per_host": round(gb(wops["put_local"]) / win_s / hosts, 3),
            "evict_blocks_per_s": round(wops["del_local"] / win_s, 2),
            "ops_blocks": {k: ops[f"{k}_local"] for k in ("lookup", "get", "put", "del")}}
    if use_shared:
        summary["tiers"]["shared"] = {
            "cap_GiB": a.shared_cap_gib or None, "peak_used_GiB": round(max(occ_s) * blk_bytes / GiB, 1),
            "working_set_GiB": round(len(Sav) * blk_bytes / GiB, 1),
            "read_GBps": round(gb(wops["get_shared"]) / win_s, 3), "write_GBps": round(gb(wops["put_shared"]) / win_s, 3),
            "evict_blocks_per_s": round(wops["del_shared"] / win_s, 2),
            "ops_blocks": {k: ops[f"{k}_shared"] for k in ("lookup", "get", "put", "del")}}
    if vnode_mode:
        summary["topology"] = topo
        summary["storage_io_fingerprint"] = {
            "sha256": vnodes.fingerprint(all_recs, meta),
            "ops": len(vnodes.io_stream(all_recs, meta)),
            "definition": "sha256 over every storage-tier lookup/get/put/delete as "
                          "(time_ms, vnode, tier, op, block, bytes), sorted; independent of physical hosts",
        }
        summary["records_per_host"] = [sum(1 for r in all_recs if r["node"] == h) for h in range(phys_hosts)]
    Path(a.out, "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    if not summary["gpu_feasibility"]["feasible"]:
        print(f"WARNING: peak GPU prefill demand is {gpu_peak:.0%} of fleet capacity: no real fleet of "
              f"{hosts:g} servers could generate this load. Lower --arrival-rate or add --hosts.")


def remap(a):
    src = Path(a.src)
    files = sorted(src.glob("node*.jsonl"))
    if not files:
        raise SystemExit(f"no node*.jsonl in {src}")
    meta = json.loads(files[0].read_text().splitlines()[0])["meta"]
    if meta.get("tiers") in ("local", "both"):
        raise SystemExit("remap only works for --tiers shared (local tiers belong to one server)")
    buckets = [[] for _ in range(a.targets)]
    for i, p in enumerate(files):
        lines = p.read_text().splitlines()
        buckets[i % a.targets].extend(json.loads(l) for l in lines[1:] if l.strip())
    meta = dict(meta, nodes=a.targets, gpus_per_node=meta["gpus_per_node"] * len(files) / a.targets,
                remap={"src": str(src), "src_nodes": len(files)})
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for t, rows in enumerate(buckets):
        rows.sort(key=lambda r: r["t_ms"])
        with open(out / f"node{t}.jsonl", "w") as f:
            f.write(json.dumps({"meta": meta}) + "\n")
            f.writelines(json.dumps(r) + "\n" for r in rows)
    if (src / "summary.json").exists():
        s = json.loads((src / "summary.json").read_text())
        s["meta"] = meta
        (out / "summary.json").write_text(json.dumps(s, indent=2))
    print(f"remapped {len(files)} -> {a.targets} nodes in {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="trace -> per-node schedules")
    b.add_argument("--trace", required=True, help="AIPerf/Mooncake-style JSONL with hash_ids (or another "
                                                  "format, see --trace-format)")
    b.add_argument("--trace-format", choices=list(traces.FORMATS), default="auto",
                   help="input trace format (default auto-detect; AIPerf/Mooncake read as before)")
    b.add_argument("--model", required=True, choices=list(MODELS))
    b.add_argument("--gpu", required=True, help="GPU template (gpuprofiles/*.json)")
    b.add_argument("--tp", type=int, default=8, help="tensor parallel size = GPUs per server = objects per chunk")
    b.add_argument("--kv-bytes", type=int, default=2, help="KV element bytes: 2=BF16/FP16, 1=FP8")
    b.add_argument("--weight-bytes", type=float, default=None, help="weight bytes/param override")
    b.add_argument("--chunk-tokens", type=int, default=256, choices=[128, 256, 512])
    b.add_argument("--layer-groups", type=int, default=1,
                   help="split each chunk into N objects (layer-wise transfer: smaller objects)")
    b.add_argument("--nodes", type=int, default=6, help="client UVMs (one replay each)")
    b.add_argument("--hosts", type=float, default=None, help="GPU servers in the simulated fleet")
    b.add_argument("--fleet-gpus", type=float, default=None, help="total GPUs (alternative to --hosts)")
    b.add_argument("--gpus-per-node", type=float, default=None, help="GPUs per client (default TP)")
    b.add_argument("--hbm-kv-gib", type=float, default=None, help="HBM KV per client node (default from GPU)")
    b.add_argument("--dram-kv-gib", type=float, default=None, help="DRAM KV per client node (default from GPU)")
    b.add_argument("--tiers", choices=["local", "shared", "both"], default="shared")
    b.add_argument("--local-cap-gib", type=float, default=None, help="local tier capacity per GPU server")
    b.add_argument("--shared-cap-gib", "--store-cap-gib", type=float, default=0,
                   help="shared tier capacity (0 = unlimited); evictions become DELETEs")
    b.add_argument("--preset", choices=list(PRESETS) + ["custom"], default="write-through",
                   help="connector behaviour: write-through (LMCache-style) or evict-chain (offload on eviction)")
    b.add_argument("--write-policy", choices=["through", "writeback"], default=None,
                   help="override: new KV to the first deep tier after prefill, or only on DRAM eviction")
    b.add_argument("--shared-policy", choices=["through", "evict"], default=None,
                   help="override, --tiers both: write shared with local, or when local evicts")
    b.add_argument("--promote", action=argparse.BooleanOptionalAction, default=None,
                   help="override, --tiers both: copy shared hits into local")
    b.add_argument("--routing", choices=["sticky", "random"], default="sticky")
    b.add_argument("--store-visibility-ms", type=float, default=0.0)
    b.add_argument("--arrival-rate", type=float, default=0, help="session mode: new sessions per second")
    b.add_argument("--sessions", type=int, default=0, help="use N sessions (clone if the trace has fewer)")
    b.add_argument("--duration-s", type=float, default=0,
                   help="session mode: arrivals for this long (sessions = rate x duration)")
    b.add_argument("--stagger-s", type=float, default=0.0, help="rate mode: spread session starts")
    b.add_argument("--node-input-tps", type=float, default=0, help="rate mode: input tok/s per client at 1x")
    b.add_argument("--warmup-frac", type=float, default=0.1)
    b.add_argument("--prefill-tps", type=float, default=None,
                   help="GPU server prefill tok/s (default from the prefill curve at 32k)")
    b.add_argument("--decode-tps", type=float, default=60)
    b.add_argument("--seed", type=int, default=1)
    g = b.add_argument_group("virtual-node tiering (client-memory-scaled, shape-invariant)")
    g.add_argument("--client-ram-gib", default=None,
                   help="usable RAM per physical client host, e.g. 512,512 or 8x128; enables virtual-node mode")
    g.add_argument("--dram-hbm-mult", type=float, default=2.0,
                   help="default DRAM per virtual node = mult x total GPU HBM of that node (default 2.0)")
    g.add_argument("--dram-round-pow2", action=argparse.BooleanOptionalAction, default=True,
                   help="round the HBM-derived DRAM to the nearest power of two GiB, midpoint up (default on)")
    g.add_argument("--dram-alpha", type=float, default=None,
                   help="override: simulated DRAM KV = alpha x aggregate client RAM (needs --client-ram-gib)")
    g.add_argument("--vnodes", type=int, default=None, help="fixed virtual inference node count V")
    g.add_argument("--placement", default=None,
                   help="virtual node -> physical host: 'mod' (default, v %% P) or V comma-separated host indices")
    b.add_argument("--out", required=True)
    r = sub.add_parser("remap", help="same shared-tier workload on a different client count")
    r.add_argument("--src", required=True)
    r.add_argument("--targets", type=int, required=True)
    r.add_argument("--out", required=True)
    a = ap.parse_args()
    build(a) if a.cmd == "build" else remap(a)


if __name__ == "__main__":
    main()
