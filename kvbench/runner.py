#!/usr/bin/env python3
"""Run kvbench plans (plan.py) with the aeiou binary and collect compact JSON telemetry.

  runner.py run --plan PREFIX --out DIR --results-prefix PREFIX --endpoint kv_shared=DIR|s3://bucket/prefix
                [--endpoint kv_local=DIR] [--s3 async|blocking|rdma|hipobj|verbs] [--object-direct-put] ...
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

import struct

import xxh3  # noqa: E402
import hashlib
import headroom as headroom_mod  # noqa: E402



RDMA_MODES = ("rdma", "hipobj", "verbs")
S3_MODES = ("async", "blocking") + RDMA_MODES


def _usable(value: str | None) -> str | None:
    """Return a resolved setting, or None when it is empty or still an unexpanded ${VAR}."""
    if not value:
        return None
    text = str(value).strip()
    if not text or "${" in text:
        return None
    return text


def _s3_endpoint(cfg: dict, backend: str) -> str | None:
    """S3 endpoint. s3-rdma uses S3_RDMA_ENDPOINT when set, otherwise S3_ENDPOINT."""
    if backend == "s3rdma":
        return _usable(cfg.get("S3_RDMA_ENDPOINT")) or _usable(cfg.get("S3_ENDPOINT"))
    return _usable(cfg.get("S3_ENDPOINT"))


def _cuobj_config(cfg: dict) -> str | None:
    """cuObject JSON path, selected with CUOBJ_ENV_PATH_JSON."""
    return _usable(cfg.get("CUOBJ_ENV_PATH_JSON"))


def _target_s3_mode(cfg: dict, cli: str | None = None, default: str = "async") -> str:
    """S3 mode: CLI argument, then the resolved target (user environment over target defaults)."""
    mode = cli or cfg.get("S3_MODE") or ("rdma" if cfg.get("BACKEND") == "s3rdma" else default)
    if cfg.get("BACKEND") == "s3rdma" and mode not in RDMA_MODES:
        raise SystemExit(f"target {cfg.get('TARGET', 's3-rdma')}: S3/RDMA mode {mode!r} must be one of {', '.join(RDMA_MODES)}")
    if mode not in S3_MODES:
        raise SystemExit(f"unknown S3 mode {mode!r}; use one of {', '.join(S3_MODES)}")
    return mode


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
              extra: list[str] | None = None, timeout_s=3600.0, log: Path | None = None,
              cache_direct=False, ranks: int = 1, rank: int = 0, coordinator: str | None = None) -> dict:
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
    if cache_direct:
        cmd += ["--cache", "direct"]   # FS_DIRECT=1: O_DIRECT on every POSIX file open
    if ranks and ranks > 1:
        if not coordinator:
            raise ValueError("--ranks above 1 needs --coordinator HOST:PORT")
        cmd += ["--ranks", str(ranks), "--rank", str(rank), "--coordinator", coordinator]
    if s3_mode:
        cmd += ["--s3", s3_mode]
    # aeiou stops a timeline at its first staging would-be drop by default, so the run would end
    # early and report one drop. Continue to the end: every drop is counted and M3 scores the
    # whole replay (the overflow still makes aeiou exit 1, which kvbench scores instead of aborting).
    cmd += ["--on-certain-failure", "continue"]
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
    verr = str(((report or {}).get("verdict") or {}).get("error"))
    lateness_invalid = proc.returncode != 0 and "lateness p99" in verr
    # aeiou exits 1 when write staging overflowed (a would-be drop); the run itself completed and
    # the report holds the staging telemetry, so kvbench scores it (M3 FAIL) instead of aborting
    staging_invalid = proc.returncode != 0 and "would-be drop" in verr
    if proc.returncode != 0 and not ((lateness_invalid or staging_invalid) and (report or {}).get("result")):
        err = ((report or {}).get("verdict") or {}).get("error")
        raise RuntimeError(f"aeiou run failed (rc={proc.returncode}, {err}):\n{proc.stdout}\n{proc.stderr}")
    return {"lateness_invalid": lateness_invalid, "staging_invalid": staging_invalid, "rank": rank, "ranks": ranks,
            "cmd": cmd, "wall_s": wall, "results_dir": rdir, "report": report or {}, "bin": str(binary)}


# ---------------------------------------------------------------- per-turn GET answers
def planned_get_opens(ast: dict) -> list[tuple[int, str]]:
    """(rid, path) of every planned GET open, in each path's planned order."""
    body = ast["actors"]["client"]["body"][0]["timeline"]["body"]
    lanes = []
    for s in body:
        if "parallel" in s:
            lanes = [c["cond"]["then"] if "cond" in c else c for c in s["parallel"]["body"]]
            break
    else:
        lanes = [body]
    events = []   # (planned_ns, lane, order, rid, path)
    order = 0
    for li, lane in enumerate(lanes):
        clock = 0
        env = {}
        rid = None

        def walk(stmts):
            nonlocal clock, rid, order
            for s in stmts:
                k = next(iter(s))
                if k == "compute":
                    clock += int(s[k]["ns"])
                elif k == "let":
                    o = s[k]["value"]["object"]
                    env[s[k]["name"]] = o
                elif k == "group":
                    m = str(s[k].get("measure", ""))
                    prev = rid
                    if m.startswith("h") and m[1:].isdigit():
                        rid = int(m[1:])
                    walk(s[k]["body"])
                    rid = prev
                elif k == "open" and rid is not None and "RDONLY" in s[k].get("flags", []):
                    o = env[s[k]["file"]["ref"]]
                    f = o["fields"]
                    tier = o["namespace"].removeprefix("kv_")
                    shard = f"{f['h0']}/{f['h1']}/" if "h0" in f and "h1" in f else ""   # --dir-sharding hex2
                    order += 1
                    events.append((clock, li, order, rid, f"{tier}/{shard}{f['run_id']}_{f['key']}.{f['ext']}"))
                elif k in ("cond",):
                    walk(s[k].get("then", []))
        walk(lane)
    events.sort()
    return [(e[3], e[4]) for e in events]


def read_answers(results_dir: Path, instance: int | None = None) -> list[tuple[int, int, int, bool]] | None:
    """Answers of this client's actor instance (client.<i>.answers); every file when instance is None."""
    pat = f"*.{instance}.answers" if instance is not None else "*.answers"
    files = sorted((Path(results_dir) / "order").glob(pat)) if results_dir else []
    if not files:
        return None
    out = []
    for fp in files:
        b = fp.read_bytes()
        data = b[b.index(b"\n") + 1:]
        for i in range(0, len(data) - 31, 32):
            name, issued, done, kind, present = struct.unpack_from("<QqqBB", data, i)
            out.append((issued, name, kind, bool(present)))
    return out


def per_turn_gets(ast_path: Path, results_dir: Path, instance: int | None = None) -> dict | None:
    """Per turn: planned GET opens and GET opens aeiou answered present, from the answers file."""
    answers = read_answers(results_dir, instance)
    if answers is None:
        return None
    planned = planned_get_opens(json.loads(Path(ast_path).read_text()))
    by_path: dict[str, list[int]] = {}
    hashes: dict[int, str] = {}
    for rid, path in planned:
        by_path.setdefault(path, []).append(rid)
        if len(path) <= 128:
            hashes[xxh3.xxh3_64(path.encode())] = path
    opens: dict[str, list[tuple[int, bool]]] = {}
    unknown = 0
    for issued, name, kind, present in answers:
        if kind != 1:
            continue
        path = hashes.get(name)
        if path is None:
            unknown += 1
            continue
        opens.setdefault(path, []).append((issued, present))
    per_turn: dict[int, dict] = {}
    mismatched_paths = 0
    for path, rids in by_path.items():
        recs = sorted(opens.get(path, []))
        if len(recs) != len(rids):
            mismatched_paths += 1
        for rid, (_, present) in zip(rids, recs):
            t = per_turn.setdefault(rid, {"answered_gets": 0, "present_gets": 0})
            t["answered_gets"] += 1
            t["present_gets"] += int(present)
    return {"per_turn": per_turn, "unknown_open_answers": unknown, "mismatched_paths": mismatched_paths}


def _sha256_file(path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def target_audit() -> dict:
    """Target env files configured for this host (SHARED_TARGET / LOCAL_TARGET) and their sha256."""
    import targets
    out = {}
    for tier in ("shared", "local"):
        name = os.environ.get(f"{tier.upper()}_TARGET")
        if not name:
            continue
        try:
            p = targets.path(name)
        except SystemExit:
            continue
        out[tier] = {"target": os.path.basename(p)[:-4], "sha256": _sha256_file(p)}
    return out


def run_plan(plan_prefix: Path, out_dir: Path, results_prefix: Path, *, endpoints: list[str], root: Path | None = None,
             s3_mode=None, object_direct_put=False, posix_mode=None, clean=True, drop_caches=False,
             aeiou_bin=None, node=0, headroom_interval_s=0.5, nic_iface=None, timeout_s=3600.0,
             cache_direct=False, ranks: int = 1, rank: int = 0, coordinator: str | None = None,
             fleet_ast: Path | None = None) -> dict:
    """Run one client's plan. With ranks > 1 the client is rank `rank` of an aeiou multi-rank run of
    the fleet abstract `fleet_ast` (plan.py fleet); its own results are this host's part of the report."""
    plan_prefix = Path(plan_prefix)
    plan_path = plan_prefix.with_name(plan_prefix.name + ".plan.json")
    plan = json.loads(plan_path.read_text())
    ast = plan_path.parent / plan["ast"]
    multi = bool(ranks and ranks > 1)
    if multi:
        if fleet_ast is None:
            raise ValueError("ranks > 1 needs the fleet abstract (plan.py fleet)")
        ast = Path(fleet_ast)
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
                    log=out_dir / "aeiou_run.log", cache_direct=cache_direct, ranks=ranks, rank=rank,
                    coordinator=coordinator)
    hr = sampler.stop()
    report = run["report"]
    # rank 0's report.json is the merged report of all ranks; its own part is "this_host".
    # Every other rank writes its own rank-R.report.json in the shared run directory.
    if multi and rank != 0:
        own = Path(run["results_dir"]) / f"rank-{rank}.report.json" if run["results_dir"] else None
        if own is None or not own.is_file():
            raise RuntimeError(f"rank {rank}: missing {own}")
        report = json.loads(own.read_text())
    res = report.get("result") or {}
    if multi and rank == 0 and isinstance(report.get("this_host"), dict):
        res = report["this_host"]
    tl = res.get("timeline") or {}
    groups = tl.get("groups") or {}

    node_ast = plan_path.parent / plan["ast"]
    gets = per_turn_gets(node_ast, run["results_dir"], rank if multi else None) if plan["mode"] == "replay" else None
    turns = []
    for t in plan.get("turns", []):
        g = groups.get(f"h{t['rid']}")
        row = dict(t)
        row["hydration_ms"] = _ms(g["max_ns"]) if g and g.get("count") else None
        pt = (gets or {}).get("per_turn", {}).get(t["rid"])
        if t.get("planned_gets") is not None:
            row["completed_gets"] = pt["present_gets"] if pt else (0 if gets else None)
            row["get_misses"] = (max(t["planned_gets"] - row["completed_gets"], 0)
                                if row["completed_gets"] is not None else None)
        row["margin"] = (round(t["recompute_s"] * 1000.0 / row["hydration_ms"], 4)
                         if row["hydration_ms"] and t.get("recompute_s") is not None else None)
        turns.append(row)

    lag = tl.get("lag") or {}
    late = tl.get("lateness") or {}
    # aeiou reports timeline lag as p50_ns / p99_ns / max_ns (no p95); keep p99 and max
    hr["dispatch_lag_p99_ms"] = _ms(lag.get("p99_ns"))
    (out_dir / f"headroom_node{node}.json").write_text(json.dumps(hr, indent=1) + "\n")
    staging = tl.get("staging") or {}
    drops = sum(int(v.get("drops", v.get("would_be_drops", 0)) or 0) for v in staging.values() if isinstance(v, dict))
    elapsed = float(res.get("elapsed_ns") or 0) / 1e9 or run["wall_s"]
    tel = {
        "executor": "aeiou", "aeiou_bin": run["bin"], "aeiou_cmd": run["cmd"], "plan": str(plan_path), "mode": plan["mode"],
        "results_dir": str(run["results_dir"]), "wall_s": round(run["wall_s"], 4), "elapsed_s": round(elapsed, 4),
        "fs_separation_ok": fs_ok, "fs_separation_issues": fs_issues,
        "object_direct_put": report.get("object_direct_put"), "object_copy_objects": report.get("object_copy_objects"),
        "s3_mode": s3_mode, "by_kind": res.get("by_kind"), "expected_errors": res.get("expected_errors"),
        "bytes_read": int(res.get("bytes_read") or 0), "bytes_written": int(res.get("bytes_written") or 0),
        "timeline_lag": {"lanes": lag.get("lanes"), "p50_ms": _ms(lag.get("p50_ns")),
                         "p99_ms": _ms(lag.get("p99_ns")), "max_ms": _ms(lag.get("max_ns"))},
        "lateness": {"p95_ms": _ms(late.get("p95_ns")), "p99_ms": _ms(late.get("p99_ns")), "max_ms": _ms(late.get("max_ns"))},
        "staging": staging, "staging_would_be_drops": drops,
        "staging_overflow": bool(run.get("staging_invalid")),
        "staging_bytes": plan.get("staging_bytes"),
        "posix_cache": "direct" if cache_direct else "per-open",
        "ranks": ranks if multi else 1, "rank": rank if multi else 0,
        "store_groups": {k: {"count": v.get("count"), "p95_ms": _ms(v.get("p95_ns"))}
                         for k, v in groups.items() if k.startswith("store_")},
        "turns": turns,
        "per_turn_gets": None if gets is None else {k: gets[k] for k in ("unknown_open_answers", "mismatched_paths")},
        "plan_ops": plan["ops"], "speedup": plan["speedup"], "prefill": plan.get("prefill"),
        "storage_io_fingerprint": plan.get("storage_io_fingerprint"),
        "aeiou_verdict": report.get("verdict"), "host_lateness_invalid": run["lateness_invalid"], "headroom": hr,
    }
    tel["audit"] = dict(plan.get("audit") or {"storage_io_fingerprint": plan.get("storage_io_fingerprint")})
    tel["audit"]["plan_sha256"] = _sha256_file(plan_path)
    tel["audit"]["ast_sha256"] = _sha256_file(plan_path.parent / plan["ast"])
    tel["clock_skew"] = headroom_mod.sample_clock_offset()
    tel["store_lanes"] = plan.get("store_lanes")
    tel["dir_sharding"] = plan.get("dir_sharding", "none")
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
def _truthy(v) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def host_endpoints(run_id: str, s3_override: str | None = None) -> tuple[list[str], dict, str]:
    """Endpoints and aeiou modes from SHARED_TARGET / LOCAL_TARGET (targets/*.env)."""
    import targets
    eps, env, proto = [], {}, "posix"
    direct = False
    fs_direct = {}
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
            # --cache direct applies to every POSIX namespace of the run
            fs_direct[f"kv_{tier}"] = _truthy(cfg.get("FS_DIRECT"))
            direct = direct or _truthy(cfg.get("FS_DIRECT"))
        elif backend in ("s3", "s3rdma"):
            proto = "s3"
            bucket = cfg.get("S3_BUCKET") or os.environ.get("S3_BUCKET", "kvbench")
            eps.append(f"kv_{tier}=s3://{bucket}/{cfg.get('S3_PREFIX', 'kvbench')}")
            endpoint = _s3_endpoint(cfg, backend)
            if endpoint:
                env["AWS_ENDPOINT_URL"] = endpoint
                env["AWS_ENDPOINT_URL_S3"] = endpoint
            if backend == "s3rdma":
                s3_mode = _target_s3_mode(cfg, s3_override)
            else:
                s3_mode = s3_override or cfg.get("S3_MODE", "async")
            cuobj = _cuobj_config(cfg)
            if backend == "s3rdma" and s3_mode == "rdma" and cuobj:
                env["CUOBJ_ENV_PATH_JSON"] = cuobj
        else:
            raise SystemExit(f"target {name}: BACKEND {backend!r} is not supported (fs | s3 | s3rdma)")
    host_endpoints.direct = direct
    host_endpoints.fs_direct = fs_direct
    return eps, env, (s3_mode or proto)


def clean_targets(tier: str = "all") -> dict:
    """Empty the POSIX roots (or S3 prefixes) of the configured targets. Used once per run by the
    controller: the shared tier once, from one client, and each client's local tier on that client."""
    import targets
    out = {}
    for t, name in (("shared", os.environ.get("SHARED_TARGET")), ("local", os.environ.get("LOCAL_TARGET"))):
        if not name or tier not in ("all", t):
            continue
        cfg = targets.load(name)
        if cfg.get("BACKEND") == "fs":
            root = Path(cfg["FS_ROOT"])
            n = 0
            if root.is_dir():
                for e in root.iterdir():
                    if e.is_dir() and not e.is_symlink():
                        shutil.rmtree(e)
                    else:
                        e.unlink()
                    n += 1
            root.mkdir(parents=True, exist_ok=True)
            out[t] = {"root": str(root), "removed": n}
        else:
            out[t] = {"skipped": "object store: emptied by rank 0 with --clean-namespaces"}
    return out


def plan_namespaces(prefix: Path, fleet_ast: Path | None = None) -> dict:
    """Namespaces of the abstract aeiou will run: {name: protocol}. The fleet abstract when given."""
    prefix = Path(prefix)
    plan_path = prefix.with_name(prefix.name + ".plan.json")
    plan = json.loads(plan_path.read_text())
    ast_path = Path(fleet_ast) if fleet_ast else plan_path.parent / plan["ast"]
    ast = json.loads(ast_path.read_text())
    return {name: ns.get("protocol", "posix") for name, ns in (ast.get("namespaces") or {}).items()}


def run_host(a) -> dict:
    import plan as plan_mod
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    eps, env, mode = host_endpoints(a.run_id, getattr(a, "s3_mode", None))
    fs_direct = dict(getattr(host_endpoints, "fs_direct", {}))
    os.environ.update(env)
    prefix = out / "plan"
    proto = "s3" if mode in S3_MODES else "posix"
    p = plan_mod.compile_schedule(a.schedule, prefix, node=a.node, tier=a.tier, protocol=proto, run_id=a.run_id,
                                  speedup=a.speedup, read_only=a.read_only, write_style=a.write_style,
                                  mode=a.mode, prefill_path=a.prefill, duration_s=a.duration,
                                  shards=a.shards_per_block, max_events=a.max_events,
                                  read_lanes=a.read_lanes, store_lanes=a.store_lanes,
                                  dir_sharding=a.dir_sharding)
    ranks = int(a.ranks or 1)
    multi = ranks > 1
    base = Path(os.environ.get("KVBENCH_RESULTS", "/dev/shm/kvbench-results"))
    # multi-rank runs share one results directory (aeiou checks it is shared by every rank)
    results = Path(a.results_prefix or (base / ("fleet" if multi else f"node{a.node}")))
    results.parent.mkdir(parents=True, exist_ok=True)
    fleet_ast = Path(a.fleet_ast) if a.fleet_ast else None
    if multi and fleet_ast is None:
        raise SystemExit("--ranks > 1 needs --fleet-ast (built by `plan.py fleet`)")
    # Only the namespaces this plan declares get an endpoint or a protocol flag: aeiou refuses an
    # --endpoint, --s3 or --cache for a name the abstract does not have (e.g. SHARED_TARGET set on a
    # --tiers local schedule, or LOCAL_TARGET set on a shared-only schedule).
    nss = plan_namespaces(prefix, fleet_ast if multi else None)
    eps = [ep for ep in eps if ep.split("=", 1)[0] in nss]
    has_posix = any(pr != "s3" for pr in nss.values())
    # FS_DIRECT of the POSIX targets this plan actually uses (an unused target's FS_DIRECT does not count)
    direct = any(v for ns, v in fs_direct.items() if ns in nss) or _truthy(os.environ.get("FS_DIRECT"))
    has_s3 = any(pr == "s3" for pr in nss.values())
    posix_mode = None
    if has_posix and has_s3 and mode in ("async",) + RDMA_MODES:
        # a run with both protocols needs APIs of one kind: event-driven io_uring with async S3
        posix_mode = "io_uring"
    tel = run_plan(prefix, out, results, endpoints=eps, s3_mode=mode if has_s3 else None,
                   object_direct_put=has_s3, node=a.node, drop_caches=a.drop_caches, posix_mode=posix_mode,
                   clean=not a.no_clean, cache_direct=direct and has_posix,
                   ranks=ranks, rank=int(a.rank or 0), coordinator=a.coordinator, fleet_ast=fleet_ast)
    tel["plan_summary"] = {k: p[k] for k in ("ops", "lanes", "tiers")}
    tel.setdefault("audit", {})["targets"] = target_audit()
    (out / "telemetry.json").write_text(json.dumps(tel, indent=1) + "\n")
    return tel


def plan_default_store_lanes() -> int:
    import plan as plan_mod
    return plan_mod.STORE_LANES


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--plan", required=True, help="plan prefix (PREFIX.ast.json + PREFIX.plan.json)")
    r.add_argument("--out", required=True)
    r.add_argument("--results-prefix", required=True)
    r.add_argument("--endpoint", action="append", default=[], help="NS=DIR or NS=s3://bucket/prefix")
    r.add_argument("--root")
    r.add_argument("--s3", dest="s3_mode", choices=S3_MODES)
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
    k.add_argument("--s3", dest="s3_mode", default=None, choices=S3_MODES)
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
    h.add_argument("--s3", dest="s3_mode", default=None, choices=S3_MODES,
                   help="S3 transport; overrides S3_MODE and the target default")
    h.add_argument("--read-only", "--no-puts", dest="read_only", action="store_true")
    h.add_argument("--write-style", default="native", choices=["native", "staged"])
    h.add_argument("--prefill")
    h.add_argument("--duration", type=float)
    h.add_argument("--read-lanes", type=int, default=4)
    h.add_argument("--store-lanes", type=int, default=plan_default_store_lanes(),
                   help="write worker lanes per client (default 1); sensitivity knob")
    h.add_argument("--dir-sharding", default="none", choices=["none", "hex2"],
                   help="object layout: none (flat, default) or hex2 (2-level sha256(key) subdirectories)")
    h.add_argument("--shards-per-block", type=int)
    h.add_argument("--max-events", type=int)
    h.add_argument("--results-prefix")
    h.add_argument("--drop-caches", action="store_true")
    h.add_argument("--no-clean", action="store_true", help="do not empty the namespace roots first")
    h.add_argument("--ranks", type=int, default=1, help="physical clients in this run (aeiou --ranks)")
    h.add_argument("--rank", type=int, default=0, help="this client's index (aeiou --rank)")
    h.add_argument("--coordinator", help="HOST:PORT of rank 0's aeiou coordinator (ranks > 1)")
    h.add_argument("--fleet-ast", help="fleet abstract from `plan.py fleet` (ranks > 1)")
    c = sub.add_parser("clean", help="empty this host's target namespace roots once, before a run")
    c.add_argument("--tier", default="all", choices=["all", "local", "shared"])
    a = ap.parse_args(argv)
    if a.cmd == "clean":
        print(json.dumps(clean_targets(a.tier)))
        return 0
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
        endpoint, protocol = a.endpoint, a.protocol
        s3_mode = a.s3_mode or "async"
        if a.target:
            import targets
            c = targets.load(a.target)
            if c["BACKEND"] == "fs":
                protocol, endpoint = "posix", endpoint or c["FS_ROOT"]
            else:
                protocol = "s3"
                endpoint = endpoint or "s3://" + (c.get("S3_BUCKET") or "kvbench") + "/kvbench-ceiling"
                ep = _s3_endpoint(c, c["BACKEND"])
                if ep:
                    os.environ["AWS_ENDPOINT_URL"] = os.environ["AWS_ENDPOINT_URL_S3"] = ep
                # CLI --s3 wins; otherwise use the resolved target (user environment over target defaults).
                s3_mode = _target_s3_mode(c, a.s3_mode)
                cuobj = _cuobj_config(c)
                if cuobj and s3_mode == "rdma":
                    os.environ["CUOBJ_ENV_PATH_JSON"] = cuobj
        if not endpoint:
            raise SystemExit("ceiling needs --endpoint or --target")
        print(json.dumps(run_ceiling(Path(a.out), Path(a.results_prefix), endpoint=endpoint, protocol=protocol,
                                     object_bytes=a.object_bytes, count=a.count, width=a.width, s3_mode=s3_mode,
                                     root=a.root, aeiou_bin=a.aeiou_bin), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
