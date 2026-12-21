#!/usr/bin/env python3
"""Score runs and write reports.

  analyze.py run     --logs runs/NAME [--sched sched/S] [--ceiling shared=runs/CEIL,local=40]
  analyze.py sweep   --runs runs/A runs/B ... --storage-nodes N [--name PREFIX]
  analyze.py compare --runs runs/local runs/both ...
  analyze.py curve   --logs curves/NAME [--gpu H100] [--sched sched/S] [--storage-cache-gib N]

Each run folder records the schedule it replayed (sched_dir); --sched overrides it. run writes
report.md and result.json into the run folder. sweep orders runs by load: by live sessions when the
runs come from different schedules (session mode), by trace speed when they share one. compare puts
runs side by side (e.g. local vs both = value of the shared tier). curve combines all hosts of a
curves.sh run into curve.md, curve.json and SVG charts.
"""
from __future__ import annotations

import argparse
import glob
import json
import os

import prefill
from charts import line_chart
from curve import hist_merge, hist_pct
from report import compare_report, curve_report, load_value, run_report, sweep_report
from score import GATES, load_schedule, score_run

DEFAULT_SLACK = {}


def read_ceiling(spec):
    """'shared=runs/CEIL,local=40' or a single folder/number (shared). Folder = sum of rank GB/s."""
    out = {}
    if not spec:
        return out
    for part in spec.split(","):
        tier, val = part.split("=", 1) if "=" in part else (None, part)
        try:
            gb = float(val)
        except ValueError:
            st = [json.load(open(f)) for f in glob.glob(os.path.join(val, "node*_r*_stats.json"))]
            st = [s for s in st if s.get("mode") == "ceiling"]
            gb = round(sum(s.get("GBps", 0) for s in st), 3) or None
            tier = tier or (st[0].get("tier") if st else "shared")
        if gb:
            out[tier or "shared"] = gb
    return out


def sched_of(logdir, override):
    if override:
        return override
    p = os.path.join(logdir, "sched_dir")
    if os.path.exists(p):
        return open(p).read().strip()
    raise SystemExit(f"{logdir}: no sched_dir file; pass --sched")


def get_curve(a, meta):
    try:
        return prefill.resolve(meta["model"], meta["gpu"], meta["tp"], a.prefill_dtype, a.prefill)
    except SystemExit as e:
        print(f"WARNING: {e} -> M1 unscored")
        return None


def gates_from(a):
    return {"margin_k": a.k, "margin_min_store_tokens": a.min_store_tokens, "margin_min_turns": a.min_turns,
            "put_lag_p99_max_s": a.put_lag_max, "resume_budget_ms": a.resume_budget_ms, "gpu_band": a.gpu_band}


def analyze_one(a, logdir):
    sd = sched_of(logdir, a.sched)
    meta, _, _ = load_schedule(sd)
    res = score_run(logdir, sd, get_curve(a, meta), read_ceiling(a.ceiling), a.storage_cache_gib, gates_from(a))
    json.dump(res, open(os.path.join(logdir, "result.json"), "w"), indent=2)
    open(os.path.join(logdir, "report.md"), "w").write(run_report(res, os.path.basename(os.path.normpath(logdir))))
    return res


def scale_ratio(results, storage_nodes, axis):
    unit = "live sessions" if axis == "sessions" else "x trace speed"

    def io_ok(r):
        return r["verdict"] != "INVALID" and all(p[m]["status"] in ("pass", "n/a") for p in r["tier"].values()
                                                 for m in ("M2", "M3", "M4")) and not r["validity"]["hard_errors"]
    top = max(load_value(r, axis) for r in results)

    def label(r, what):
        if r is None:
            return f"not at any tested load ({what})"
        lv = load_value(r, axis)
        ge = ">= " if lv == top else ""
        return (f"{ge}{lv:,.0f} {unit} = {ge}{r['load']['gpus']:,.0f} GPUs "
                f"({r['load']['hosts']:,.1f} {r['schedule']['tp']}-GPU servers) = "
                f"{ge}{r['load']['gpus'] / storage_nodes:,.1f} GPUs per storage node")
    best = lambda ok: max((r for r in results if ok(r)), key=lambda r: load_value(r, axis), default=None)
    io, full = best(io_ok), best(lambda r: r["verdict"] == "PASS")
    notes = []
    if any(r["verdict"] == "INVALID" for r in results):
        notes.append("Some runs were INVALID (client-bound); their loads are excluded.")
    if io and load_value(io, axis) == top:
        notes.append("'>=' means the heaviest load tested still passed: test a higher load to find the limit.")
    return {"io": io and load_value(io, axis), "full": full and load_value(full, axis),
            "io_label": label(io, "every tier's M2-M4"), "full_label": label(full, "all gates"),
            "note": " ".join(notes) or None}


def cmd_curve(a):
    runs = {json.load(open(f))["host"]: json.load(open(f)) for f in glob.glob(os.path.join(a.logs, "curve_h*_run.json"))}
    parts = [json.load(open(f)) for f in glob.glob(os.path.join(a.logs, "curve_h*_p*.json"))]
    if not runs or not parts:
        raise SystemExit(f"no curve results in {a.logs}")
    m = next(iter(runs.values()))
    hosts = len(runs)
    cv = None
    if a.gpu and m.get("model"):
        try:
            cv = prefill.resolve(m["model"], a.gpu, m["tp"], a.prefill_dtype, a.prefill)
        except SystemExit as e:
            print(f"WARNING: {e}")
    rec_s = cv.recompute_s(0, m["probe_tokens"]) if cv else None
    levels = []
    for lv in m["levels"]:
        rows = [x for p in parts for x in p["levels"] if x["inflight"] == lv]
        if not rows:
            continue
        secs = max(x["seconds"] for x in rows)
        gh, hh, ph = (hist_merge([x[k] for x in rows]) for k in ("get", "head", "probe"))
        p95 = hist_pct(ph, 95)
        levels.append({"inflight": lv, "GBps": sum(x["get_bytes"] for x in rows) / secs / 1e9,
                       "gets_per_s": sum(x["gets"] for x in rows) / secs,
                       "get_p50_ms": hist_pct(gh, 50), "get_p99_ms": hist_pct(gh, 99),
                       "head_p50_ms": hist_pct(hh, 50), "head_p99_ms": hist_pct(hh, 99),
                       "probe_p50_ms": hist_pct(ph, 50), "probe_p95_ms": p95,
                       "probe_margin": round(rec_s * 1000 / p95, 2) if rec_s and p95 else None,
                       "write_GBps": sum(x["put_bytes"] for x in rows) / secs / 1e9,
                       "write_skipped": sum(x["put_skipped"] for x in rows),
                       "errors": sum(x["get_err"] + x["put_err"] + x["probe_err"] + x["get_404"] for x in rows),
                       "cpu_frac": sum(x["cpu_s"] for x in rows) / (m["step_s"] * sum(r["cpus"] for r in runs.values()))})
    # knee: highest level whose throughput gain over the previous level beats its latency growth
    knee = levels[0] if levels else None
    for prev, cur in zip(levels, levels[1:]):
        if not (prev["get_p99_ms"] and cur["get_p99_ms"]):
            break
        if cur["GBps"] / max(prev["GBps"], 1e-9) >= 1.1 and cur["get_p99_ms"] <= 3 * levels[0]["get_p99_ms"]:
            knee = cur
    set_total = sum(r["set_gib_per_host"] for r in runs.values())
    capacity = "unknown cache size"
    if a.storage_cache_gib:
        capacity = "flash-bound" if set_total > 2 * a.storage_cache_gib else (
            "cache-resident" if set_total <= a.storage_cache_gib else "partly cached")
    out = {"target": m["target"].get("TARGET"), "meta": m, "hosts": hosts, "set_gib_total": set_total,
           "capacity": capacity, "levels": levels, "knee": knee,
           "peak_GBps": max((x["GBps"] for x in levels), default=None),
           "prefill": cv.info()["path"] if cv else None}
    if a.sched and knee:
        s = json.load(open(os.path.join(a.sched, "summary.json")))
        tier = "shared" if "shared" in s["tiers"] else "local"
        t = s["tiers"][tier]
        live = s["concurrency"]["mean_live_sessions"] or 1
        rd = t.get("read_GBps", t.get("read_GBps_per_host", 0) * s["meta"]["hosts"]) / live
        wr = t.get("write_GBps", t.get("write_GBps_per_host", 0) * s["meta"]["hosts"]) / live
        if rd > 0:
            sessions = knee["GBps"] / rd
            why = (f"knee {knee['GBps']:.1f} GB/s / {rd * 1000:.1f} MB/s read per live session"
                   + (f"; writes need {wr * sessions:.1f} GB/s at that load, check the background-write curve"
                      if wr else ""))
            out["prediction"] = {"schedule": os.path.basename(os.path.normpath(a.sched)), "sessions": sessions,
                                 "why": why, "read_MBps_per_session": rd * 1000, "write_MBps_per_session": wr * 1000}
    charts = []
    pts = [(x["inflight"], x["GBps"]) for x in levels]
    for fn, svg in (("curve_throughput.svg", line_chart([("read GB/s", pts)], f"{out['target']}: read throughput",
                                                         "GETs in flight per host", "GB/s", logx=True)),
                    ("curve_latency.svg", line_chart(
                        [("GET p99", [(x["GBps"], x["get_p99_ms"]) for x in levels]),
                         ("resume p95", [(x["GBps"], x["probe_p95_ms"]) for x in levels]),
                         ("lookup p99", [(x["GBps"], x["head_p99_ms"]) for x in levels])],
                        f"{out['target']}: latency vs throughput", "read GB/s (all hosts)", "ms"))):
        if svg:
            open(os.path.join(a.logs, fn), "w").write(svg)
            charts.append(fn)
    json.dump(out, open(os.path.join(a.logs, "curve.json"), "w"), indent=2)
    md = curve_report(out, charts)
    open(os.path.join(a.logs, "curve.md"), "w").write(md)
    print(md)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "sweep", "compare", "curve"):
        p = sub.add_parser(name)
        p.add_argument("--sched", default=None, help="schedule folder (default: recorded in the run folder)")
        p.add_argument("--prefill", default=None, help="explicit prefill profile JSON")
        p.add_argument("--prefill-dtype", default=None)
        p.add_argument("--storage-cache-gib", type=float, default=None,
                       help="storage-side cache size, to label cache-resident vs flash-bound")
        if name == "curve":
            p.add_argument("--logs", required=True)
            p.add_argument("--gpu", default=None, help="GPU for the resume margin (prefill curve)")
            continue
        p.add_argument("--ceiling", default=None, help="tier=folder-or-GB/s[,tier=...]; bare value = shared")
        p.add_argument("--k", type=float, default=GATES["margin_k"], help="M1 required margin")
        p.add_argument("--min-store-tokens", type=int, default=GATES["margin_min_store_tokens"])
        p.add_argument("--min-turns", type=int, default=GATES["margin_min_turns"], help="M1 minimum sample")
        p.add_argument("--gpu-band", type=float, default=GATES["gpu_band"], help="M1 sensitivity band")
        p.add_argument("--resume-budget-ms", type=float, default=GATES["resume_budget_ms"], help="M5; 0 = off")
        p.add_argument("--put-lag-max", type=float, default=GATES["put_lag_p99_max_s"])
        if name == "run":
            p.add_argument("--logs", required=True)
        else:
            p.add_argument("--runs", nargs="+", required=True)
            p.add_argument("--name", default=name)
            p.add_argument("--out", default=None, help="report path (default next to the first run)")
            if name == "sweep":
                p.add_argument("--storage-nodes", type=int, required=True)
    a = ap.parse_args()
    if a.cmd == "curve":
        return cmd_curve(a)
    if a.cmd == "run":
        res = analyze_one(a, a.logs)
        print(open(os.path.join(a.logs, "report.md")).read())
        print(f"VERDICT {res['verdict']}")
        return
    results = [analyze_one(a, d) for d in a.runs]
    out = a.out or os.path.join(os.path.dirname(os.path.normpath(a.runs[0])), f"{a.name}-{a.cmd}.md")
    if a.cmd == "compare":
        md = compare_report(results, [os.path.basename(os.path.normpath(d)) for d in a.runs])
    else:
        axis = "sessions" if len({r["sched_dir"] for r in results}) > 1 else "speed"
        results.sort(key=lambda r: load_value(r, axis))
        scale = scale_ratio(results, a.storage_nodes, axis)
        def p95(r):
            return r["turn"]["M5"].get("hyd_p95_ms") or (r["turn"].get("all_resumes") or {}).get("hyd_p95_ms")
        chart = line_chart([("resume p95 ms", [(load_value(r, axis), p95(r)) for r in results])],
                           "Resume latency vs load", "live sessions" if axis == "sessions" else "x trace speed",
                           "ms", hline=(a.resume_budget_ms, "budget") if a.resume_budget_ms else None)
        cf = None
        if chart:
            cf = os.path.basename(out).replace(".md", ".svg")
            open(out.replace(".md", ".svg"), "w").write(chart)
        md = sweep_report(results, scale, a.name, axis, cf)
        json.dump({"axis": axis, "scale": scale, "runs": [r["logdir"] for r in results]},
                  open(out.replace(".md", ".json"), "w"), indent=2)
    open(out, "w").write(md)
    print(md)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
