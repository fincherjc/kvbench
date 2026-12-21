#!/usr/bin/env python3
"""Score aeiou-executed kvbench runs and write reports.

  analyze.py run     --logs runs/NAME [--sched sched/S]
  analyze.py sweep   --runs runs/A runs/B ... --storage-nodes N [--name PREFIX]
  analyze.py compare --runs runs/local runs/both ...
  analyze.py curve   --logs curves/NAME

Each run folder holds node*/telemetry.json written by runner.py and sched_dir. run writes
result.json and report.md into the run folder.
"""
from __future__ import annotations

import argparse
import glob
import json
import os

from report import compare_report, curve_report, load_value, run_report, sweep_report
from score import GATES, load_telemetry, score_telemetry


def sched_of(logdir, override):
    if override:
        return override
    p = os.path.join(logdir, "sched_dir")
    if os.path.exists(p):
        return open(p).read().strip()
    return None


def analyze_one(a, logdir):
    sd = sched_of(logdir, a.sched)
    summary = {}
    if sd and os.path.exists(os.path.join(sd, "summary.json")):
        summary = json.load(open(os.path.join(sd, "summary.json")))
    elif os.path.exists(os.path.join(logdir, "schedule_summary.json")):
        summary = json.load(open(os.path.join(logdir, "schedule_summary.json")))
    gates = {"margin_k": a.k, "margin_min_turns": a.min_turns, "resume_budget_ms": a.resume_budget_ms}
    res = score_telemetry(load_telemetry(logdir), summary, gates)
    res["logdir"] = logdir
    res["sched_dir"] = sd
    json.dump(res, open(os.path.join(logdir, "result.json"), "w"), indent=2)
    open(os.path.join(logdir, "report.md"), "w").write(run_report(res, os.path.basename(os.path.normpath(logdir))))
    return res


def scale_ratio(results, storage_nodes, axis):
    unit = "live sessions" if axis == "sessions" else "x trace speed"
    top = max(load_value(r, axis) for r in results)
    best = max((r for r in results if r["verdict"] == "PASS"), key=lambda r: load_value(r, axis), default=None)
    if best is None:
        label = "not at any tested load"
    else:
        lv = load_value(best, axis)
        ge = ">= " if lv == top else ""
        label = f"{ge}{lv:,.2f} {unit} = {ge}{best['load']['gpus']:,.1f} GPUs ({ge}{best['load']['gpus'] / storage_nodes:,.1f} per storage node)"
    note = "Some runs were INVALID (client-bound); fix the clients and rerun." if any(r["verdict"] == "INVALID" for r in results) else None
    return {"full": best and load_value(best, axis), "full_label": label, "io_label": label, "note": note}


def cmd_curve(a):
    levels = []
    for d in sorted(glob.glob(os.path.join(a.logs, "w*")), key=lambda p: int(os.path.basename(p)[1:])):
        rows = [json.load(open(f)) for f in glob.glob(os.path.join(d, "node*", "ceiling.json"))]
        if not rows:
            continue
        levels.append({"width": int(os.path.basename(d)[1:]), "hosts": len(rows),
                       "read_gbps": round(sum(r["read_gbps"] for r in rows), 4),
                       "write_gbps": round(sum(r["write_gbps"] for r in rows), 4),
                       "headroom_passed": all(r["headroom_passed"] for r in rows)})
    knee = max(levels, key=lambda x: x["read_gbps"]) if levels else None
    out = {"levels": levels, "knee": knee, "peak_GBps": knee["read_gbps"] if knee else None}
    json.dump(out, open(os.path.join(a.logs, "curve.json"), "w"), indent=2)
    md = curve_report(out)
    open(os.path.join(a.logs, "curve.md"), "w").write(md)
    print(md)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "sweep", "compare", "curve"):
        p = sub.add_parser(name)
        p.add_argument("--sched", default=None)
        p.add_argument("--logs")
        p.add_argument("--runs", nargs="+")
        p.add_argument("--name", default=name)
        p.add_argument("--out", default=None)
        p.add_argument("--storage-nodes", type=int, default=1)
        p.add_argument("--storage-cache-gib", type=float, default=None)
        p.add_argument("--ceiling", default=None)
        p.add_argument("--prefill", default=None)
        p.add_argument("--prefill-dtype", default=None)
        p.add_argument("--gpu", default=None)
        p.add_argument("--k", type=float, default=GATES["margin_k"])
        p.add_argument("--min-turns", type=int, default=GATES["margin_min_turns"])
        p.add_argument("--min-store-tokens", type=int, default=GATES["margin_min_store_tokens"])
        p.add_argument("--gpu-band", type=float, default=0.3)
        p.add_argument("--resume-budget-ms", type=float, default=GATES["resume_budget_ms"])
        p.add_argument("--put-lag-max", type=float, default=10.0)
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
        md = sweep_report(results, scale_ratio(results, a.storage_nodes, axis), a.name, axis)
    open(out, "w").write(md)
    print(md)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
