#!/usr/bin/env python3
"""Score a kvbench run executed by aeiou (runner.py telemetry.json).

Every gate is computed from aeiou's own results recorded in telemetry.json:
  M1  p5 of recompute_ms / hydration_ms over warm resume turns fetching >= 8192 tokens from storage
      (hydration = aeiou measured group h<rid>; recompute = prefill curve embedded in the plan).
      Fewer than 100 qualifying turns -> UNSCORED (does not fail the run).
  M2  read keep-up: 1 - (aeiou timeline lag p99 / elapsed), >= 0.95. aeiou reports a lane's lag
      (how far its issued ops trail their planned times) as p50, p99 and max; a missing lag is
      never read as zero: the run is INVALID.
  M3  write absorption: aeiou staging would-be drops / writes <= 1%
  M4  read-after-write: planned GET/lookup objects answered ENOENT/404 / planned objects <= 1%
  M5  p95 hydration of warm resume turns fetching 8k-64k tokens <= 1000 ms

Verdict: INVALID when the client side is not trustworthy (headroom gate tripped, fs_separation
failed, clock skew, plan mismatch) - storage is never penalised for that. FAIL when storage misses
a gate (including staging drops while the client was healthy). Otherwise PASS.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import headroom as headroom_mod

GATES = {
    "margin_k": 2.0,
    "margin_min_store_tokens": 8192,
    "margin_min_turns": 100,
    "resume_budget_ms": 1000.0,
    "resume_max_tokens": 65536,
    "read_keepup_min": 0.95,
    "put_drop_max": 0.01,
    "raw_miss_max": 0.01,
}


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def load_telemetry(logdir) -> list[dict]:
    files = sorted(Path(logdir).glob("**/telemetry.json"))
    if not files:
        raise SystemExit(f"{logdir}: no telemetry.json (run runner.py first)")
    return [json.loads(f.read_text()) for f in files]


def score_telemetry(tels: list[dict], summary: dict | None = None, gates: dict | None = None,
                    fs_separation_ok: bool | None = None, headroom_override: dict | None = None,
                    staging_drops_override: int | None = None) -> dict:
    g = {**GATES, **(gates or {})}
    summary = summary or {}
    turns = [t for tel in tels for t in tel.get("turns") or []]

    # ---- validity (client side)
    invalid = []
    hr_evals = []
    for tel in tels:
        hr = headroom_override if headroom_override is not None else (tel.get("headroom") or {})
        ev = headroom_mod.evaluate_headroom(hr)
        hr_evals.append(ev)
        if not ev["passed"]:
            invalid += ev["tripped"]
        if tel.get("host_lateness_invalid"):
            invalid.append("host dispatch lateness p99 exceeded aeiou's 10 ms limit")
        fs_ok = tel.get("fs_separation_ok", True) if fs_separation_ok is None else fs_separation_ok
        if not fs_ok:
            invalid += tel.get("fs_separation_issues") or ["fs_separation: results share a filesystem with the data"]
    audit = audit_ranks(tels, summary)
    invalid += audit["mismatches"]
    clock = check_clock_skew(tels)
    invalid += clock["issues"]
    invalid = list(dict.fromkeys(invalid))

    # ---- M1 / M5 from per-turn hydration measured by aeiou
    measured = [t for t in turns if t.get("hydration_ms") is not None]
    m1_turns = [t for t in measured if t.get("warm") and t["deep_tokens"] >= g["margin_min_store_tokens"]
                and t.get("margin") is not None]
    margins = [t["margin"] for t in m1_turns]
    m1_p5 = pct(margins, 5)
    if len(margins) < g["margin_min_turns"]:
        m1_status = "unscored"
    else:
        m1_status = "pass" if m1_p5 >= g["margin_k"] else "fail"
    m5_turns = [t for t in measured if t.get("warm") and g["margin_min_store_tokens"] <= t["deep_tokens"] <= g["resume_max_tokens"]]
    m5_p95 = pct([t["hydration_ms"] for t in m5_turns], 95)
    if g["resume_budget_ms"] <= 0 or not m5_turns:
        m5_status = "n/a"
    else:
        m5_status = "pass" if m5_p95 <= g["resume_budget_ms"] else "fail"

    # ---- M2 keep-up from aeiou timeline lag p99 (how far the lanes trail their planned times)
    lag_p99 = [(tel.get("timeline_lag") or {}).get("p99_ms") for tel in tels]
    for i, (tel, l) in enumerate(zip(tels, lag_p99)):
        if l is None and tel.get("mode", "replay") == "replay":
            invalid.append(f"client {i}: aeiou timeline lag p99 missing from telemetry (M2 cannot be scored)")
    lags = [float(l) for l in lag_p99 if l is not None]
    elapsed = [max(float(tel.get("elapsed_s") or 0), 1e-9) for tel in tels]
    keepup = min(1.0, min((1.0 - (l / 1000.0) / e for l, e in zip(lags, [e for e, l in zip(elapsed, lag_p99) if l is not None])),
                         default=1.0))
    keepup = max(keepup, 0.0)
    m2_status = "pass" if keepup >= g["read_keepup_min"] else "fail"

    # ---- M3 staging drops
    drops = staging_drops_override if staging_drops_override is not None else sum(int(t.get("staging_would_be_drops") or 0) for t in tels)
    for i, t in enumerate(tels):
        if (t.get("plan_ops") or {}).get("put") and not t.get("staging") and staging_drops_override is None \
                and t.get("mode", "replay") == "replay":
            invalid.append(f"client {i}: plan has writes but aeiou reported no staging telemetry (M3 cannot be scored)")
    writes = sum(int((t.get("by_kind") or {}).get("write") or 0) for t in tels)
    drop_frac = drops / max(writes + drops, 1)
    m3_status = "pass" if drop_frac <= g["put_drop_max"] else "fail"

    # ---- M4 missing planned objects
    # a planned GET whose open finds no object is never read, so planned GETs - executed reads = misses
    planned = sum(int((t.get("plan_ops") or {}).get("get") or 0) for t in tels)
    executed = sum(int((t.get("by_kind") or {}).get("read") or 0) for t in tels)
    misses = max(planned - executed, 0) if planned else 0
    raw = misses / planned if planned else 0.0
    m4_status = "pass" if raw <= g["raw_miss_max"] else "fail"
    # per-turn M4: planned GET opens vs GET opens aeiou answered "present" (answers file), per turn
    pt = [t for t in turns if t.get("planned_gets") and t.get("get_misses") is not None]
    turn_fracs = [t["get_misses"] / t["planned_gets"] for t in pt]
    turns_with_misses = sum(1 for t in pt if t["get_misses"] > 0)
    worst = max(pt, key=lambda t: t["get_misses"] / t["planned_gets"], default=None)
    other_errors = 0   # aeiou fails the run on any error an op does not expect

    gates_out = {
        "M1": {"status": m1_status, "margin_p5": None if m1_p5 is None else round(m1_p5, 3), "n": len(margins),
               "margin_p50": None if not margins else round(pct(margins, 50), 3), "gate": g["margin_k"],
               "min_turns": g["margin_min_turns"]},
        "M2": {"status": m2_status if all(l is not None for l in lag_p99) else "unscored",
               "keepup": round(keepup, 4), "lag_p99_ms": max(lags) if lags else None,
               "lag_metric": "aeiou timeline lag p99", "gate": g["read_keepup_min"]},
        "M3": {"status": m3_status, "would_be_drops": drops, "drop_frac": round(drop_frac, 6), "gate": g["put_drop_max"]},
        "M4": {"status": m4_status, "raw_miss_frac": round(raw, 6), "planned_gets": planned, "get_misses": misses,
               "gate": g["raw_miss_max"],
               "per_turn": {"turns": len(pt), "turns_with_misses": turns_with_misses,
                            "frac_turns_with_misses": round(turns_with_misses / len(pt), 6) if pt else None,
                            "worst_turn_miss_frac": round(max(turn_fracs), 6) if turn_fracs else None,
                            "worst_turn_rid": worst["rid"] if worst else None,
                            "mean_turn_miss_frac": round(sum(turn_fracs) / len(turn_fracs), 6) if turn_fracs else None}},
        "M5": {"status": m5_status, "hyd_p95_ms": None if m5_p95 is None else round(m5_p95, 3),
               "hyd_p50_ms": pct([t["hydration_ms"] for t in m5_turns], 50), "n": len(m5_turns),
               "gate_ms": g["resume_budget_ms"]},
    }
    failing = [k for k, v in gates_out.items() if v["status"] == "fail"]
    if other_errors:
        failing.append("storage errors")
    verdict = "INVALID" if invalid else ("FAIL" if failing else "PASS")

    meta = summary.get("meta") or {}
    speed = float(summary.get("speedup") or (tels[0].get("speedup") if tels else 1) or 1)
    conc = summary.get("concurrency") or {}
    hosts = float(meta.get("hosts") or meta.get("nodes") or 0)
    tp = meta.get("tp") or 1
    el = max(sum(elapsed), 1e-9)
    br = sum(int(t.get("bytes_read") or 0) for t in tels)
    bw = sum(int(t.get("bytes_written") or 0) for t in tels)
    kvb = meta.get("kv_bytes") or summary.get("kv_bytes")
    hyd = [t["hydration_ms"] for t in measured]
    return {
        "verdict": verdict,
        "binding": failing if verdict == "FAIL" else (["client"] if verdict == "INVALID" else []),
        "why": "; ".join(invalid) if invalid else ("; ".join(f"{k} failed" for k in failing) if failing else "all gates passed"),
        "invalid_reasons": invalid,
        "fail_reasons": failing,
        "warnings": [],
        "executor": "aeiou",
        "gates_detail": gates_out,
        "turn": {"M1": gates_out["M1"], "M5": gates_out["M5"], "all_resumes": {"hyd_p95_ms": pct(hyd, 95)}},
        "tier": {t: {"M2": gates_out["M2"], "M3": gates_out["M3"], "M4": gates_out["M4"]}
                 for t in (summary.get("tiers") if isinstance(summary.get("tiers"), dict) else {"storage": {}})},
        "tiers": list(summary["tiers"]) if isinstance(summary.get("tiers"), dict) else ["storage"],
        "validity": {"client_bound": bool(invalid), "late_frac": 0.0 if not lags else None,
                     "client_cpu_frac": ((tels[0].get("headroom") or {}).get("cpu_p95_frac") if tels else None),
                     "hard_errors": other_errors, "headroom": hr_evals},
        "load": {"mean_live_sessions": conc.get("mean_live_sessions") or 0,
                 "peak_live_sessions": conc.get("peak_live_sessions"),
                 "resumes_per_s": (conc.get("resumes_per_s") or 0) * speed,
                 "hosts": hosts * speed, "gpus": hosts * tp * speed},
        "speedup": speed,
        "nodes": meta.get("nodes"),
        "schedule": {k: meta.get(k) for k in ("model", "gpu", "tp", "kv_bytes", "chunk_tokens", "layer_groups",
                                              "object_bytes", "nodes", "hosts", "tiers", "preset", "routing", "mode",
                                              "arrival_rate", "trace")},
        "turns_measured": len(measured),
        "turns_planned": len(turns),
        "object_direct_put": tels[0].get("object_direct_put") if tels else None,
        "object_copy_objects": tels[0].get("object_copy_objects") if tels else None,
        "storage_io_fingerprint": summary.get("storage_io_fingerprint"),
        "audit": audit,
        "clock_skew": clock,
        "working_set": summary.get("working_set"),
        "mlperf_metrics": {
            "aggregate_read_bw_gbps": round(br / 1e9 / el, 4),
            "aggregate_write_bw_gbps": round(bw / 1e9 / el, 4),
            "hydration_p95_ms": pct(hyd, 95),
            "storage_throughput_tokens_per_s": round((br + bw) / kvb / el, 2) if kvb else None,
            "total_bytes_read": br, "total_bytes_written": bw,
        },
        "gates": g,
    }


AUDIT_KEYS = ("storage_io_fingerprint", "trace_sha256", "schedule_sha256", "summary_sha256")


def _rank_audit_value(tel: dict, key: str):
    a = tel.get("audit") or {}
    if key == "storage_io_fingerprint":
        return tel.get("storage_io_fingerprint") or a.get("storage_io_fingerprint")
    return a.get(key)


def audit_ranks(tels: list[dict], summary: dict | None = None) -> dict:
    """Cross-check audit hashes across the clients' telemetry.

    A hash is compared only where it is present; legacy telemetry without hashes is never flagged.
    Also compares each client's storage_io_fingerprint with the schedule summary's when both exist,
    and target env hashes per tier across clients.
    """
    summary = summary or {}
    values, mismatches = {}, []
    for key in AUDIT_KEYS:
        vals = [_rank_audit_value(t, key) for t in tels]
        present = [v for v in vals if v]
        distinct = sorted(set(present))
        values[key] = {"values": vals, "present": len(present), "agree": len(distinct) <= 1}
        if len(distinct) > 1:
            mismatches.append(f"audit: {key} differs across clients ({', '.join(d[:12] for d in distinct)})")
    fp_sched = (summary.get("storage_io_fingerprint") or {}).get("sha256")
    if fp_sched:
        for i, t in enumerate(tels):
            v = _rank_audit_value(t, "storage_io_fingerprint")
            if v and v != fp_sched:
                mismatches.append(f"audit: client {i} storage_io_fingerprint {v[:12]} != schedule {fp_sched[:12]}")
    targets = {}
    for tier in ("shared", "local"):
        vals = [((t.get("audit") or {}).get("targets") or {}).get(tier, {}).get("sha256") for t in tels]
        names = [((t.get("audit") or {}).get("targets") or {}).get(tier, {}).get("target") for t in tels]
        distinct = sorted({v for v in vals if v})
        targets[tier] = {"targets": names, "sha256": vals, "agree": len(distinct) <= 1}
        if len(distinct) > 1:
            mismatches.append(f"audit: {tier} target env file differs across clients")
    values["targets"] = targets
    checked = any(values[k]["present"] for k in AUDIT_KEYS) or any(v for t in targets.values() for v in t["sha256"])
    return {"status": "mismatch" if mismatches else ("ok" if checked else "not recorded"),
            "clients": len(tels), "hashes": values, "mismatches": list(dict.fromkeys(mismatches))}


def check_clock_skew(tels: list[dict], max_skew_ms: float | None = None) -> dict:
    """Cross-host clock-skew check from each client's clock_skew sample (headroom.sample_clock_offset).

    Flags a client whose |offset| exceeds the limit, and clients whose offsets differ by more than
    the limit. Samples that are missing or "unavailable" are never flagged.
    """
    samples = [t.get("clock_skew") for t in tels]
    limit = max_skew_ms
    if limit is None:
        lims = [s.get("max_skew_ms") for s in samples if isinstance(s, dict) and s.get("max_skew_ms") is not None]
        limit = float(lims[0]) if lims else headroom_mod.max_clock_skew_ms()
    offs = [(i, float(s["offset_ms"])) for i, s in enumerate(samples)
            if isinstance(s, dict) and s.get("status") == "ok" and s.get("offset_ms") is not None]
    issues = [f"clock skew: client {i} offset {o:.3f} ms exceeds {limit:g} ms" for i, o in offs if abs(o) > limit]
    spread = (max(o for _, o in offs) - min(o for _, o in offs)) if len(offs) >= 2 else None
    if spread is not None and spread > limit:
        issues.append(f"clock skew: offsets differ by {spread:.3f} ms across clients (> {limit:g} ms)")
    return {"status": "exceeded" if issues else ("ok" if offs else "unavailable"), "max_skew_ms": limit,
            "offsets_ms": [s.get("offset_ms") if isinstance(s, dict) else None for s in samples],
            "spread_ms": None if spread is None else round(spread, 4), "issues": issues}


def score_aeiou_run(telemetry, **kw):
    """Back-compat entry: score one telemetry dict."""
    kw.pop("schedule_summary", None) if "schedule_summary" in kw and not isinstance(kw["schedule_summary"], dict) else None
    summary = kw.pop("schedule_summary", None)
    telemetry = dict(telemetry)
    if "staging_would_be_drops" not in telemetry and isinstance(telemetry.get("staging"), dict):
        st = telemetry["staging"]
        telemetry["staging_would_be_drops"] = st.get("total_would_be_drops", sum(
            int(v.get("drops", 0) or 0) for v in st.values() if isinstance(v, dict)))
    allowed = {k: kw[k] for k in ("gates", "fs_separation_ok") if k in kw}
    if kw.get("headroom") is not None:
        allowed["headroom_override"] = kw["headroom"]
    return score_telemetry([telemetry], summary, **allowed)
