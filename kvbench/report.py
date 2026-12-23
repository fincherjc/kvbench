#!/usr/bin/env python3
"""Markdown reports for scored aeiou runs."""
from __future__ import annotations


def _f(x, suffix="", nd=3):
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:.{nd}f}{suffix}"
    return f"{x}{suffix}"


def _table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def topology(res):
    s = res.get("schedule") or {}
    return f"{s.get('model')} / {s.get('gpu')} / TP{s.get('tp')}"


def load_value(r, axis):
    return (r["load"].get("mean_live_sessions") or 0) if axis == "sessions" else r.get("speedup", 1)


def run_report(res, name=None):
    g = res["gates_detail"]
    L = [f"# kvbench run: {name or res.get('logdir')}", "", f"**Verdict: {res['verdict']}**. {res['why']}.", "",
         f"Executor: aeiou. Turns measured: {res['turns_measured']} of {res['turns_planned']}.", ""]
    L += ["Gates are listed compute-independent first: M5 and M2-M4 use only storage measurements. "
          "M1 divides GPU recompute time (from the prefill curve) by hydration time, so it depends on that curve.", ""]
    rows = []
    for k, label in (("M5", "resume hydration p95 ms (compute-independent)"), ("M2", "read keep-up"),
                     ("M3", "write drops"), ("M4", "read-after-write miss fraction"),
                     ("M1", "recompute / hydration margin p5 (curve-dependent)")):
        v = g[k]
        val = v.get("margin_p5", v.get("keepup", v.get("drop_frac", v.get("raw_miss_frac", v.get("hyd_p95_ms")))))
        if k == "M3":
            val = v["drop_frac"]
        if k == "M4":
            val = v["raw_miss_frac"]
        if k == "M5":
            val = v["hyd_p95_ms"]
        rows.append([k, label, _f(val), v["status"]])
    L += [_table(["Gate", "Meaning", "Value", "Status"], rows), ""]
    m = res["mlperf_metrics"]
    L += ["## MLPerf-compatible headline metrics", "", _table(["Metric", "Value"], [[k, _f(v)] for k, v in m.items()]), ""]
    au = res.get("audit")
    if au:
        L += ["## Audit", "", f"Audit hashes: **{au['status']}** across {au['clients']} client(s).", ""]
        h = au["hashes"]
        arows = []
        for key in ("storage_io_fingerprint", "trace_sha256", "schedule_sha256", "summary_sha256"):
            v = h.get(key) or {}
            vals = sorted({x for x in v.get("values") or [] if x})
            arows.append([key, ", ".join(vals) if vals else "-", "yes" if v.get("agree", True) else "NO"])
        for tier, v in (h.get("targets") or {}).items():
            vals = sorted({x for x in v.get("sha256") or [] if x})
            names = sorted({x for x in v.get("targets") or [] if x})
            arows.append([f"{tier} target ({', '.join(names) or '-'})", ", ".join(vals) if vals else "-",
                          "yes" if v.get("agree", True) else "NO"])
        L += [_table(["Hash", "SHA-256", "Agree"], arows), ""]
        L += [f"- {m}" for m in au.get("mismatches") or []] + ([""] if au.get("mismatches") else [])
    ck = res.get("clock_skew")
    if ck:
        offs = ", ".join("-" if o is None else f"{o:.3f}" for o in ck.get("offsets_ms") or [])
        L += [f"Clock offset vs NTP per client (ms): {offs or '-'}; status {ck['status']} "
              f"(limit {ck['max_skew_ms']:g} ms).", ""]
    ws = res.get("working_set")
    if ws:
        L += ["## Working set", "",
              f"Sessions: {ws.get('sessions')} ({ws.get('unique_sessions')} unique, {ws.get('cloned_sessions')} cloned "
              f"from {ws.get('trace_sessions')} trace sessions). Unique KV blocks: {ws.get('unique_blocks')}.", ""]
    if res["invalid_reasons"]:
        L += ["INVALID reasons:"] + [f"- {x}" for x in res["invalid_reasons"]] + [""]
    return "\n".join(L)


def sweep_report(results, scale, name, axis, chart_file=None):
    unit = "live sessions" if axis == "sessions" else "x trace speed"
    L = [f"# kvbench sweep: {name}", "", f"**Highest passing load:** {scale['full_label']}", ""]
    if scale.get("note"):
        L += [scale["note"], ""]
    rows = [[_f(load_value(r, axis)), _f(r["load"].get("gpus")), r["verdict"], ", ".join(r["binding"]) or "-",
             _f(r["turn"]["M1"].get("margin_p5")), _f(r["turn"]["M5"].get("hyd_p95_ms"))] for r in results]
    L += [_table([f"Load ({unit})", "GPUs", "Verdict", "Failing gates", "M1 margin p5", "M5 p95 ms"], rows), ""]
    return "\n".join(L)


def compare_report(results, names):
    L = ["# kvbench comparison", "", _table(["Run", "Verdict", "M1 p5", "M5 p95 ms", "Read GB/s"],
         [[n, r["verdict"], _f(r["turn"]["M1"].get("margin_p5")), _f(r["turn"]["M5"].get("hyd_p95_ms")),
           _f(r["mlperf_metrics"]["aggregate_read_bw_gbps"])] for n, r in zip(names, results)]), ""]
    return "\n".join(L)


def curve_report(c, chart_files=None):
    L = ["# kvbench storage curve (aeiou ceiling probes)", ""]
    rows = [[x["width"], x["hosts"], _f(x["read_gbps"]), _f(x["write_gbps"]), "yes" if x["headroom_passed"] else "NO"]
            for x in c["levels"]]
    L += [_table(["Width", "Hosts", "Read GB/s", "Write GB/s", "Headroom ok"], rows), ""]
    if c.get("knee"):
        L += [f"Peak read bandwidth {c['knee']['read_gbps']} GB/s at width {c['knee']['width']}.", ""]
    return "\n".join(L)
