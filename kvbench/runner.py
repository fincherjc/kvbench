#!/usr/bin/env python3
"""Run kvbench plans (plan.py) with the aeiou binary and collect compact JSON telemetry.

  runner.py run --plan PREFIX --out DIR --results-prefix PREFIX --endpoint kv_shared=DIR|s3://bucket/prefix
                [--endpoint kv_local=DIR] [--s3 async|blocking|rdma] [--object-direct-put] ...
  runner.py ceiling --out DIR --results-prefix PREFIX --endpoint DIR|s3://... [--protocol posix|s3]

run writes DIR/telemetry.json: aeiou's report summary, host headroom, fs_separation, and the
per-turn results decoded from aeiou itself:
  hydration_ms   the measured group "h<rid>" of each turn (report.json result.timeline.groups)
  misses         planned lookups / GETs that aeiou answered ENOENT (POSIX) or 404 / NoSuchKey (S3),
                 read from the run-order log order/*.order and mapped back to turns through
                 aeiou dry-run --emit-trace (planned op order) and the plan's per-lane tags.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import headroom as headroom_mod  # noqa: E402



def find_aeiou_bin(explicit: str | None = None) -> Path:
    for c in (explicit, os.environ.get("AEIOU_BIN"), REPO_ROOT / "bin" / "aeiou", shutil.which("aeiou")):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return Path(c)
    raise FileNotFoundError("aeiou binary not found. Run scripts/build_aeiou.sh or pass --aeiou-bin.")


def check_fs_separation(results_parent: Path, data_dirs: list[Path]) -> tuple[bool, list[str]]:
    """Results must sit on a different filesystem (st_dev) from every POSIX data directory."""
    issues = []
    res_dev = os.stat(results_parent).st_dev
    for d in data_dirs:
        probe = Path(d)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if os.stat(probe).st_dev == res_dev:
            issues.append(f"results dir {results_parent} shares a filesystem with data dir {d}")
    return not issues, issues


def latest_results_dir(prefix: Path) -> Path | None:
    dirs = [p for p in prefix.parent.glob(prefix.name + "-*") if p.is_dir()]
    return max(dirs, key=lambda p: p.stat().st_mtime) if dirs else None


def _ms(ns) -> float | None:
    return None if ns is None else round(float(ns) / 1e6, 4)


def run_aeiou(ast: Path, results_prefix: Path, *, endpoints: list[str], root: Path, s3_mode=None,
              object_direct_put=False, posix_mode=None, clean=True, drop_caches=False, aeiou_bin=None,
              extra: list[str] | None = None, timeout_s=3600.0, log: Path | None = None) -> dict:
    binary = find_aeiou_bin(aeiou_bin)
    root.mkdir(parents=True, exist_ok=True)
    results_prefix.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(binary), "run", str(ast), "--replicas", "1", "--root", str(root), "--results", str(results_prefix)]
    for ep in endpoints:
        cmd += ["--endpoint", ep]
    if clean:
        cmd.append("--clean-namespaces")
    if not drop_caches:
        cmd.append("--no-drop-caches")
    if posix_mode:
        cmd += ["--posix", posix_mode]
    if s3_mode:
        cmd += ["--s3", s3_mode]
    if object_direct_put:
        cmd.append("--object-direct-put")
    cmd += extra or []
    env = dict(os.environ)
    env.pop("AEIOU_CONFIG", None)
    t0 = time.monotonic()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s)
    wall = time.monotonic() - t0
    if log:
        log.write_text(proc.stdout + proc.stderr)
    rdir = latest_results_dir(results_prefix)
    report = json.loads((rdir / "report.json").read_text()) if rdir and (rdir / "report.json").is_file() else None
    lateness_invalid = proc.returncode != 0 and "lateness p99" in str(((report or {}).get("verdict") or {}).get("error"))
    if proc.returncode != 0 and not (lateness_invalid and (report or {}).get("result")):
        err = ((report or {}).get("verdict") or {}).get("error")
        raise RuntimeError(f"aeiou run failed (rc={proc.returncode}, {err}):\n{proc.stdout}\n{proc.stderr}")
    return {"lateness_invalid": lateness_invalid, "cmd": cmd, "wall_s": wall, "results_dir": rdir, "report": report or {}, "bin": str(binary)}


def run_plan(plan_prefix: Path, out_dir: Path, results_prefix: Path, *, endpoints: list[str], root: Path | None = None,
             s3_mode=None, object_direct_put=False, posix_mode=None, clean=True, drop_caches=False,
             aeiou_bin=None, node=0, headroom_interval_s=0.5, nic_iface=None, timeout_s=3600.0) -> dict:
    plan_prefix = Path(plan_prefix)
    plan_path = plan_prefix.with_name(plan_prefix.name + ".plan.json")
    plan = json.loads(plan_path.read_text())
    ast = plan_path.parent / plan["ast"]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results_prefix = Path(results_prefix)
    root = Path(root) if root else out_dir / "aeiou_root"

    posix_dirs, has_s3 = [], False
    for ep in endpoints:
        target = ep.split("=", 1)[1] if "=" in ep else ep
        if target.startswith("s3://"):
            has_s3 = True
        else:
            posix_dirs.append(Path(target))
    if not posix_dirs and not has_s3:
        posix_dirs.append(root)
    results_prefix.parent.mkdir(parents=True, exist_ok=True)
    fs_ok, fs_issues = check_fs_separation(results_prefix.parent, posix_dirs)

    sampler = headroom_mod.HeadroomSampler(node=node, interval_s=headroom_interval_s, nic_iface=nic_iface).start()
    run = run_aeiou(ast, results_prefix, endpoints=endpoints, root=root, s3_mode=s3_mode,
                    object_direct_put=object_direct_put, posix_mode=posix_mode, clean=clean,
                    drop_caches=drop_caches, aeiou_bin=aeiou_bin, timeout_s=timeout_s,
                    log=out_dir / "aeiou_run.log")
    hr = sampler.stop()
    report = run["report"]
    res = report.get("result") or {}
    tl = res.get("timeline") or {}
    groups = tl.get("groups") or {}

    turns = []
    for t in plan.get("turns", []):
        g = groups.get(f"h{t['rid']}")
        row = dict(t)
        row["hydration_ms"] = _ms(g["max_ns"]) if g and g.get("count") else None
        row["margin"] = (round(t["recompute_s"] * 1000.0 / row["hydration_ms"], 4)
                         if row["hydration_ms"] and t.get("recompute_s") is not None else None)
        turns.append(row)

    lag = tl.get("lag") or {}
    late = tl.get("lateness") or {}
    hr["dispatch_late_p95_ms"] = _ms(lag.get("p95_ns")) or 0.0
    (out_dir / f"headroom_node{node}.json").write_text(json.dumps(hr, indent=1) + "\n")
    staging = tl.get("staging") or {}
    drops = sum(int(v.get("would_be_drops", 0) or 0) for v in staging.values() if isinstance(v, dict))
    elapsed = float(res.get("elapsed_ns") or 0) / 1e9 or run["wall_s"]
    tel = {
        "executor": "aeiou", "aeiou_bin": run["bin"], "plan": str(plan_path), "mode": plan["mode"],
        "results_dir": str(run["results_dir"]), "wall_s": round(run["wall_s"], 4), "elapsed_s": round(elapsed, 4),
        "fs_separation_ok": fs_ok, "fs_separation_issues": fs_issues,
        "object_direct_put": report.get("object_direct_put"), "object_copy_objects": report.get("object_copy_objects"),
        "s3_mode": s3_mode, "by_kind": res.get("by_kind"), "expected_errors": res.get("expected_errors"),
        "bytes_read": int(res.get("bytes_read") or 0), "bytes_written": int(res.get("bytes_written") or 0),
        "timeline_lag": {"p95_ms": _ms(lag.get("p95_ns")), "max_ms": _ms(lag.get("max_ns"))},
        "lateness": {"p95_ms": _ms(late.get("p95_ns")), "p99_ms": _ms(late.get("p99_ns")), "max_ms": _ms(late.get("max_ns"))},
        "staging_would_be_drops": drops,
        "store_groups": {k: {"count": v.get("count"), "p95_ms": _ms(v.get("p95_ns"))}
                         for k, v in groups.items() if k.startswith("store_")},
        "turns": turns,
        "plan_ops": plan["ops"], "speedup": plan["speedup"], "prefill": plan.get("prefill"),
        "storage_io_fingerprint": plan.get("storage_io_fingerprint"),
        "aeiou_verdict": report.get("verdict"), "host_lateness_invalid": run["lateness_invalid"], "headroom": hr,
    }
    tel["read_gbps"] = round(tel["bytes_read"] / 1e9 / max(elapsed, 1e-9), 4)
    tel["write_gbps"] = round(tel["bytes_written"] / 1e9 / max(elapsed, 1e-9), 4)
    (out_dir / "telemetry.json").write_text(json.dumps(tel, indent=1) + "\n")
    return tel


def run_ceiling(out_dir: Path, results_prefix: Path, *, endpoint: str, protocol="posix", object_bytes=1 << 20,
                count=16, width=4, s3_mode="async", root: Path | None = None, aeiou_bin=None) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ns = {"pattern": "ceiling_obj_{k}.data", "fields": {"k": "int"}, "size": "as_written", "seed": 99}
    if protocol == "s3":
        ns["protocol"] = "s3"
    per = max(1, count // max(1, width))
    ref = {"ref": "f"}
    lane = [{"loop": {"index": "i", "to": per, "body": [
        {"let": {"name": "f", "value": {"object": {"namespace": "ceil", "fields": {
            "k": {"add": [{"mul": [{"index": "w"}, per]}, {"index": "i"}]}}}}}},
        {"open": {"file": ref, "flags": ["WRONLY", "CREAT", "TRUNC"]}}, {"write": {"file": ref, "len": object_bytes}},
        {"close": {"file": ref}},
        {"open": {"file": ref, "flags": ["RDONLY"]}}, {"read": {"file": ref, "len": object_bytes}},
        {"close": {"file": ref}}, {"unlink": {"file": ref}}]}}]
    ast = {"ast": "0.36", "name": "kvbench_ceiling", "namespaces": {"ceil": ns},
           "actors": {"client": {"count": 1, "body": [{"parallel": {"index": "w", "width": width, "body": lane}}]}}}
    ast_path = out_dir / "ceiling.ast.json"
    ast_path.write_text(json.dumps(ast) + "\n")
    sampler = headroom_mod.HeadroomSampler(node=0, interval_s=0.25).start()
    run = run_aeiou(ast_path, Path(results_prefix), endpoints=[f"ceil={endpoint}"],
                    root=Path(root) if root else out_dir / "root",
                    s3_mode=s3_mode if protocol == "s3" else None, object_direct_put=protocol == "s3", aeiou_bin=aeiou_bin)
    hr = sampler.stop()
    res = run["report"].get("result") or {}
    el = float(res.get("elapsed_ns") or 0) / 1e9 or run["wall_s"]
    ev = headroom_mod.evaluate_headroom(hr)
    summary = {"mode": "ceiling", "protocol": protocol, "endpoint": endpoint, "object_bytes": object_bytes,
               "objects": per * width, "width": width, "elapsed_s": round(el, 4),
               "read_gbps": round(int(res.get("bytes_read") or 0) / 1e9 / el, 4),
               "write_gbps": round(int(res.get("bytes_written") or 0) / 1e9 / el, 4),
               "headroom_passed": ev["passed"], "headroom_tripped": ev["tripped"]}
    (out_dir / "ceiling.json").write_text(json.dumps(summary, indent=1) + "\n")
    return summary


# ---------------------------------------------------------------- one client host
def host_endpoints(run_id: str) -> tuple[list[str], dict, str]:
    """Endpoints and aeiou modes from SHARED_TARGET / LOCAL_TARGET (targets/*.env)."""
    import targets
    eps, env, proto = [], {}, "posix"
    shared = os.environ.get("SHARED_TARGET")
    local = os.environ.get("LOCAL_TARGET")
    s3_mode = None
    for tier, name in (("shared", shared), ("local", local)):
        if not name:
            continue
        cfg = targets.load(name)
        backend = cfg.get("BACKEND")
        if backend == "fs":
            eps.append(f"kv_{tier}={cfg['FS_ROOT']}")
        elif backend in ("s3", "s3rdma"):
            proto = "s3"
            bucket = cfg.get("S3_BUCKET") or os.environ.get("S3_BUCKET", "kvbench")
            eps.append(f"kv_{tier}=s3://{bucket}/{cfg.get('S3_PREFIX', 'kvbench')}")
            endpoint = cfg.get("S3_RDMA_ENDPOINT") if backend == "s3rdma" and cfg.get("S3_RDMA_ENDPOINT") else cfg.get("S3_ENDPOINT")
            if endpoint:
                env["AWS_ENDPOINT_URL"] = endpoint
                env["AWS_ENDPOINT_URL_S3"] = endpoint
            s3_mode = "rdma" if backend == "s3rdma" else cfg.get("S3_MODE", "async")
            if backend == "s3rdma" and cfg.get("CUFILE_ENV_PATH_JSON"):
                env["CUFILE_ENV_PATH_JSON"] = cfg["CUFILE_ENV_PATH_JSON"]
        else:
            raise SystemExit(f"target {name}: BACKEND {backend!r} is not supported (fs | s3 | s3rdma)")
    return eps, env, (s3_mode or proto)


def run_host(a) -> dict:
    import plan as plan_mod
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    eps, env, mode = host_endpoints(a.run_id)
    os.environ.update(env)
    prefix = out / "plan"
    proto = "s3" if mode in ("async", "blocking", "rdma") else "posix"
    p = plan_mod.compile_schedule(a.schedule, prefix, node=a.node, tier=a.tier, protocol=proto, run_id=a.run_id,
                                  speedup=a.speedup, read_only=a.read_only, write_style=a.write_style,
                                  mode=a.mode, prefill_path=a.prefill, duration_s=a.duration,
                                  shards=a.shards_per_block, max_events=a.max_events)
    results = Path(a.results_prefix or (Path(os.environ.get("KVBENCH_RESULTS", "/dev/shm/kvbench-results")) / f"node{a.node}"))
    results.parent.mkdir(parents=True, exist_ok=True)
    tel = run_plan(prefix, out, results, endpoints=eps, s3_mode=mode if proto == "s3" else None,
                   object_direct_put=proto == "s3", node=a.node, drop_caches=a.drop_caches)
    tel["plan_summary"] = {k: p[k] for k in ("ops", "lanes", "tiers")}
    (out / "telemetry.json").write_text(json.dumps(tel, indent=1) + "\n")
    return tel


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--plan", required=True, help="plan prefix (PREFIX.ast.json + PREFIX.plan.json)")
    r.add_argument("--out", required=True)
    r.add_argument("--results-prefix", required=True)
    r.add_argument("--endpoint", action="append", default=[], help="NS=DIR or NS=s3://bucket/prefix")
    r.add_argument("--root")
    r.add_argument("--s3", dest="s3_mode", choices=["async", "blocking", "rdma"])
    r.add_argument("--object-direct-put", action="store_true")
    r.add_argument("--posix", dest="posix_mode")
    r.add_argument("--no-clean", action="store_true")
    r.add_argument("--drop-caches", action="store_true")
    r.add_argument("--aeiou-bin")
    r.add_argument("--node", type=int, default=0)
    k = sub.add_parser("ceiling")
    k.add_argument("--out", required=True)
    k.add_argument("--results-prefix", required=True)
    k.add_argument("--endpoint", help="DIR or s3://bucket/prefix (default: from --target)")
    k.add_argument("--target", help="targets/*.env name; sets protocol, endpoint and S3 credentials/env")
    k.add_argument("--protocol", default="posix", choices=["posix", "s3"])
    k.add_argument("--object-bytes", type=int, default=1 << 20)
    k.add_argument("--count", type=int, default=16)
    k.add_argument("--width", type=int, default=4)
    k.add_argument("--s3", dest="s3_mode", default="async", choices=["async", "blocking", "rdma"])
    k.add_argument("--root")
    k.add_argument("--aeiou-bin")
    h = sub.add_parser("host", help="compile this host's node slice and run it on the configured targets")
    h.add_argument("--schedule", required=True, help="schedule folder")
    h.add_argument("--node", type=int, required=True)
    h.add_argument("--out", required=True)
    h.add_argument("--run-id", default="kvbench")
    h.add_argument("--speedup", type=float, default=1.0)
    h.add_argument("--mode", default="replay", choices=["replay", "cleanup", "prepopulate"])
    h.add_argument("--tier", default="auto", choices=["auto", "local", "shared", "both"])
    h.add_argument("--read-only", "--no-puts", dest="read_only", action="store_true")
    h.add_argument("--write-style", default="native", choices=["native", "staged"])
    h.add_argument("--prefill")
    h.add_argument("--duration", type=float)
    h.add_argument("--shards-per-block", type=int)
    h.add_argument("--max-events", type=int)
    h.add_argument("--results-prefix")
    h.add_argument("--drop-caches", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "host":
        tel = run_host(a)
        print(f"node{a.node} {a.mode} done: {tel['bytes_read']} B read, {tel['bytes_written']} B written, "
              f"{tel['elapsed_s']} s, fs_separation_ok={tel['fs_separation_ok']}")
        return 0
    if a.cmd == "run":
        tel = run_plan(Path(a.plan), Path(a.out), Path(a.results_prefix), endpoints=a.endpoint, root=a.root,
                       s3_mode=a.s3_mode, object_direct_put=a.object_direct_put, posix_mode=a.posix_mode,
                       clean=not a.no_clean, drop_caches=a.drop_caches, aeiou_bin=a.aeiou_bin, node=a.node)
        print(json.dumps({k: tel[k] for k in ("elapsed_s", "bytes_read", "bytes_written", "fs_separation_ok", "staging_would_be_drops")}, indent=1))
    else:
        endpoint, protocol, s3_mode = a.endpoint, a.protocol, a.s3_mode
        if a.target:
            import targets
            c = targets.load(a.target)
            if c["BACKEND"] == "fs":
                protocol, endpoint = "posix", endpoint or c["FS_ROOT"]
            else:
                protocol = "s3"
                endpoint = endpoint or "s3://" + (c.get("S3_BUCKET") or "kvbench") + "/kvbench-ceiling"
                ep = c.get("S3_RDMA_ENDPOINT") if c["BACKEND"] == "s3rdma" and c.get("S3_RDMA_ENDPOINT") else c.get("S3_ENDPOINT")
                if ep:
                    os.environ["AWS_ENDPOINT_URL"] = os.environ["AWS_ENDPOINT_URL_S3"] = ep
                s3_mode = "rdma" if c["BACKEND"] == "s3rdma" else c.get("S3_MODE", s3_mode)
                if c.get("CUFILE_ENV_PATH_JSON"):
                    os.environ["CUFILE_ENV_PATH_JSON"] = c["CUFILE_ENV_PATH_JSON"]
        if not endpoint:
            raise SystemExit("ceiling needs --endpoint or --target")
        print(json.dumps(run_ceiling(Path(a.out), Path(a.results_prefix), endpoint=endpoint, protocol=protocol,
                                     object_bytes=a.object_bytes, count=a.count, width=a.width, s3_mode=s3_mode,
                                     root=a.root, aeiou_bin=a.aeiou_bin), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
