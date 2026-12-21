"""Markdown reports: one run, a load sweep, a side-by-side comparison, and storage curves."""
from __future__ import annotations

ICON = {"pass": "PASS", "fail": "FAIL", "unscored": "n/a", "n/a": "n/a"}


def _f(x, suffix="", nd=None):
    if x is None:
        return "–"
    if isinstance(x, float):
        if nd is None:
            nd = 0 if abs(x) >= 100 else 1 if abs(x) >= 10 else 2
        return f"{x:,.{nd}f}{suffix}"
    return f"{x}{suffix}"


def _int(x):
    return "–" if x is None else f"{x:,.0f}"


def _pct(x, nd=1):
    return "–" if x is None else f"{100 * x:.{nd}f}%"


def _table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def _target(t):
    if not t:
        return "–"
    where = t.get("S3_RDMA_ENDPOINT") or t.get("S3_ENDPOINT") or t.get("FS_ROOT")
    return f"{t.get('TARGET')} ({t.get('BACKEND')}" + (f", {where}" if where else "") + ")"


def topology(res):
    s = res["schedule"]
    if s["tiers"] == "local":
        return f"local only ({_f(s['local_cap_gib_per_host'])} GiB per server)"
    if s["tiers"] == "shared":
        return "shared only"
    return (f"local ({_f(s['local_cap_gib_per_host'])} GiB/server) + shared, shared writes "
            f"{'with local' if s['shared_policy'] == 'through' else 'on local eviction'}"
            f"{', shared hits promoted' if s['promote'] else ''}")


def m1_text(m1):
    if m1.get("margin_p5") is None:
        return m1.get("why", "–")
    return (f"{m1['margin_p5']}x at p5 (median {m1['margin_p50']}x; {m1['margin_p5_gpu_faster']}x to "
            f"{m1['margin_p5_gpu_slower']}x with the GPU ±{m1['gpu_band']:.0%}); {m1['n']} turns")


def run_report(res, name=None):
    t, v, s, g, load = res["turn"], res["validity"], res["schedule"], res["gates"], res["load"]
    m1, m5 = t["M1"], t["M5"]
    obj_mib = (s.get("object_bytes") or 0) / 2 ** 20
    L = [f"# kvbench run: {name or res['logdir']}", "",
         f"**Verdict: {res['verdict']}**. {res['why']}.", ""]
    if res["warnings"]:
        L += ["Warnings:"] + [f"- {w}" for w in res["warnings"]] + [""]
    L += [_table(["Setting", "Value"], [
        ["Topology", topology(res)],
        ["Targets", "; ".join(f"{n}: {_target(p['target'])}" for n, p in res["tier"].items())],
        ["Model / GPU / TP", f"{s['model']} / {s['gpu']} / TP{s['tp']} (KV {s['kv_bytes']} B, {s['chunk_tokens']}-token "
                             f"chunks{', ' + str(s['layer_groups']) + ' layer groups' if (s.get('layer_groups') or 1) > 1 else ''}, "
                             f"{obj_mib:.2f} MiB objects)"],
        ["Load", f"{_f(load['mean_live_sessions'])} live sessions on average (peak {_int(load['peak_live_sessions'])}), "
                 f"{_f(load['resumes_per_s'])} resumes/s, {_f(load['hosts'])} GPU servers = {_f(load['gpus'])} GPUs"
                 + (f" at {res['speedup']}x trace speed" if res["speedup"] != 1 else "")],
        ["Clients", f"{res['nodes']} nodes x {s['tp']} ranks; scored window {res['window_s']} s"],
        ["Mode", ("read-only" if res["read_only"] else "read/write") + f", preset {s.get('preset')}, routing "
                 f"{s['routing']}, lookups {'on' if res['lookups'] else 'off'}"],
    ]), ""]

    L += ["## What a resuming user sees (all deep tiers together)", "", _table(
        ["Gate", "Question", "Result", "Target", "Status"], [
            ["M1 Token-rate margin", "Do the deep tiers deliver a prefix faster than the GPU recomputes it?",
             m1_text(m1), f">= {g['margin_k']}x for 95% of resumes of >= {g['margin_min_store_tokens']} tokens",
             ICON[m1["status"]]],
            ["M5 Resume latency", "How long does a typical resume wait for its KV?",
             (f"p95 {_f(m5.get('hyd_p95_ms'), ' ms')} (p50 {_f(m5.get('hyd_p50_ms'), ' ms')}), {m5['n']} turns"
              if m5.get("hyd_p95_ms") is not None else m5.get("why", "–")),
             f"p95 <= {_int(g['resume_budget_ms'])} ms for 8k-64k token resumes" if g["resume_budget_ms"] else "off",
             ICON[m5["status"]]],
        ]), ""]

    L += ["## Each tier", "", "Every tier must pass on its own; a fast tier cannot hide a slow one.", ""]
    rows = []
    for n, p in res["tier"].items():
        m2, m3, m4 = p["M2"], p["M3"], p["M4"]
        rows.append([f"{n} M2 read keep-up", f"{_f(m2.get('keepup'))}; fetch p95 {_f(m2.get('fetch_p95_first_third_s'), ' s')}"
                     f" -> {_f(m2.get('fetch_p95_last_third_s'), ' s')}", f">= {g['read_keepup_min']}, not growing",
                     ICON[m2["status"]]])
        rows.append([f"{n} M3 write absorption",
                     (f"dropped {_pct(m3.get('drop_frac'), 2)}, lag p99 {_f(m3.get('lag_p99_s'), ' s')}, "
                      f"{'steady' if m3.get('growth_ok') else 'GROWING'}") if m3["status"] != "n/a" else m3["why"],
                     f"drops <= {_pct(g['put_drop_max'], 0)}, lag p99 <= {g['put_lag_p99_max_s']} s", ICON[m3["status"]]])
        rows.append([f"{n} M4 read-after-write",
                     f"{_pct(m4.get('missing_turn_frac'), 2)} of {m4['turns']} resumes missed an object",
                     f"<= {_pct(g['raw_miss_max'], 0)}", ICON[m4["status"]]])
    L += [_table(["Gate", "Result", "Target", "Status"], rows), ""]

    L += ["## Throughput and latency by tier", "", _table(
        ["Tier", "Reads offered GB/s", "Reads delivered GB/s", "Read peak 1 s GB/s", "Writes offered GB/s",
         "Writes absorbed GB/s", "Peak vs ceiling", "GET p50 / p99 ms", "Lookup p50 / p99 ms", "Errors"],
        [[n, _f(p["M2"].get("offered_GBps")), _f(p["M2"].get("delivered_GBps")), _f(p["M2"].get("peak_1s_GBps")),
          _f(p["M3"].get("offered_GBps")), _f(p["M3"].get("absorbed_GBps")),
          _pct(p["peak_vs_ceiling"]) if p["peak_vs_ceiling"] is not None else "–",
          f"{_f((p['latency_ms'].get('GET') or {}).get('p50'))} / {_f((p['latency_ms'].get('GET') or {}).get('p99'))}",
          f"{_f((p['latency_ms'].get('HEAD') or {}).get('p50'))} / {_f((p['latency_ms'].get('HEAD') or {}).get('p99'))}",
          p["errors"]] for n, p in res["tier"].items()]), ""]

    L += ["## Validity", "", _table(["Check", "Value", "Meaning"], [
        ["Client-bound", "YES" if v["client_bound"] else "no", "clients fell behind while storage had headroom"],
        ["Late read dispatch", _pct(v["late_frac"], 2) + (" (storage backlog)" if v["late_explained_by_backlog"] else ""),
         f"<= {_pct(g['late_max'], 0)}, or explained by a storage backlog"],
        ["Client CPU", f"{_pct(v['client_cpu_frac'])} of all cores, busiest rank {_pct(v['busiest_rank_frac'])}, "
                       f"{_f(v['client_cpu_s_per_GB'])} CPU-s per GB", "compare targets on CPU-s per GB"],
        ["Hard errors", v["hard_errors"], "any non-404 storage error fails the run"],
        ["Capacity", f"{v['capacity']} (shared working set {_f(v['shared_working_set_GiB'], ' GiB')}, "
                     f"storage cache {_f(v['storage_cache_gib'], ' GiB')})", "cache-resident results describe the cache"],
    ]), ""]

    if t["by_turn_type"]:
        L += ["## Resumes by where the KV came from", "", _table(
            ["Source", "Turns", "Hydration p50 ms", "p95 ms", "Lookup p95 ms", "Margin p5", "Margin p50"],
            [[b["type"], b["n"], b["hyd_p50_ms"], b["hyd_p95_ms"], b["lookup_p95_ms"], _f(b["margin_p5"], "x"),
              _f(b["margin_p50"], "x")] for b in t["by_turn_type"]]), ""]
    if t["by_store_tokens"]:
        L += ["## Resumes by tokens fetched", "",
              "Hydration = scheduled start to last object landed on the slowest rank (lookups included).", "",
              _table(["Tokens", "Turns", "p50 ms", "p95 ms", "Lookup p95 ms", "Storage tok/s p5", "Margin p5", "Margin p50"],
                     [[b["bucket"], b["n"], b["hyd_p50_ms"], b["hyd_p95_ms"], b["lookup_p95_ms"],
                       _int(b["storage_tok_s_p5"]), _f(b["margin_p5"], "x"), _f(b["margin_p50"], "x")]
                      for b in t["by_store_tokens"]]), ""]

    w = res["workload"]
    ts = w.get("token_share") or {}
    L += ["## Workload (from the schedule, not gated)", "", _table(["Item", "Value"], [
        ["Trace", f"{s.get('trace')}: {w.get('sessions')} sessions, {s.get('mode')} mode"
                  + (f", {s['arrival_rate']} arrivals/s" if s.get("arrival_rate") else "")],
        ["Token sources", ", ".join(f"{k} {_pct(ts.get(k))}" for k in ("hbm", "dram", "local", "shared", "recompute")
                                    if k in ts)],
        ["Turns that resume from a deep tier", _pct(w.get("resume_turn_share"))],
        ["GPU prefill load", f"peak minute {_pct(load.get('gpu_util_peak'))} of fleet capacity"],
    ]), ""]
    if res["ttft_model"]:
        L += ["## Modeled time to first token (context, not gated)", "", _table(
            ["Context", "Turns", "Recompute p50 s", "With storage p50 s", "With storage p95 s", "Speedup p50", "Speedup p5"],
            [[x["bucket"], x["n"], x["recompute_p50_s"], x["with_storage_p50_s"], x["with_storage_p95_s"],
              _f(x["speedup_p50"], "x"), _f(x["speedup_p5"], "x")] for x in res["ttft_model"]]), ""]
    p = res.get("prefill")
    if p:
        L += ["## Prefill curve", "", f"`{p['path']}`: {p['model']} on {p['gpu']} TP{p['tp']} {p['dtype'] or ''}, "
              f"{_int(p['tok_s_at_32k'])} tok/s at 32k tokens, calibrated **{p['calibrated']}**. Source: {p['source']}", ""]
    return "\n".join(L)


def load_value(r, axis):
    return r["load"]["mean_live_sessions"] if axis == "sessions" else r["speedup"]


def sweep_report(results, scale, name, axis, chart_file=None):
    unit = "live sessions" if axis == "sessions" else "x trace speed"
    L = [f"# kvbench sweep: {name}", "",
         f"**Storage keeps up (every tier's M2-M4):** {scale['io_label']}", "",
         f"**Resumes beat recompute and meet the latency budget (all gates):** {scale['full_label']}", ""]
    if scale.get("note"):
        L += [scale["note"], ""]
    if chart_file:
        L += [f"![resume latency vs load]({chart_file})", ""]
    rows = []
    for r in results:
        t, v = r["turn"], r["validity"]
        rows.append([_f(load_value(r, axis)), _f(r["load"]["gpus"]), _f(r["load"]["resumes_per_s"]), r["verdict"],
                     ", ".join(r["binding"] or []) or "–", _f(t["M1"].get("margin_p5"), "x"),
                     _f(t["M5"].get("hyd_p95_ms"), " ms") if t["M5"].get("hyd_p95_ms") is not None else
                     _f((t.get("all_resumes") or {}).get("hyd_p95_ms"), " ms (all sizes)"),
                     " / ".join(_f(p["M2"].get("delivered_GBps")) for p in r["tier"].values()),
                     _pct(v["late_frac"], 2), _pct(v["client_cpu_frac"], 0)])
    L += [_table([f"Load ({unit})", "GPUs", "Resumes/s", "Verdict", "First failing gate", "M1 margin p5",
                  "Resume p95", "Read GB/s (" + "/".join(results[0]["tiers"]) + ")" if results else "Read GB/s",
                  "Late", "Client CPU"], rows), ""]
    if results:
        s = results[0]["schedule"]
        L += [f"{s['model']} on {s['gpu']} TP{s['tp']}, {topology(results[0])}, {results[0]['nodes']} client nodes. "
              f"Per-run reports are in each run folder.", ""]
    return "\n".join(L)


def compare_report(results, names):
    L = ["# kvbench comparison", ""]
    rows = []
    for nm, r in zip(names, results):
        ts = r["workload"].get("token_share") or {}
        t = r["turn"]
        rows.append([nm, topology(r), "; ".join(f"{n}: {(p['target'] or {}).get('TARGET', '–')}" for n, p in r["tier"].items()),
                     _f(r["load"]["mean_live_sessions"]), r["verdict"], ", ".join(r["binding"] or []) or "–",
                     _f(t["M1"].get("margin_p5"), "x"), _f(t["M5"].get("hyd_p95_ms"), " ms"),
                     " / ".join(f"{_pct(ts.get(k), 0)}" for k in ("local", "shared", "recompute")),
                     " / ".join(f"{n} {_f(p['M2'].get('delivered_GBps'))}" for n, p in r["tier"].items()),
                     _f(r["validity"]["client_cpu_s_per_GB"])])
    L += [_table(["Run", "Topology", "Targets", "Live sessions", "Verdict", "First failing gate", "M1 margin p5",
                  "Resume p95", "Tokens local / shared / recompute", "Read GB/s", "CPU-s/GB"], rows), ""]
    loc = [(n, r) for n, r in zip(names, results) if r["schedule"]["tiers"] == "local"]
    both = [(n, r) for n, r in zip(names, results) if r["schedule"]["tiers"] == "both"]
    if len(loc) == 1 and len(both) == 1:
        (nl, rl), (nb, rb) = loc[0], both[0]
        a, b = rl["workload"]["token_share"], rb["workload"]["token_share"]
        L += ["## Value of the shared tier", "",
              f"Adding the shared tier ({nb} vs {nl}) cut recomputed tokens from {_pct(a.get('recompute'))} to "
              f"{_pct(b.get('recompute'))}; {_pct(b.get('shared'))} of tokens now come from shared storage "
              f"(resumes that moved servers or outgrew local capacity). Resume p95 went from "
              f"{_f(rl['turn']['M5'].get('hyd_p95_ms'), ' ms')} to {_f(rb['turn']['M5'].get('hyd_p95_ms'), ' ms')}; "
              f"M1 margin p5 from {_f(rl['turn']['M1'].get('margin_p5'), 'x')} to {_f(rb['turn']['M1'].get('margin_p5'), 'x')}.",
              "", "Compare only runs built from the same trace, model, fleet and arrival rate.", ""]
    return "\n".join(L)


def curve_report(c, chart_files):
    m = c["meta"]
    L = [f"# Storage curve: {c['target']}", "",
         f"{c['hosts']} client hosts, {m['procs']} processes each, {m['object_bytes'] / 2 ** 20:.2f} MiB objects"
         + (f" ({m['model']} TP{m['tp']}, {m['chunk_tokens']}-token chunks)" if m.get("model") else "")
         + f", read set {_f(c['set_gib_total'])} GiB ({c['capacity']}), background writes "
         f"{_f(m['bg_write_gbps_per_host'] * c['hosts'])} GB/s offered.", ""]
    k = c["knee"]
    if k:
        L += [f"**Knee:** {_f(k['GBps'])} GB/s at {k['inflight']} GETs in flight per host "
              f"(GET p99 {_f(k['get_p99_ms'], ' ms')}; beyond this, latency grows faster than throughput). "
              f"**Peak:** {_f(c['peak_GBps'])} GB/s.", ""]
    if c.get("prediction"):
        p = c["prediction"]
        L += [f"**Predicted capacity for `{p['schedule']}`:** about {_int(p['sessions'])} live sessions "
              f"({p['why']}). Confirm with replays at 0.75x, 1x and 1.25x of this.", ""]
    for f in chart_files:
        L += [f"![]({f})", ""]
    rows = [[x["inflight"], _f(x["GBps"]), _int(x["gets_per_s"]), _f(x["get_p50_ms"]), _f(x["get_p99_ms"]),
             _f(x["head_p50_ms"]), _f(x["head_p99_ms"]), _f(x["probe_p50_ms"]), _f(x["probe_p95_ms"]),
             _f(x["probe_margin"], "x") if x.get("probe_margin") is not None else "–", _f(x["write_GBps"]),
             _int(x["write_skipped"]), x["errors"], _pct(x["cpu_frac"], 0)] for x in c["levels"]]
    L += [_table(["In flight/host", "Read GB/s", "GETs/s", "GET p50 ms", "GET p99 ms", "Lookup p50 ms", "Lookup p99 ms",
                  f"Resume p50 ms", "Resume p95 ms", "Resume margin", "Writes GB/s", "Writes skipped", "Errors",
                  "Client CPU"], rows), ""]
    L += [f"Resume = fetching one session's {m['probe_tokens']:,} tokens ({m['probe_objects']} objects, at most "
          f"{m['probe_inflight']} in flight) while the load runs. Resume margin = GPU recompute time for those tokens "
          f"/ resume p95" + (f" ({c['prefill']})." if c.get("prefill") else " (needs --gpu and a prefill curve)."), ""]
    return "\n".join(L)
