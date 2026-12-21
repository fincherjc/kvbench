"""Score one replay run. Gates use only what storage controls; trace-dependent numbers (hit rates,
modeled TTFT) are context, never gated.

Turn level (what a resuming user feels; all deep tiers together)
  M1 token-rate margin   p5 over warm resume turns of  recompute_time / hydration_time
                         (how many times faster the deep tiers deliver a prefix than the GPU recomputes it)
                         needs >= 100 qualifying turns, else UNSCORED; also shown at GPU +-30%
  M5 resume latency      p95 hydration of warm resume turns fetching 8k-64k tokens <= budget
                         (independent of the prefill curve)
Per tier (local, shared: the binding tier is named)
  M2 read keep-up        issue window / time until the tier's last read finished (>= 0.95), the tier's
                         fetch p95 not growing, no abandoned reads
  M3 write absorption    bytes dropped <= 1%, write lag p99 bounded and not growing, none abandoned
  M4 read-after-write    resume turns that found a planned object missing in this tier <= 1%
Validity
  client-bound           > 1% of reads dispatched late, the clients were busy (or no storage backlog
                         explains it) and storage was below 85% of its ceiling -> INVALID.
                         Lateness explained by a storage backlog (reads piling up while clients are
                         idle) is the storage failing M2, not an invalid run.
  hard errors            any object error (not 404) fails the run
  capacity               shared working set vs storage cache: cache-resident results describe the cache
"""
from __future__ import annotations

import collections
import csv
import glob
import json
import math
import os

GATES = {
    "margin_k": 2.0,              # M1
    "margin_min_store_tokens": 8192,
    "margin_min_turns": 100,
    "gpu_band": 0.30,             # M1 sensitivity: GPU 30% faster / slower than the curve
    "resume_budget_ms": 1000.0,   # M5 (0 = off)
    "resume_max_tokens": 65536,
    "read_keepup_min": 0.95,      # M2
    "growth_max": 2.0,            # M2/M3: last-third p95 <= growth_max x first-third p95 (+1 s slack)
    "put_drop_max": 0.01,         # M3
    "put_lag_p99_max_s": 10.0,    # M3
    "raw_miss_max": 0.01,         # M4
    "late_max": 0.01,             # validity
    "client_bound_ceiling_frac": 0.85,
    "cpu_warn_frac": 0.8,         # host CPU
    "rank_busy_max": 0.85,        # one rank's event loop
}
TIERS = ("local", "shared")
STORE_BUCKETS = [(8192, 32768, "8-32k"), (32768, 65536, "32-64k"), (65536, 131072, "64-128k"),
                 (131072, 10 ** 12, ">=128k")]
ISL_BUCKETS = [(16384, 32768, "16-32k"), (32768, 65536, "32-64k"), (65536, 131072, "64-128k"),
               (131072, 10 ** 12, ">=128k")]


def pct(xs, p):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def _num(x, nd=2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x, nd)


def load_schedule(d):
    meta, reqs = None, {}
    for f in sorted(glob.glob(os.path.join(d, "node*.jsonl"))):
        with open(f) as fh:
            meta = json.loads(fh.readline())["meta"]
            for line in fh:
                r = json.loads(line)
                reqs[r["rid"]] = r
    if meta is None:
        raise SystemExit(f"no schedule in {d}")
    if meta.get("version", 2) < 3:
        raise SystemExit(f"{d} is a kvbench v2 schedule; rebuild it with this version")
    sp = os.path.join(d, "summary.json")
    return meta, reqs, (json.load(open(sp)) if os.path.exists(sp) else {})


def tiers_of(meta):
    t = meta.get("tiers", "shared")
    return list(TIERS) if t == "both" else [t]


def _thirds_growth(rows, g):
    if len(rows) < 30:
        return None, None, True
    rows = sorted(rows)
    n = len(rows) // 3
    first = pct([v for _, v in rows[:n]], 95)
    last = pct([v for _, v in rows[-n:]], 95)
    return first, last, last <= g["growth_max"] * first + 1.0


def bins_gbps(events, w0, w1, width=1.0):
    if w1 <= w0:
        return []
    nb = max(1, int(math.ceil((w1 - w0) / width)))
    b = [0.0] * nb
    for t, n in events:
        if w0 <= t < w1:
            b[int((t - w0) / width)] += n
    return [x / width / 1e9 for x in b]


def turn_type(s):
    l, sh = s["hit_local"], s["hit_shared"]
    return "local only" if l and not sh else "shared only" if sh and not l else "local + shared"


def score_run(logdir, sched_dir, curve, ceilings=None, storage_cache_gib=None, gates=None):
    """ceilings: {tier: GB/s} (measured GET ceilings), optional."""
    g = dict(GATES, **(gates or {}))
    ceilings = ceilings or {}
    meta, reqs, summary = load_schedule(sched_dir)
    tiers = tiers_of(meta)
    runs = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(logdir, "node*_run.json")))]
    if not runs:
        raise SystemExit(f"no node*_run.json in {logdir}")
    speed = float(runs[0]["speedup"])
    obj_bytes = meta["object_bytes"]
    block_bytes_all_ranks = obj_bytes * meta["objects_per_block_per_rank"] * meta["tp"]
    stats = [json.load(open(f)) for f in glob.glob(os.path.join(logdir, "node*_r*_stats.json"))]

    # ---- per turn (merge ranks) ----
    turns = {}
    for f in glob.glob(os.path.join(logdir, "node*_r*_req.csv")):
        for r in csv.DictReader(open(f)):
            rid = int(r["rid"])
            t = turns.setdefault(rid, {"sched": float(r["sched"]), "done": 0.0, "lookup_s": 0.0, "errors": 0,
                                       "warm": r["warm"] == "1",
                                       **{f"{k}_{n}": 0 for k in ("bytes", "missing", "n_get") for n in TIERS},
                                       **{f"done_{n}": 0.0 for n in TIERS}})
            t["done"] = max(t["done"], float(r["done"]))
            t["lookup_s"] = max(t["lookup_s"], float(r["lookup_done"]) - float(r["issue"]))
            # each tier's own time: its lookups + its GETs (the shared tier's lookups don't count against local)
            iss, ll, lk = float(r["issue"]), float(r["lookup_local_done"]), float(r["lookup_done"])
            own = {"local": (ll - iss) + max(float(r["local_done"]) - lk, 0.0),
                   "shared": (lk - ll) + max(float(r["shared_done"]) - lk, 0.0)}
            for n in TIERS:
                t[f"own_{n}"] = max(t.get(f"own_{n}", 0.0), own[n] + (float(r["issue"]) - t["sched"]))
            t["errors"] += int(r["errors"])
            for n in TIERS:
                t[f"done_{n}"] = max(t[f"done_{n}"], float(r[f"{n}_done"]))
                for k in ("bytes", "missing", "n_get"):
                    t[f"{k}_{n}"] += int(r[f"{k}_{n}"])
    hydr = {rid: t for rid, t in turns.items() if t["n_get_local"] + t["n_get_shared"] > 0}
    warm = {rid: t for rid, t in hydr.items() if t["warm"]} or hydr
    w0 = min((t["sched"] for t in warm.values()), default=0.0)
    w1 = max((t["sched"] for t in warm.values()), default=0.0)
    window = max(w1 - w0, 1e-9)

    # ---- object log ----
    lat = {n: {"g": [], "h": []} for n in TIERS}
    comp = {n: [] for n in TIERS}
    err_obj = collections.Counter()
    for f in glob.glob(os.path.join(logdir, "node*_r*_obj.csv")):
        for r in csv.DictReader(open(f)):
            n = r["tier"]
            if r["status"].startswith("err"):
                err_obj[n] += 1
                continue
            if r["status"] != "ok":
                continue
            ms = float(r["lat_ms"])
            lat[n][r["op"]].append(ms)
            if r["op"] == "g":
                comp[n].append((float(r["start"]) + ms / 1000, int(r["bytes"])))
    for n in TIERS:
        if not comp[n]:                         # --no-log-objects: bytes at the tier's turn completion
            comp[n] = [(t[f"done_{n}"], t[f"bytes_{n}"]) for t in hydr.values() if t[f"bytes_{n}"]]

    # ---- writes ----
    puts = {n: [] for n in TIERS}
    put_err = collections.Counter()
    for f in glob.glob(os.path.join(logdir, "node*_r*_put.csv")):
        for r in csv.DictReader(open(f)):
            put_err[r["tier"]] += int(r["errors"])
            if r["op"] == "put":
                puts[r["tier"]].append({"sched": float(r["sched"]), "done": float(r["done"]),
                                        "bytes": int(r["bytes"]), "dropped": r["dropped"] == "1"})

    # ---- turn level: M1, M5 ----
    rows = []
    for rid, t in warm.items():
        if t["missing_local"] or t["missing_shared"] or t["errors"]:
            continue
        s = reqs[rid]
        mem = s["hit_hbm"] + s["hit_dram"]
        deep = s["hit_local"] + s["hit_shared"]
        hyd = max(t["done"] - t["sched"], 1e-6)
        rec = curve.recompute_s(mem, mem + deep) if curve else None
        rows.append({"rid": rid, "deep": deep, "isl": s["isl"], "mem": mem, "hyd": hyd, "type": turn_type(s),
                     "lookup_s": t["lookup_s"], "rec": rec, "margin": rec / hyd if rec is not None else None,
                     "tok_s": deep / hyd})
    gated = [r for r in rows if r["deep"] >= g["margin_min_store_tokens"]]
    m1 = {"n": len(gated), "k": g["margin_k"], "min_store_tokens": g["margin_min_store_tokens"],
          "min_turns": g["margin_min_turns"]}
    if curve is None or not curve.calibrated:
        m1.update(status="unscored", why="no calibrated prefill curve for this model/GPU/TP")
    elif len(gated) < g["margin_min_turns"]:
        m1.update(status="unscored", why=f"only {len(gated)} warm resume turns fetched >= "
                                         f"{g['margin_min_store_tokens']} tokens (need {g['margin_min_turns']})")
    else:
        ms = [r["margin"] for r in gated]
        p5 = pct(ms, 5)
        band = g["gpu_band"]
        fast, slow = p5 / (1 + band), p5 / (1 - band)          # GPU faster -> less recompute time -> lower margin
        m1.update(status="pass" if p5 >= g["margin_k"] else "fail", margin_p5=_num(p5),
                  margin_p50=_num(pct(ms, 50)), margin_p5_gpu_faster=_num(fast), margin_p5_gpu_slower=_num(slow),
                  robust=fast >= g["margin_k"], gpu_band=band,
                  storage_tok_s_p5=_num(pct([r["tok_s"] for r in gated], 5), 0),
                  gpu_tok_s_p50=_num(pct([r["deep"] / r["rec"] for r in gated if r["rec"]], 50), 0))
    res_rows = [r for r in rows if g["margin_min_store_tokens"] <= r["deep"] < g["resume_max_tokens"]]
    if not g["resume_budget_ms"]:
        m5 = {"status": "n/a", "why": "no resume budget set"}
    elif len(res_rows) < 20:
        m5 = {"status": "unscored", "why": f"only {len(res_rows)} resume turns of 8k-64k tokens", "n": len(res_rows)}
    else:
        p95 = pct([r["hyd"] for r in res_rows], 95) * 1000
        m5 = {"status": "pass" if p95 <= g["resume_budget_ms"] else "fail", "n": len(res_rows),
              "hyd_p95_ms": _num(p95, 1), "hyd_p50_ms": _num(pct([r["hyd"] for r in res_rows], 50) * 1000, 1),
              "budget_ms": g["resume_budget_ms"]}

    def group(rs):
        return {"n": len(rs), "hyd_p50_ms": _num(pct([r["hyd"] for r in rs], 50) * 1000, 1),
                "hyd_p95_ms": _num(pct([r["hyd"] for r in rs], 95) * 1000, 1),
                "lookup_p95_ms": _num(pct([r["lookup_s"] for r in rs], 95) * 1000, 1),
                "storage_tok_s_p5": _num(pct([r["tok_s"] for r in rs], 5), 0),
                "margin_p5": _num(pct([r["margin"] for r in rs if r["margin"] is not None], 5)),
                "margin_p50": _num(pct([r["margin"] for r in rs if r["margin"] is not None], 50))}
    by_store = [dict(bucket=name, **group(b)) for lo, hi, name in STORE_BUCKETS
                if (b := [r for r in rows if lo <= r["deep"] < hi])]
    by_type = [dict(type=k, **group(b)) for k in ("local only", "shared only", "local + shared")
               if (b := [r for r in gated if r["type"] == k])]

    # ---- per tier: M2, M3, M4, throughput, latency ----
    abandoned_reads = sum(s.get("abandoned_reads", 0) for s in stats)
    per = {}
    for n in tiers:
        tw = {rid: t for rid, t in warm.items() if t[f"n_get_{n}"]}
        offered = sum(len(reqs[rid][f"get_{n}"]) * block_bytes_all_ranks for rid in tw)
        delivered = sum(t[f"bytes_{n}"] for t in tw.values())
        finish = max((t["sched"] + t[f"own_{n}"] for t in tw.values()), default=w1)
        keepup = window / max(finish - w0, 1e-9) if offered and window > 1 else None
        f1, f3, f_ok = _thirds_growth([(t["sched"], t[f"own_{n}"]) for t in tw.values()], g)
        bins = bins_gbps(comp[n], w0, w1 + 1.0)
        m2_ok = keepup is not None and keepup >= g["read_keepup_min"] and f_ok and abandoned_reads == 0
        m2 = {"status": "pass" if m2_ok else ("n/a" if not tw else "unscored" if keepup is None else "fail"),
              "keepup": _num(keepup, 3), "fetch_p95_first_third_s": _num(f1, 3), "fetch_p95_last_third_s": _num(f3, 3),
              "growth_ok": f_ok, "abandoned_reads": abandoned_reads, "turns": len(tw),
              "offered_GBps": _num(offered / window / 1e9), "delivered_GBps": _num(delivered / max(finish - w0, 1e-9) / 1e9),
              "peak_1s_GBps": _num(max(bins) if bins else 0.0)}
        wp = [p for p in puts[n] if w0 <= p["sched"] <= w1] or puts[n]
        pb = sum(p["bytes"] for p in wp)
        db = sum(p["bytes"] for p in wp if p["dropped"])
        lag = [(p["sched"], p["done"] - p["sched"]) for p in wp if not p["dropped"]]
        l1, l3, l_ok = _thirds_growth(lag, g)
        lag_p99 = pct([v for _, v in lag], 99) if lag else None
        ab_w = sum(s.get("per_tier", {}).get(n, {}).get("abandoned_writes", 0) for s in stats)
        drop = db / pb if pb else 0.0
        if not puts[n]:
            m3 = {"status": "n/a", "why": "no writes (read-only run)"}
        else:
            ok = (drop <= g["put_drop_max"] and (lag_p99 is None or lag_p99 <= g["put_lag_p99_max_s"])
                  and l_ok and ab_w == 0)
            m3 = {"status": "pass" if ok else "fail", "drop_frac": _num(drop, 4), "lag_p99_s": _num(lag_p99, 3),
                  "lag_p95_first_third_s": _num(l1, 3), "lag_p95_last_third_s": _num(l3, 3), "growth_ok": l_ok,
                  "abandoned_writes": ab_w, "offered_GBps": _num(pb / window / 1e9),
                  "absorbed_GBps": _num((pb - db) / window / 1e9),
                  "peak_1s_GBps": _num(max(bins_gbps([(p["done"], p["bytes"]) for p in wp if not p["dropped"]],
                                                     w0, w1 + 1.0) or [0.0]))}
        miss = sum(1 for t in tw.values() if t[f"missing_{n}"])
        m4 = {"status": "n/a" if not tw else "pass" if miss / len(tw) <= g["raw_miss_max"] else "fail",
              "missing_turn_frac": _num(miss / len(tw), 4) if tw else None, "missing_turns": miss, "turns": len(tw)}
        ceil = ceilings.get(n)
        per[n] = {"M2": m2, "M3": m3, "M4": m4, "errors": err_obj[n] + put_err[n],
                  "ceiling_GBps": ceil, "peak_vs_ceiling": _num(m2["peak_1s_GBps"] / ceil, 3) if ceil else None,
                  "latency_ms": {op: {"n": len(v), "p50": _num(pct(v, 50)), "p99": _num(pct(v, 99)),
                                      "p999": _num(pct(v, 99.9))}
                                 for op, v in (("GET", lat[n]["g"]), ("HEAD", lat[n]["h"])) if v},
                  "target": (runs[0].get("targets") or {}).get(n)}

    # ---- validity ----
    hard_errors = sum(p["errors"] for p in per.values())
    late = sum(s.get("late", 0) for s in stats)
    read_events = sum(s.get("read_events", 0) for s in stats)
    late_frac = late / read_events if read_events else 0.0
    cpu_s = sum(s.get("cpu_s", 0) for s in stats)
    wall = max((s.get("wall_s", 0) for s in stats), default=0) or 1e-9
    cpus = sum(r.get("cpus") or 0 for r in runs) or None
    cpu_frac = cpu_s / (wall * cpus) if cpus else None
    rank_busy = max((s.get("cpu_s", 0) / s["wall_s"] for s in stats if s.get("wall_s")), default=0.0)
    clients_busy = (cpu_frac or 0) > g["cpu_warn_frac"] or rank_busy > g["rank_busy_max"]
    backlog = [n for n, p in per.items() if p["M2"]["status"] == "fail"]
    near_ceiling = any((p["peak_vs_ceiling"] or 0) >= g["client_bound_ceiling_frac"] for p in per.values())
    late_bad = late_frac > g["late_max"]
    client_bound = late_bad and not near_ceiling and (clients_busy or not backlog)
    gb_moved = (sum(t["bytes_local"] + t["bytes_shared"] for t in hydr.values())
                + sum(p["bytes"] for n in tiers for p in puts[n] if not p["dropped"])) / 1e9
    shared_ws = (summary.get("tiers", {}).get("shared") or {}).get("working_set_GiB")
    if "shared" not in tiers:
        capacity = "n/a (no shared tier)"
    elif storage_cache_gib and shared_ws is not None:
        capacity = "flash-bound" if shared_ws > 2 * storage_cache_gib else (
            "cache-resident" if shared_ws <= storage_cache_gib else "partly cached")
    else:
        capacity = "unknown"
    validity = {"client_bound": client_bound, "late_frac": _num(late_frac, 4),
                "late_explained_by_backlog": late_bad and not client_bound and bool(backlog),
                "client_cpu_frac": _num(cpu_frac, 3), "busiest_rank_frac": _num(rank_busy, 3),
                "client_cpu_s_per_GB": _num(cpu_s / gb_moved, 3) if gb_moved else None,
                "hard_errors": hard_errors, "capacity": capacity, "shared_working_set_GiB": shared_ws,
                "storage_cache_gib": storage_cache_gib}

    # ---- verdict ----
    # Tier failures first (they cause turn-level failures), the most backlogged tier first.
    failed = []
    for n, p in sorted(per.items(), key=lambda kv: kv[1]["M2"].get("keepup") or 9):
        failed += [f"{n} {k}" for k in ("M2", "M3", "M4") if p[k]["status"] == "fail"]
        if p["errors"]:
            failed.append(f"{n} errors")
    failed += [k for k, m in (("M5", m5), ("M1", m1)) if m["status"] == "fail"]
    if client_bound:
        verdict, why = "INVALID", ("load generator fell behind while storage had headroom "
                                   "(add clients or lower --get-inflight per process, then rerun)")
    elif failed:
        verdict, why = "FAIL", "failed: " + ", ".join(failed)
    elif m1["status"] == "unscored":
        verdict, why = "UNSCORED", "I/O gates passed; M1 unscored: " + m1["why"]
    else:
        verdict, why = "PASS", "all storage gates passed"
    binding = failed[:1] or None
    warnings = []
    if validity["late_explained_by_backlog"]:
        warnings.append(f"{late_frac:.1%} of reads dispatched late, with clients idle and reads piling up in "
                        f"{', '.join(backlog)}: scored as a storage backlog (M2), not an invalid run")
    if capacity == "cache-resident":
        warnings.append("shared working set fits the storage cache: this measures the cache, not flash")
    if capacity == "unknown":
        warnings.append("storage cache size not given (--storage-cache-gib): cannot tell cache from flash")
    if cpu_frac is not None and cpu_frac > g["cpu_warn_frac"]:
        warnings.append(f"client CPU {cpu_frac:.0%} busy: results may be client-limited")
    if rank_busy > g["rank_busy_max"]:
        warnings.append(f"busiest rank process {rank_busy:.0%} busy: one event loop may be the limit")
    if m1.get("status") in ("pass", "fail") and not m1.get("robust") and m1["status"] == "pass":
        warnings.append(f"M1 passes at the prefill curve but not with a GPU {g['gpu_band']:.0%} faster "
                        f"({m1['margin_p5_gpu_faster']}x): the margin is thin")
    if not ceilings:
        warnings.append("no ceiling measurement: client-bound check is weaker")

    # ---- context: modeled TTFT (not gated) ----
    ttft = []
    if curve is not None:
        for lo, hi, name in ISL_BUCKETS:
            b = [r for r in rows if lo <= r["isl"] < hi]
            if not b:
                continue
            nostore = [curve.recompute_s(r["mem"], r["isl"]) for r in b]
            hit = [r["hyd"] + curve.recompute_s(r["mem"] + r["deep"], r["isl"]) for r in b]
            ratio = [x / h for x, h in zip(nostore, hit) if h > 0]
            ttft.append({"bucket": name, "n": len(b), "recompute_p50_s": _num(pct(nostore, 50), 3),
                         "with_storage_p50_s": _num(pct(hit, 50), 3), "with_storage_p95_s": _num(pct(hit, 95), 3),
                         "speedup_p50": _num(pct(ratio, 50)), "speedup_p5": _num(pct(ratio, 5))})

    conc = summary.get("concurrency") or {}
    return {
        "logdir": logdir, "sched_dir": sched_dir, "verdict": verdict, "why": why, "binding": binding,
        "warnings": warnings, "speedup": speed, "run_id": runs[0].get("run_id"),
        "read_only": bool(runs[0].get("no_puts")), "lookups": not runs[0].get("no_lookups"), "nodes": len(runs),
        "tiers": tiers, "window_s": _num(window, 1),
        "turn_rate": _num(len(reqs) * speed / max(meta.get("duration_s_at_1x") or 1, 1e-9)),
        "load": {"mean_live_sessions": _num((conc.get("mean_live_sessions") or 0) * speed, 1),
                 "peak_live_sessions": conc.get("peak_live_sessions"),
                 "resumes_per_s": _num((conc.get("resumes_per_s") or 0) * speed, 2),
                 "hosts": _num((meta.get("hosts") or 0) * speed, 2),
                 "gpus": _num((meta.get("hosts") or 0) * meta["tp"] * speed, 1),
                 "gpu_util_peak": (summary.get("gpu_feasibility") or {}).get("peak_minute_util")},
        "turn": {"M1": m1, "M5": m5, "by_store_tokens": by_store, "by_turn_type": by_type,
                 "all_resumes": group(rows) if rows else None},
        "tier": per, "validity": validity, "ttft_model": ttft,
        "schedule": {k: meta.get(k) for k in ("model", "gpu", "tp", "kv_bytes", "chunk_tokens", "layer_groups",
                                              "object_bytes", "nodes", "hosts", "gpus_per_node", "hbm_kv_gib",
                                              "dram_kv_gib", "tiers", "local_cap_gib_per_host", "shared_cap_gib",
                                              "preset", "write_policy", "shared_policy", "promote", "routing",
                                              "mode", "arrival_rate", "trace", "duration_s_at_1x")},
        "workload": {"token_share": summary.get("token_share"), "resume_turn_share": summary.get("resume_turn_share"),
                     "sessions": summary.get("sessions"), "concurrency": conc,
                     "tiers": summary.get("tiers")},
        "prefill": curve.info() if curve else None, "gates": g,
    }


def score_aeiou_run(
    telemetry: dict,
    *,
    headroom: dict | None = None,
    schedule_summary: dict | None = None,
    gates: dict | None = None,
    headroom_gates: dict | None = None,
    fs_separation_ok: bool | None = None,
    clock_skew_ms: float = 0.0,
    clock_skew_max_ms: float = 50.0,
    config_match: bool = True,
    m1_margin_p5: float | None = None,
    raw_miss_frac: float = 0.0,
    put_lag_p99_s: float = 0.0,
    read_keepup: float = 1.0,
    abandoned_reads: int = 0,
    abandoned_writes: int = 0,
    storage_errors: int = 0,
) -> dict:
    """Score an aeiou-executed kvbench run with headroom-aware INVALID vs FAIL classification.

    Policy (per ARCHITECTURE_V4.md):
      - Any tripped client headroom gate, fs-separation failure, clock skew, or config/trace
        mismatch produces INVALID (never penalizes storage).
      - Storage-caused failures — including aeiou staging overflow / would-be drops when
        client headroom gates passed — produce FAIL (M3 write absorption), alongside M1, M2,
        M4, M5, and storage hard errors.
      - Preserves MLPerf-compatible headline metrics alongside the verdict.
    """
    import headroom as headroom_mod

    g = {**GATES, **(gates or {})}
    hr_data = headroom if headroom is not None else (telemetry.get("headroom") or {})
    hr_eval = headroom_mod.evaluate_headroom(hr_data, headroom_gates)

    fs_ok = telemetry.get("fs_separation_ok", True) if fs_separation_ok is None else bool(fs_separation_ok)

    invalid_reasons: list[str] = []
    if not hr_eval["passed"]:
        invalid_reasons.extend(hr_eval["tripped"])
    if not fs_ok:
        issues = telemetry.get("fs_separation_issues") or ["results directory shares filesystem with data"]
        invalid_reasons.extend(issues)
    if abs(float(clock_skew_ms)) > float(clock_skew_max_ms):
        invalid_reasons.append(
            f"clock skew {clock_skew_ms:.1f} ms > {clock_skew_max_ms:.1f} ms gate"
        )
    if not config_match:
        invalid_reasons.append("configuration or trace/plan hash mismatch")

    groups = telemetry.get("groups") or {}
    load_grp = groups.get("load") or {}
    store_grp = groups.get("store") or {}
    load_p95_ms = load_grp.get("p95_ms")
    store_p95_ms = store_grp.get("p95_ms")

    staging = telemetry.get("staging") or {}
    would_be_drops = int(staging.get("total_would_be_drops", 0) or 0)
    by_kind = telemetry.get("by_kind") or {}
    write_ops = int(by_kind.get("write", 0) or 0)
    drop_frac = would_be_drops / max(write_ops + would_be_drops, 1) if would_be_drops > 0 else 0.0

    fail_reasons: list[str] = []
    gate_results = {
        "M1_recompute_margin": {"passed": True, "value": m1_margin_p5, "gate": g["margin_k"]},
        "M2_read_keepup": {"passed": True, "value": read_keepup, "abandoned_reads": abandoned_reads, "gate": g["read_keepup_min"]},
        "M3_write_absorption": {
            "passed": True,
            "would_be_drops": would_be_drops,
            "drop_frac": round(drop_frac, 6),
            "put_lag_p99_s": put_lag_p99_s,
            "abandoned_writes": abandoned_writes,
        },
        "M4_read_after_write": {"passed": True, "raw_miss_frac": raw_miss_frac, "gate": g["raw_miss_max"]},
        "M5_resume_latency": {"passed": True, "load_p95_ms": load_p95_ms, "gate_ms": g["resume_budget_ms"]},
    }

    if m1_margin_p5 is not None and m1_margin_p5 < g["margin_k"]:
        gate_results["M1_recompute_margin"]["passed"] = False
        fail_reasons.append(f"M1 recompute margin p5 {m1_margin_p5:.2f}x < {g['margin_k']}x")

    if read_keepup < g["read_keepup_min"] or abandoned_reads > 0:
        gate_results["M2_read_keepup"]["passed"] = False
        fail_reasons.append(
            f"M2 read keep-up {read_keepup:.3f} (abandoned={abandoned_reads}) failed gate {g['read_keepup_min']}"
        )

    if would_be_drops > 0 or drop_frac > g["put_drop_max"] or put_lag_p99_s > g["put_lag_p99_max_s"] or abandoned_writes > 0:
        gate_results["M3_write_absorption"]["passed"] = False
        fail_reasons.append(
            f"M3 write absorption failed: staging_would_be_drops={would_be_drops}, "
            f"drop_frac={drop_frac:.4f}, put_lag_p99_s={put_lag_p99_s:.2f}, abandoned={abandoned_writes}"
        )

    if raw_miss_frac > g["raw_miss_max"]:
        gate_results["M4_read_after_write"]["passed"] = False
        fail_reasons.append(f"M4 read-after-write miss fraction {raw_miss_frac:.4f} > {g['raw_miss_max']}")

    if g["resume_budget_ms"] > 0 and load_p95_ms is not None and load_p95_ms > g["resume_budget_ms"]:
        gate_results["M5_resume_latency"]["passed"] = False
        fail_reasons.append(f"M5 resume latency p95 {load_p95_ms:.1f} ms > {g['resume_budget_ms']:.1f} ms")

    if storage_errors > 0:
        fail_reasons.append(f"storage hard errors: {storage_errors}")

    if invalid_reasons:
        verdict = "INVALID"
    elif fail_reasons:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    elapsed_s = max(float(telemetry.get("elapsed_s") or telemetry.get("wall_s") or 1e-9), 1e-9)
    bytes_read = int(telemetry.get("bytes_read") or 0)
    bytes_written = int(telemetry.get("bytes_written") or 0)
    read_bw_gbps = bytes_read / 1e9 / elapsed_s
    write_bw_gbps = bytes_written / 1e9 / elapsed_s

    kv_bytes_per_tok = None
    if schedule_summary:
        kv_bytes_per_tok = (
            schedule_summary.get("kv_bytes")
            or (schedule_summary.get("schedule") or {}).get("kv_bytes")
        )
    tok_per_s = (
        round((bytes_read + bytes_written) / float(kv_bytes_per_tok) / elapsed_s, 2)
        if kv_bytes_per_tok
        else None
    )

    return {
        "verdict": verdict,
        "invalid_reasons": invalid_reasons,
        "fail_reasons": fail_reasons,
        "executor": "aeiou",
        "headroom": hr_eval,
        "fs_separation_ok": fs_ok,
        "clock_skew_ms": clock_skew_ms,
        "config_match": config_match,
        "gates": gate_results,
        "object_direct_put": telemetry.get("object_direct_put"),
        "object_copy_objects": telemetry.get("object_copy_objects"),
        "object_retries": telemetry.get("object_retries", 0),
        "by_kind": by_kind,
        "storage_io_fingerprint": (schedule_summary or {}).get("storage_io_fingerprint"),
        "mlperf_metrics": {
            "aggregate_read_bw_gbps": round(read_bw_gbps, 4),
            "aggregate_write_bw_gbps": round(write_bw_gbps, 4),
            "read_p95_ms": load_p95_ms,
            "write_p95_ms": store_p95_ms,
            "storage_throughput_tokens_per_s": tok_per_s,
            "total_bytes_read": bytes_read,
            "total_bytes_written": bytes_written,
            "elapsed_s": round(elapsed_s, 4),
        },
    }
