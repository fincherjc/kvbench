#!/usr/bin/env python3
"""Compile kvbench schedules into aeiou 0.9.0 ASTs and execute them via the aeiou Rust runner.

Supports:
  - POSIX targets (local NVMe / NFS mounted directories)
  - S3 targets (protocol: "s3", --object-direct-put, --s3 async|blocking|rdma)
  - Pre-run per-client ceiling check (ceiling subcommand)
  - Lightweight 1 Hz per-host headroom sampling (headroom.py) & compact JSON telemetry
    (no per-object CSV overhead)

CLI:
  python3 kvbench/aeiou_exec.py compile --schedule DIR --out AST.json [options]
  python3 kvbench/aeiou_exec.py run --ast AST.json --out DIR --results-prefix PREFIX [options]
  python3 kvbench/aeiou_exec.py ceiling --out DIR --results-prefix PREFIX [options]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import headroom as headroom_mod  # noqa: E402


def find_aeiou_bin(explicit: str | None = None) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env_bin = os.environ.get("AEIOU_BIN")
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(REPO_ROOT / "bin" / "aeiou")
    candidates.append(Path("/workspace/aeiou/runner/target/release/aeiou"))
    which = shutil.which("aeiou")
    if which:
        candidates.append(Path(which))
    for p in candidates:
        if p.is_file() and os.access(p, os.X_OK):
            return p
    raise FileNotFoundError(
        "aeiou binary not found. Run scripts/build_aeiou.sh or pass --aeiou-bin."
    )


def check_fs_separation(results_parent: Path, data_dirs: list[Path]) -> tuple[bool, list[str]]:
    """Verify results directory is on a different filesystem (st_dev) from POSIX data dirs."""
    issues: list[str] = []
    try:
        res_dev = os.stat(results_parent).st_dev
    except OSError as e:
        return False, [f"cannot stat results parent {results_parent}: {e}"]
    for d in data_dirs:
        probe = d
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            d_dev = os.stat(probe).st_dev
        except OSError as e:
            issues.append(f"cannot stat data dir {d}: {e}")
            continue
        if d_dev == res_dev:
            issues.append(
                f"results dir {results_parent} shares filesystem (st_dev={res_dev}) with data dir {d}"
            )
    return len(issues) == 0, issues


def _load_schedule_files(schedule_dir: Path, node: int | None = None) -> tuple[dict, list[dict], dict | None]:
    summary = None
    sum_path = schedule_dir / "summary.json"
    if sum_path.is_file():
        summary = json.loads(sum_path.read_text())

    if node is not None:
        files = [schedule_dir / f"node{node}.jsonl"]
        if not files[0].is_file():
            raise FileNotFoundError(f"missing schedule file: {files[0]}")
    else:
        files = sorted(Path(p) for p in glob.glob(str(schedule_dir / "node*.jsonl")))
        if not files:
            raise FileNotFoundError(f"no node*.jsonl files in {schedule_dir}")

    meta = None
    records: list[dict] = []
    for fp in files:
        with fp.open("r") as f:
            first = f.readline()
            if not first:
                continue
            m = json.loads(first)["meta"]
            if meta is None:
                meta = m
            for line in f:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
    if meta is None:
        raise ValueError(f"empty schedule in {schedule_dir}")
    return meta, records, summary


def _safe_key(tier: str, vnode: int | None, node: int, block: int, shard: int) -> str:
    if tier == "local":
        tag = f"v{vnode}" if vnode is not None else f"n{node}"
        return f"{tag}_b{block}_s{shard}"
    return f"b{block}_s{shard}"


def compile_schedule(
    schedule_dir: str | Path,
    out_ast: str | Path,
    *,
    node: int | None = None,
    tier: str = "auto",
    protocol: str = "posix",
    run_id: str = "kvbench",
    speedup: float = 1.0,
    object_bytes: int | None = None,
    max_events: int | None = None,
    include_lookups: bool = True,
    write_style: str = "native",
    shards_per_block: int | None = None,
) -> dict:
    """Compile a kvbench schedule into an aeiou 0.36 timeline AST.

    Parameters
    ----------
    schedule_dir : directory containing node*.jsonl (and optional summary.json)
    out_ast      : destination path for the compiled *.ast.json
    node         : compile only node<N>.jsonl, or None to compile all nodes together
    tier         : 'auto', 'local', 'shared', or 'both'
    protocol     : 'posix' or 's3' for the shared namespace (local is always posix)
    speedup      : compile-time clock divisor applied to timeline compute.ns deltas
    object_bytes : override object size in bytes (defaults to schedule meta.object_bytes)
    max_events   : optional cap on compiled events (useful for fast smoke tests)
    write_style  : 'native' (direct open/write/close on .data) or 'staged' (.tmp + rename -> .data)
    shards_per_block : override objects_per_block_per_rank (default: 1 for compact AST or meta value)
    """
    sched_path = Path(schedule_dir)
    out_path = Path(out_ast)
    meta, records, summary = _load_schedule_files(sched_path, node=node)

    sched_tiers = meta.get("tiers", "shared")
    if tier == "auto":
        active_tiers = ["local", "shared"] if sched_tiers == "both" else [sched_tiers]
    elif tier == "both":
        active_tiers = ["local", "shared"]
    else:
        active_tiers = [tier]

    obj_bytes = int(object_bytes if object_bytes is not None else meta.get("object_bytes", 65536))
    n_shards = int(shards_per_block if shards_per_block is not None else meta.get("objects_per_block_per_rank", 1))
    speed = max(float(speedup), 1e-6)

    # Flatten schedule records into deterministic chronological events:
    # (t_ms, priority, vnode_or_node, rid, op_kind, tier, block, shard)
    # Priority: 0=lookup/get, 1=put, 2=delete (matches replay.py ordering)
    events: list[tuple[float, int, int, int, str, str, int, int]] = []
    nodes_seen: set[int] = set()
    vnodes_seen: set[int] = set()

    for r in records:
        rid = int(r["rid"])
        pnode = int(r.get("node", 0))
        vnode = r.get("vnode")
        vkey = int(vnode) if vnode is not None else pnode
        nodes_seen.add(pnode)
        if vnode is not None:
            vnodes_seen.add(int(vnode))
        t_ms = float(r["t_ms"])

        for tn in active_tiers:
            if include_lookups:
                for b in r.get(f"lookup_{tn}", []):
                    # Only emit lookup for planned hits (get_*) so aeiou stat does not abort on expected misses
                    if b in r.get(f"get_{tn}", []):
                        for s in range(n_shards):
                            events.append((t_ms, 0, vkey, rid, "lookup", tn, int(b), s))
            for b in r.get(f"get_{tn}", []):
                for s in range(n_shards):
                    events.append((t_ms, 1, vkey, rid, "get", tn, int(b), s))
            for when_ms, blocks in r.get(f"put_{tn}", []):
                for b in blocks:
                    for s in range(n_shards):
                        events.append((float(when_ms), 2, vkey, rid, "put", tn, int(b), s))
            del_t = float(r.get("del_t_ms", t_ms))
            for b in r.get(f"del_{tn}", []):
                for s in range(n_shards):
                    events.append((del_t, 3, vkey, rid, "delete", tn, int(b), s))

    events.sort(key=lambda e: (e[0], e[1], e[2], e[3], e[6], e[7]))
    if max_events is not None and max_events > 0:
        events = events[:max_events]

    # Build namespaces
    namespaces: dict[str, dict] = {}
    for tn in active_tiers:
        ns_name = f"kv_{tn}"
        ns_def: dict = {
            "pattern": "{run_id}_{key}.{ext}",
            "fields": {"run_id": "str", "key": "str", "ext": "str"},
            "size": "as_written",
            "seed": 11 if tn == "local" else 13,
        }
        if tn == "shared" and protocol == "s3":
            ns_def["protocol"] = "s3"
        namespaces[ns_name] = ns_def

    # Track live keys so any read/lookup of a key written on another host (single-node mode)
    # is pre-seeded before the timeline starts, and deletes only target live keys.
    live_keys: set[tuple[str, str]] = set()
    preseed_keys: list[tuple[str, str]] = []
    preseed_seen: set[tuple[str, str]] = set()

    # Pass 1: discover any keys read before written in this compiled slice
    sim_live: set[tuple[str, str]] = set()
    for _t, _prio, vkey, _rid, op, tn, b, s in events:
        k = _safe_key(tn, vkey if vnodes_seen else None, vkey, b, s)
        pair = (tn, k)
        if op == "put":
            sim_live.add(pair)
        elif op in ("lookup", "get"):
            if pair not in sim_live and pair not in preseed_seen:
                preseed_seen.add(pair)
                preseed_keys.append(pair)
                sim_live.add(pair)
        elif op == "delete":
            sim_live.discard(pair)

    body_pre: list[dict] = []
    tl_body: list[dict] = []
    sym_idx = 0

    def next_sym(prefix: str) -> str:
        nonlocal sym_idx
        sym_idx += 1
        return f"{prefix}{sym_idx}"

    def bind_obj(ns_name: str, key: str, ext: str) -> tuple[str, dict]:
        var = next_sym("f")
        node_ast = {
            "let": {
                "name": var,
                "value": {
                    "object": {
                        "namespace": ns_name,
                        "fields": {"run_id": run_id, "key": key, "ext": ext},
                    }
                },
            }
        }
        return var, node_ast

    # Pre-seed missing cross-host keys before timeline begins (untimed)
    for tn, k in preseed_keys:
        ns_name = f"kv_{tn}"
        var, bind_node = bind_obj(ns_name, k, "data")
        body_pre.extend([
            bind_node,
            {"open": {"file": {"ref": var}, "flags": ["WRONLY", "CREAT", "TRUNC"]}},
            {"write": {"file": {"ref": var}, "len": obj_bytes}},
            {"close": {"file": {"ref": var}}},
        ])
        live_keys.add((tn, k))

    # Pass 2: emit timeline operations
    counts = {"put": 0, "get": 0, "lookup": 0, "delete": 0}
    prev_t_ms = events[0][0] if events else 0.0

    for t_ms, _prio, vkey, _rid, op, tn, b, s in events:
        k = _safe_key(tn, vkey if vnodes_seen else None, vkey, b, s)
        pair = (tn, k)
        ns_name = f"kv_{tn}"

        dt_ms = max(0.0, (t_ms - prev_t_ms) / speed)
        prev_t_ms = t_ms
        dt_ns = int(round(dt_ms * 1_000_000))
        if dt_ns > 0:
            tl_body.append({"compute": {"ns": dt_ns}})

        if op == "put":
            if write_style == "staged":
                vtmp, btmp = bind_obj(ns_name, k, "tmp")
                vfin, bfin = bind_obj(ns_name, k, "data")
                tl_body.append(btmp)
                tl_body.append(bfin)
                tl_body.append({
                    "group": {
                        "name": next_sym("g_store_"),
                        "measure": "store",
                        "body": [
                            {"open": {"file": {"ref": vtmp}, "flags": ["WRONLY", "CREAT", "TRUNC"]}},
                            {"write": {"file": {"ref": vtmp}, "len": obj_bytes}},
                            {"close": {"file": {"ref": vtmp}}},
                            {"rename": {"from": {"ref": vtmp}, "to": {"ref": vfin}}},
                        ],
                    }
                })
            else:
                vfin, bfin = bind_obj(ns_name, k, "data")
                tl_body.append(bfin)
                tl_body.append({
                    "group": {
                        "name": next_sym("g_store_"),
                        "measure": "store",
                        "body": [
                            {"open": {"file": {"ref": vfin}, "flags": ["WRONLY", "CREAT", "TRUNC"]}},
                            {"write": {"file": {"ref": vfin}, "len": obj_bytes}},
                            {"close": {"file": {"ref": vfin}}},
                        ],
                    }
                })
            live_keys.add(pair)
            counts["put"] += 1

        elif op == "lookup":
            if pair not in live_keys:
                continue
            vfin, bfin = bind_obj(ns_name, k, "data")
            tl_body.append(bfin)
            tl_body.append({
                "group": {
                    "name": next_sym("g_lookup_"),
                    "measure": "lookup",
                    "body": [{"stat": {"file": {"ref": vfin}}}],
                }
            })
            counts["lookup"] += 1

        elif op == "get":
            if pair not in live_keys:
                continue
            vfin, bfin = bind_obj(ns_name, k, "data")
            tl_body.append(bfin)
            tl_body.append({
                "group": {
                    "name": next_sym("g_load_"),
                    "measure": "load",
                    "body": [
                        {"open": {"file": {"ref": vfin}, "flags": ["RDONLY"]}},
                        {"read": {"file": {"ref": vfin}, "len": obj_bytes}},
                        {"close": {"file": {"ref": vfin}}},
                    ],
                }
            })
            counts["get"] += 1

        elif op == "delete":
            if pair not in live_keys:
                continue
            vfin, bfin = bind_obj(ns_name, k, "data")
            tl_body.append(bfin)
            tl_body.append({
                "group": {
                    "name": next_sym("g_del_"),
                    "measure": "delete",
                    "body": [{"unlink": {"file": {"ref": vfin}}}],
                }
            })
            live_keys.discard(pair)
            counts["delete"] += 1

    actor_body = body_pre + [{"timeline": {"name": "kv_tl", "body": tl_body}}]
    ast_doc = {
        "ast": "0.36",
        "name": f"kvbench_{run_id}",
        "namespaces": namespaces,
        "actors": {
            "client": {
                "count": 1,
                "body": actor_body,
            }
        },
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(ast_doc, indent=2) + "\n")

    manifest = {
        "ast_path": str(out_path),
        "schedule_dir": str(sched_path),
        "run_id": run_id,
        "tiers": active_tiers,
        "namespaces": list(namespaces.keys()),
        "protocol": protocol,
        "write_style": write_style,
        "object_bytes": obj_bytes,
        "shards_per_block": n_shards,
        "speedup": speed,
        "nodes_compiled": sorted(nodes_seen),
        "vnodes_compiled": sorted(vnodes_seen),
        "preseeded_objects": len(preseed_keys),
        "ops": counts,
        "bytes_written": (counts["put"] + len(preseed_keys)) * obj_bytes,
        "bytes_read": counts["get"] * obj_bytes,
        "storage_io_fingerprint": (summary or {}).get("storage_io_fingerprint"),
    }
    meta_path = out_path.with_suffix(".meta.json")
    meta_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def _find_latest_results_dir(prefix: Path) -> Path:
    parent = prefix.parent
    stem = prefix.name + "-"
    matches = sorted(
        (p for p in parent.iterdir() if p.is_dir() and p.name.startswith(stem)),
        key=lambda p: p.stat().st_mtime,
    )
    if not matches:
        raise FileNotFoundError(f"no aeiou results directory matching {prefix}-*")
    return matches[-1]


def _extract_staging_drops(report: dict) -> dict:
    """Extract staging backlog / would-be drop counters from aeiou's report.json."""
    tl = (report.get("result") or {}).get("timeline") or {}
    staging = tl.get("staging") or {}
    total_drops = 0
    by_worker = {}
    if isinstance(staging, dict):
        for name, st in staging.items():
            if isinstance(st, dict):
                drops = int(st.get("would_be_drops", st.get("drops", 0)) or 0)
                total_drops += drops
                by_worker[name] = {
                    "would_be_drops": drops,
                    "peak_bytes": st.get("peak_bytes"),
                    "backlog_peak_writes": st.get("backlog_peak_writes"),
                }
    return {"total_would_be_drops": total_drops, "workers": by_worker}


def _extract_group_stats(report: dict) -> dict:
    tl = (report.get("result") or {}).get("timeline") or {}
    groups = tl.get("groups") or {}
    out = {}
    for gname, gval in groups.items():
        if not isinstance(gval, dict):
            continue
        out[gname] = {
            "count": gval.get("count", 0),
            "p50_ms": _to_ms(gval.get("p50_s") or gval.get("p50")),
            "p95_ms": _to_ms(gval.get("p95_s") or gval.get("p95")),
            "p99_ms": _to_ms(gval.get("p99_s") or gval.get("p99")),
            "max_ms": _to_ms(gval.get("max_s") or gval.get("max")),
            "mean_ms": _to_ms(gval.get("mean_s") or gval.get("mean")),
            "raw": gval,
        }
    return out


def _to_ms(val) -> float | None:
    if val is None:
        return None
    try:
        return round(float(val) * 1000.0, 3)
    except (TypeError, ValueError):
        return None


def run_aeiou(
    ast_path: str | Path,
    out_dir: str | Path,
    results_prefix: str | Path,
    *,
    root_dir: str | Path | None = None,
    endpoints: list[str] | None = None,
    s3_mode: str | None = None,
    object_direct_put: bool = False,
    posix_mode: str | None = None,
    clean_namespaces: bool = True,
    drop_caches: bool = False,
    s3_env: dict[str, str] | None = None,
    aeiou_bin: str | None = None,
    node: int = 0,
    headroom_interval_s: float = 0.5,
    nic_iface: str | None = None,
    nic_line_rate_gbps: float | None = None,
    extra_args: list[str] | None = None,
    timeout_s: float = 600.0,
) -> dict:
    """Execute a compiled AST with aeiou, sampling host headroom and parsing report.json."""
    ast_p = Path(ast_path)
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    res_prefix = Path(results_prefix)
    res_prefix.parent.mkdir(parents=True, exist_ok=True)

    bin_path = find_aeiou_bin(aeiou_bin)
    root_p = Path(root_dir) if root_dir else (out_p / "aeiou_root")
    root_p.mkdir(parents=True, exist_ok=True)

    # Identify POSIX data dirs for fs_separation pre-check
    posix_dirs: list[Path] = []
    has_s3 = False
    for ep in endpoints or []:
        if "=" in ep:
            _k, target = ep.split("=", 1)
            if target.startswith("s3://"):
                has_s3 = True
            else:
                posix_dirs.append(Path(target))
    if not has_s3 and not posix_dirs:
        posix_dirs.append(root_p)

    fs_sep_ok, fs_sep_issues = check_fs_separation(res_prefix.parent, posix_dirs)

    cmd = [
        str(bin_path),
        "run",
        str(ast_p),
        "--replicas", "1",
        "--root", str(root_p),
        "--results", str(res_prefix),
    ]
    for ep in endpoints or []:
        cmd.extend(["--endpoint", ep])
    if clean_namespaces:
        cmd.append("--clean-namespaces")
    if not drop_caches:
        cmd.append("--no-drop-caches")
    if posix_mode:
        cmd.extend(["--posix", posix_mode])
    if s3_mode:
        cmd.extend(["--s3", s3_mode])
    if object_direct_put:
        cmd.append("--object-direct-put")
    if extra_args:
        cmd.extend(extra_args)

    env = os.environ.copy()
    env.pop("AEIOU_CONFIG", None)
    if s3_env:
        env.update(s3_env)

    sampler = headroom_mod.HeadroomSampler(
        node=node,
        interval_s=headroom_interval_s,
        nic_iface=nic_iface,
        nic_line_rate_gbps=nic_line_rate_gbps,
    ).start()

    t0 = time.monotonic()
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    wall_s = time.monotonic() - t0
    hr_summary = sampler.stop()

    report_doc = None
    results_dir = None
    try:
        results_dir = _find_latest_results_dir(res_prefix)
        rep_file = results_dir / "report.json"
        if rep_file.is_file():
            report_doc = json.loads(rep_file.read_text())
    except FileNotFoundError:
        pass

    if proc.returncode != 0 and (report_doc is None or report_doc.get("result") is None):
        verr = ((report_doc or {}).get("verdict") or {}).get("error")
        raise RuntimeError(
            f"aeiou run failed (rc={proc.returncode}, verdict.error={verr}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )

    result_sec = (report_doc or {}).get("result") or {}
    tl_sec = result_sec.get("timeline") or {}
    lag_sec = tl_sec.get("lag") or {}
    by_kind = result_sec.get("by_kind") or {}
    obj_sec = result_sec.get("object") or {}
    staging = _extract_staging_drops(report_doc or {})
    groups = _extract_group_stats(report_doc or {})

    # Extract dispatch lateness from aeiou timeline lag if available
    lag_p95_ms = _to_ms(lag_sec.get("p95_s") or lag_sec.get("p95")) or 0.0
    lag_max_ms = _to_ms(lag_sec.get("max_s") or lag_sec.get("max")) or 0.0
    hr_summary["dispatch_late_p95_ms"] = lag_p95_ms
    hr_path = out_p / f"headroom_node{node}.json"
    hr_path.write_text(json.dumps(hr_summary, indent=2) + "\n")

    elapsed_s = float(result_sec.get("elapsed_s") or wall_s or 1e-9)
    bytes_read = int(result_sec.get("bytes_read") or 0)
    bytes_written = int(result_sec.get("bytes_written") or 0)

    telemetry = {
        "executor": "aeiou",
        "aeiou_bin": str(bin_path),
        "ast_path": str(ast_p),
        "results_dir": str(results_dir) if results_dir else None,
        "returncode": proc.returncode,
        "wall_s": round(wall_s, 4),
        "elapsed_s": round(elapsed_s, 4),
        "fs_separation_ok": fs_sep_ok,
        "fs_separation_issues": fs_sep_issues,
        "object_direct_put": (report_doc or {}).get("object_direct_put"),
        "object_copy_objects": (report_doc or {}).get("object_copy_objects"),
        "object_retries": int(obj_sec.get("retries", 0) or 0),
        "object_retries_by_cause": obj_sec.get("retries_by_cause") or {},
        "by_kind": by_kind,
        "bytes_read": bytes_read,
        "bytes_written": bytes_written,
        "read_gbps": round(bytes_read / 1e9 / max(elapsed_s, 1e-9), 4),
        "write_gbps": round(bytes_written / 1e9 / max(elapsed_s, 1e-9), 4),
        "groups": groups,
        "timeline_lag": {
            "lanes": lag_sec.get("lanes"),
            "p95_ms": lag_p95_ms,
            "max_ms": lag_max_ms,
        },
        "staging": staging,
        "aeiou_verdict": (report_doc or {}).get("verdict"),
        "warnings": result_sec.get("warnings") or [],
        "headroom_path": str(hr_path),
        "headroom": hr_summary,
    }

    tel_path = out_p / "aeiou_telemetry.json"
    tel_path.write_text(json.dumps(telemetry, indent=2) + "\n")
    return telemetry


def run_ceiling(
    out_dir: str | Path,
    results_prefix: str | Path,
    *,
    endpoint: str,
    protocol: str = "posix",
    object_bytes: int = 1048576,
    count: int = 16,
    width: int = 4,
    s3_mode: str = "async",
    posix_mode: str | None = None,
    s3_env: dict[str, str] | None = None,
    aeiou_bin: str | None = None,
    root_dir: str | Path | None = None,
) -> dict:
    """Pre-run per-client headroom/bandwidth ceiling check using aeiou."""
    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    ns_def: dict = {
        "pattern": "ceiling_obj_{k}.data",
        "fields": {"k": "int"},
        "size": "as_written",
        "seed": 99,
    }
    if protocol == "s3":
        ns_def["protocol"] = "s3"

    # Build a compact parallel write+read ceiling AST (bound-once compliant)
    per_lane = max(1, count // max(1, width))
    lane_body = [
        {
            "loop": {
                "index": "i",
                "to": per_lane,
                "body": [
                    {
                        "let": {
                            "name": "f",
                            "value": {
                                "object": {
                                    "namespace": "ceil",
                                    "fields": {"k": {"add": [{"mul": [{"index": "w"}, per_lane]}, {"index": "i"}]}},
                                }
                            },
                        }
                    },
                    {"open": {"file": {"ref": "f"}, "flags": ["WRONLY", "CREAT", "TRUNC"]}},
                    {"write": {"file": {"ref": "f"}, "len": object_bytes}},
                    {"close": {"file": {"ref": "f"}}},
                    {"open": {"file": {"ref": "f"}, "flags": ["RDONLY"]}},
                    {"read": {"file": {"ref": "f"}, "len": object_bytes}},
                    {"close": {"file": {"ref": "f"}}},
                    {"unlink": {"file": {"ref": "f"}}},
                ],
            }
        }
    ]
    ast_doc = {
        "ast": "0.36",
        "name": "kvbench_ceiling",
        "namespaces": {"ceil": ns_def},
        "actors": {
            "client": {
                "count": 1,
                "body": [{"parallel": {"index": "w", "width": width, "body": lane_body}}],
            }
        },
    }
    ast_path = out_p / "ceiling.ast.json"
    ast_path.write_text(json.dumps(ast_doc, indent=2) + "\n")

    tel = run_aeiou(
        ast_path,
        out_p,
        results_prefix,
        root_dir=root_dir,
        endpoints=[f"ceil={endpoint}"],
        s3_mode=s3_mode if protocol == "s3" else None,
        object_direct_put=(protocol == "s3"),
        posix_mode=posix_mode if protocol == "posix" else None,
        clean_namespaces=True,
        s3_env=s3_env,
        aeiou_bin=aeiou_bin,
        headroom_interval_s=0.25,
    )
    hr_eval = headroom_mod.evaluate_headroom(tel["headroom"])
    summary = {
        "mode": "ceiling",
        "protocol": protocol,
        "endpoint": endpoint,
        "object_bytes": object_bytes,
        "objects": width * per_lane,
        "width": width,
        "elapsed_s": tel["elapsed_s"],
        "read_gbps": tel["read_gbps"],
        "write_gbps": tel["write_gbps"],
        "bytes_read": tel["bytes_read"],
        "bytes_written": tel["bytes_written"],
        "headroom_passed": hr_eval["passed"],
        "headroom_tripped": hr_eval["tripped"],
        "telemetry_path": str(out_p / "aeiou_telemetry.json"),
    }
    (out_p / "ceiling.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compile and execute kvbench schedules via aeiou")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compile", help="Compile a kvbench schedule into an aeiou 0.36 AST")
    c.add_argument("--schedule", required=True, help="Schedule directory containing node*.jsonl")
    c.add_argument("--out", required=True, help="Output AST JSON path")
    c.add_argument("--node", type=int, default=None, help="Compile only node<N>.jsonl (default: all nodes)")
    c.add_argument("--tier", default="auto", choices=["auto", "local", "shared", "both"])
    c.add_argument("--protocol", default="posix", choices=["posix", "s3"])
    c.add_argument("--run-id", default="kvbench")
    c.add_argument("--speedup", type=float, default=1.0)
    c.add_argument("--object-bytes", type=int, default=None)
    c.add_argument("--max-events", type=int, default=None)
    c.add_argument("--no-lookups", action="store_true")
    c.add_argument("--write-style", default="native", choices=["native", "staged"])
    c.add_argument("--shards-per-block", type=int, default=None)

    r = sub.add_parser("run", help="Run a compiled AST with aeiou and collect headroom + telemetry")
    r.add_argument("--ast", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--results-prefix", required=True)
    r.add_argument("--root", default=None)
    r.add_argument("--endpoint", action="append", default=[])
    r.add_argument("--s3", dest="s3_mode", default=None, choices=["async", "blocking", "rdma"])
    r.add_argument("--object-direct-put", action="store_true")
    r.add_argument("--posix", dest="posix_mode", default=None)
    r.add_argument("--no-clean", action="store_true")
    r.add_argument("--drop-caches", action="store_true")
    r.add_argument("--aeiou-bin", default=None)
    r.add_argument("--node", type=int, default=0)

    k = sub.add_parser("ceiling", help="Run a pre-run per-client bandwidth/headroom ceiling check")
    k.add_argument("--out", required=True)
    k.add_argument("--results-prefix", required=True)
    k.add_argument("--endpoint", required=True, help="Target dir (POSIX) or s3://bucket/prefix")
    k.add_argument("--protocol", default="posix", choices=["posix", "s3"])
    k.add_argument("--object-bytes", type=int, default=1048576)
    k.add_argument("--count", type=int, default=16)
    k.add_argument("--width", type=int, default=4)
    k.add_argument("--s3", dest="s3_mode", default="async", choices=["async", "blocking", "rdma"])
    k.add_argument("--posix", dest="posix_mode", default=None)
    k.add_argument("--root", default=None)
    k.add_argument("--aeiou-bin", default=None)

    args = ap.parse_args(argv)
    if args.cmd == "compile":
        m = compile_schedule(
            args.schedule,
            args.out,
            node=args.node,
            tier=args.tier,
            protocol=args.protocol,
            run_id=args.run_id,
            speedup=args.speedup,
            object_bytes=args.object_bytes,
            max_events=args.max_events,
            include_lookups=not args.no_lookups,
            write_style=args.write_style,
            shards_per_block=args.shards_per_block,
        )
        print(json.dumps(m, indent=2))
    elif args.cmd == "run":
        t = run_aeiou(
            args.ast,
            args.out,
            args.results_prefix,
            root_dir=args.root,
            endpoints=args.endpoint,
            s3_mode=args.s3_mode,
            object_direct_put=args.object_direct_put,
            posix_mode=args.posix_mode,
            clean_namespaces=not args.no_clean,
            drop_caches=args.drop_caches,
            aeiou_bin=args.aeiou_bin,
            node=args.node,
        )
        print(json.dumps(t, indent=2))
    elif args.cmd == "ceiling":
        s = run_ceiling(
            args.out,
            args.results_prefix,
            endpoint=args.endpoint,
            protocol=args.protocol,
            object_bytes=args.object_bytes,
            count=args.count,
            width=args.width,
            s3_mode=args.s3_mode,
            posix_mode=args.posix_mode,
            root_dir=args.root,
            aeiou_bin=args.aeiou_bin,
        )
        print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
