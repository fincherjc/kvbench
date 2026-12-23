#!/usr/bin/env python3
"""Compile kvbench schedules (node*.jsonl + summary.json) into aeiou timeline plans.

A plan is <name>.ast.json (an aeiou 0.9 abstract) plus <name>.plan.json (what kvbench needs to
score it: every turn's hydration group, the planned op order, object counts and bytes).

Lanes (open loop)
  read lanes               at each turn: lookups (stat/HEAD), then GETs of the planned hits, all
                           inside one measured group "h<rid>" so aeiou reports that turn's
                           hydration time D. Sessions are sharded over --read-lanes lanes
                           (default 4) by crc32(session id) % read_lanes, so reads of sessions on
                           different shards overlap. The shard depends only on the session id.
  write lane               PUTs at their scheduled times, on their own lane so a slow write
                           never delays a read. All sessions share this lane.
  delete lane              capacity evictions (unlink) at del_t_ms

  Writes stay on one lane. One lane per session for reads and writes made many lanes touch the
  same objects, and on S3 host lateness p99 rose past aeiou's 10 ms validity limit (12-21 ms).
  Measured on the MinIO test: sharding reads and writes per session gives p99 3-8 ms at 3-8
  shards; sharding only reads keeps p99 at about 12 us even with one read lane per session.

Objects
  one object = one chunk of one TP rank; a block = objects_per_block_per_rank x tp objects
  local tier  key v<vnode>_b<block>_s<shard> (private per virtual node, colocated vnodes never collide)
  shared tier key b<block>_s<shard>
  native writes: open(final) write close = one PUT on S3.  staged: .tmp + rename (LMCache style),
  which needs --object-direct-put on S3 to stay one PUT.

Answers
  The timeline runs with order "run". Without it, a GET whose open finds no object still runs its
  read on the failed handle and aeiou stops with EBADF, so order "run" is required for schedules
  with misses. A seed object is written and checked before the lanes start (works around an aeiou
  0.9 bug: an ENOENT answer before the order log exists fails the run).

Misses
  A planned GET whose open finds no object is never read, so M4 = planned GETs (plan ops.get)
  minus reads aeiou completed (report by_kind.read). Per-turn hydration is the measured group h<rid>.

  plan.py compile --schedule DIR --out plan/NAME [--node N] [--protocol posix|s3] ...
  plan.py cleanup --schedule DIR --out plan/NAME-clean      (unlink every object the schedule names)
  plan.py prepopulate --schedule DIR --out plan/NAME-pre    (write every object a read will fetch)
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import prefill  # noqa: E402
import zlib

PLAN_VERSION = 1
AST_VERSION = "0.36"
SEED_KEY = "kvbenchseed"
BOOT_NS = 50_000_000          # gap so the order log exists before the lanes start
TIERS = ("local", "shared")
STORE_LANES = 1              # one write worker lane: writes stay serialized, as on the single write lane before
DIR_SHARDING = ("none", "hex2")


# ---------------------------------------------------------------- schedule input
def load_schedule(schedule_dir, node=None):
    d = Path(schedule_dir)
    files = [d / f"node{node}.jsonl"] if node is not None else sorted(Path(p) for p in glob.glob(str(d / "node*.jsonl")))
    meta, recs = None, []
    for fp in files:
        with open(fp) as f:
            m = json.loads(f.readline())["meta"]
            meta = meta or m
            recs += [json.loads(l) for l in f if l.strip()]
    if meta is None:
        raise SystemExit(f"no schedule in {d}")
    summary = json.loads((d / "summary.json").read_text()) if (d / "summary.json").is_file() else {}
    recs.sort(key=lambda r: (r["t_ms"], r["rid"]))
    return meta, recs, summary


def tiers_of(meta):
    t = meta.get("tiers", "shared")
    return ["local", "shared"] if t == "both" else [t]


def shards_per_block(meta):
    return int(meta["objects_per_block_per_rank"]) * int(meta["tp"])


def obj_key(tier, rec, block, shard):
    if tier == "local":
        return f"v{rec['vnode']}_b{block}_s{shard}" if "vnode" in rec else f"n{rec.get('node', 0)}_b{block}_s{shard}"
    return f"b{block}_s{shard}"


# ---------------------------------------------------------------- AST helpers
def _ref(n):
    return {"ref": n}


class Names:
    def __init__(self):
        self.n = 0

    def __call__(self, p="f"):
        self.n += 1
        return f"{p}{self.n}"


def hex2_prefix(key):
    """Deterministic 2-level directory prefix of an object key: the first two hex digits of sha256(key)."""
    h = hashlib.sha256(str(key).encode()).hexdigest()
    return h[0], h[1]


def _bind(names, ns, run_id, key, ext="data", shard_dirs=None):
    var = names()
    fields = {"run_id": run_id, "key": key, "ext": ext}
    stmts = []
    if shard_dirs is not None:
        # --dir-sharding hex2: <tier>/<h0>/<h1>/<run_id>_<key>.<ext>. aeiou never creates parent
        # directories on open, so the two directory levels are made with mkdir through helper
        # namespaces that share the tier's root (<tier>/{h0} and <tier>/{h0}/{h1}); EEXIST is fine
        # (another object, lane, turn or client made it first). mkdir sends nothing on S3.
        h0, h1 = hex2_prefix(key)
        fields.update(h0=h0, h1=h1)
        base, proto = shard_dirs[ns]
        for level, vals in ((1, {"h0": h0}), (2, {"h0": h0, "h1": h1})):
            dv = names("d")
            stmts.append({"let": {"name": dv, "value": {"object": {"namespace": f"{base}_d{level}", "fields": vals}}}})
            stmts.append({"mkdir": {"dir": {"ref": dv}, "expect": ["EEXIST"]}})
    return var, stmts + [{"let": {"name": var, "value": {"object": {"namespace": ns, "fields": fields}}}}]


def _write(var, nbytes):
    return [{"open": {"file": _ref(var), "flags": ["WRONLY", "CREAT", "TRUNC"]}},
            {"write": {"file": _ref(var), "len": nbytes}},
            {"close": {"file": _ref(var)}}]


def _read(var, nbytes, missing_ok):
    exp = {"expect": ["ENOENT"]} if missing_ok else {}
    return [{"open": {"file": _ref(var), "flags": ["RDONLY"], **exp}},
            {"read": {"file": _ref(var), "len": nbytes}},
            {"close": {"file": _ref(var)}}]


# ---------------------------------------------------------------- turn model
def turn_info(rec, tiers, curve, meta):
    deep = sum(len(rec.get(f"get_{t}", [])) for t in tiers) * meta["block_tokens"]
    isl = rec["isl"]
    recompute_tokens = rec.get("recompute", 0)
    cached = isl - recompute_tokens            # prefix found in HBM, DRAM or a storage tier
    if curve is not None and deep > 0:
        rec_s = curve.recompute_s(max(cached - deep, 0), cached)
    elif deep > 0:
        rec_s = deep / float(meta.get("prefill_tps") or 20000.0)
    else:
        rec_s = None
    return {"rid": rec["rid"], "sid": rec["sid"], "t_ms": rec["t_ms"], "warm": bool(rec.get("warm", True)),
            "isl": isl, "deep_tokens": deep, "recompute_tokens": recompute_tokens,
            "hit_local": rec.get("hit_local", 0), "hit_shared": rec.get("hit_shared", 0),
            "recompute_s": rec_s}


def _resolve_curve(meta, path=None):
    try:
        return prefill.resolve(meta["model"], meta["gpu"], meta["tp"], None, path)
    except (SystemExit, KeyError, ValueError):
        return None


def _submit_stores(body) -> int:
    """Wrap the body of every store group (measure store_<tier>) in a submit to the `store` workers."""
    n = 0
    for st in body:
        k = next(iter(st))
        if k == "group" and str(st[k].get("measure", "")).startswith("store_"):
            st[k]["body"] = [{"submit": {"workers": "store", "body": st[k]["body"]}}]
            n += 1
        elif k == "group":
            n += _submit_stores(st[k]["body"])
        elif k == "parallel":
            n += _submit_stores(st[k]["body"])
        elif k == "cond":
            n += _submit_stores(st[k].get("then", []))
            n += _submit_stores(st[k].get("else", []))
    return n


def _max_store_writes(body) -> int:
    best = 0
    for st in body:
        k = next(iter(st))
        if k == "group" and str(st[k].get("measure", "")).startswith("store_"):
            best = max(best, json.dumps(st[k]["body"]).count('"write"'))
        elif k in ("group", "parallel"):
            best = max(best, _max_store_writes(st[k]["body"]))
        elif k == "cond":
            best = max(best, _max_store_writes(st[k].get("then", [])), _max_store_writes(st[k].get("else", [])))
    return best


def _rename_bindings(o, prefix: str, indices: set):
    """Prefix every let/group name, binding ref and lane index so merged node bodies bind unique names (V38)."""
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if k in ("let", "group") and isinstance(v, dict):
                v = dict(v, name=prefix + v["name"])
            if k in ("parallel", "loop") and isinstance(v, dict) and "index" in v:
                v = dict(v, index=prefix + v["index"])
            if k == "ref" and isinstance(v, str):
                v = prefix + v
            if k == "index" and isinstance(v, str) and v in indices:
                v = prefix + v
            out[k] = _rename_bindings(v, prefix, indices)
        return out
    if isinstance(o, list):
        return [_rename_bindings(x, prefix, indices) for x in o]
    return o


def _lane_indices(o, out: set):
    if isinstance(o, dict):
        for k, v in o.items():
            if k in ("parallel", "loop") and isinstance(v, dict) and "index" in v:
                out.add(v["index"])
            _lane_indices(v, out)
    elif isinstance(o, list):
        for x in o:
            _lane_indices(x, out)
    return out


def merge_fleet(plan_prefixes: list, out) -> dict:
    """One aeiou abstract for P physical clients run as aeiou ranks (--ranks P --rank i).

    Client i is actor instance i of a `client` template with count P; aeiou places instance i on
    rank i, and its body is that client's own compiled plan. All ranks run the same abstract, so
    aeiou's coordinator start gate releases them together, and only rank 0 prepares (cleans) the
    namespace roots: no client empties the shared tier under another.
    Writes <out>.ast.json and <out>.fleet.json (each client's plan file).
    """
    out = Path(out)
    asts, plans = [], []
    for p in plan_prefixes:
        p = Path(p)
        pj = p.with_name(p.name + ".plan.json")
        plan = json.loads(pj.read_text())
        asts.append(json.loads((pj.parent / plan["ast"]).read_text()))
        plans.append(str(pj))
    base = asts[0]
    for a in asts[1:]:
        if a["namespaces"] != base["namespaces"]:
            raise SystemExit("fleet plans declare different namespaces")
    idx = set()
    for a in asts:
        _lane_indices(a, idx)
    body = []
    for i, a in enumerate(asts):
        b = _rename_bindings(a["actors"]["client"]["body"], f"n{i}_", idx)
        body.append({"cond": {"if": {"eq": [{"actor": "id"}, i]}, "then": b}})
    fleet = dict(base, actors={"client": {"count": len(asts), "body": body}})
    out.parent.mkdir(parents=True, exist_ok=True)
    ast_path = out.with_name(out.name + ".ast.json")
    ast_path.write_text(json.dumps(fleet, separators=(",", ":")) + "\n")
    info = {"ast": ast_path.name, "clients": len(asts), "plans": plans}
    out.with_name(out.name + ".fleet.json").write_text(json.dumps(info, indent=1) + "\n")
    return info


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def schedule_sha256(schedule_dir) -> str | None:
    """Same definition as schedule.schedule_sha256: node<N>.jsonl files in numeric node order."""
    d = Path(schedule_dir)
    files = sorted(d.glob("node*.jsonl"), key=lambda p: int(p.stem[4:]) if p.stem[4:].isdigit() else 0)
    if not files:
        return None
    h = hashlib.sha256()
    for f in files:
        data = f.read_bytes()
        h.update(f"{f.name}\0{len(data)}\0".encode())
        h.update(data)
    return h.hexdigest()


def plan_audit(schedule_dir, meta, summary) -> dict:
    """Hashes that tie a plan to its inputs: trace (when the schedule recorded it), the schedule's
    node files, its summary.json, and the storage I/O fingerprint."""
    d = Path(schedule_dir)
    audit = summary.get("audit") if isinstance(summary.get("audit"), dict) else {}
    return {
        "trace_sha256": meta.get("trace_sha256") or audit.get("trace_sha256"),
        # the schedule's own hash when recorded (every client gets the same summary.json, while
        # lib.sh gives each client only its own node file); else hash the node files present here
        "schedule_sha256": audit.get("schedule_sha256") or schedule_sha256(d),
        "summary_sha256": sha256_file(d / "summary.json") if (d / "summary.json").is_file() else None,
        "storage_io_fingerprint": (summary.get("storage_io_fingerprint") or {}).get("sha256"),
    }


# ---------------------------------------------------------------- compile
def compile_schedule(schedule_dir, out, *, node=None, tier="auto", protocol="posix", run_id="kvbench",
                     speedup=1.0, object_bytes=None, read_lanes=4, read_only=False, lookups=True, write_style="native",
                     shards=None, mode="replay", prefill_path=None, duration_s=None, max_events=None,
                     staging_bytes=None, store_lanes=STORE_LANES, dir_sharding="none"):
    """Compile a schedule into <out>.ast.json + <out>.plan.json. mode: replay | cleanup | prepopulate."""
    out = Path(out)
    meta, recs, summary = load_schedule(schedule_dir, node)
    active = tiers_of(meta) if tier == "auto" else (["local", "shared"] if tier == "both" else [tier])
    active = [t for t in active if t in tiers_of(meta)]
    if not active:
        raise SystemExit(f"schedule has tiers {tiers_of(meta)}; --tier {tier} is not one of them")
    if dir_sharding not in DIR_SHARDING:
        raise SystemExit(f"--dir-sharding must be one of {DIR_SHARDING}")
    store_lanes = max(1, int(store_lanes or STORE_LANES))
    obj_bytes = int(object_bytes or meta["object_bytes"])
    nsh = int(shards or shards_per_block(meta))
    read_lanes = max(1, int(read_lanes or 1))
    speed = max(float(speedup), 1e-9)
    curve = _resolve_curve(meta, prefill_path)
    names = Names()
    ns_of = {t: f"kv_{t}" for t in active}

    namespaces = {}
    sd = None
    for t in active:
        # tier directory keeps the two POSIX namespaces on distinct roots (local NVMe vs shared NFS)
        ns = {"pattern": t + "/{run_id}_{key}.{ext}", "fields": {"run_id": "str", "key": "str", "ext": "str"},
              "size": "as_written", "seed": 11 if t == "local" else 13}
        if dir_sharding == "hex2":
            ns["pattern"] = t + "/{h0}/{h1}/{run_id}_{key}.{ext}"
            ns["fields"].update(h0="str", h1="str")
        if t == "shared" and protocol == "s3":
            ns["protocol"] = "s3"
        namespaces[ns_of[t]] = ns
        if dir_sharding == "hex2":
            # helper namespaces naming the shard directories, for mkdir; same root as the tier, so
            # aeiou places them where the tier's --endpoint points (roots are shared)
            for level, pat, fields in ((1, t + "/{h0}", {"h0": "str"}), (2, t + "/{h0}/{h1}", {"h0": "str", "h1": "str"})):
                d = {"pattern": pat, "fields": fields, "size": "as_written", "seed": ns["seed"]}
                if "protocol" in ns:
                    d["protocol"] = ns["protocol"]
                namespaces[f"{ns_of[t]}_d{level}"] = d
            sd = sd or {}
            sd[ns_of[t]] = (ns_of[t], ns.get("protocol", "posix"))

    def shard(sid, r, write=False):
        return zlib.crc32(str(sid).encode()) % read_lanes
    lanes: dict[tuple, list] = {}          # lane key -> [(time_ms, seq, [statements], tag)]
    seq = 0
    turns = {}
    ops = {"put": 0, "get": 0, "lookup": 0, "delete": 0}

    def add(lane, t_ms, stmts, tag):
        nonlocal seq
        seq += 1
        lanes.setdefault(lane, []).append((float(t_ms), seq, stmts, tag))

    limit_ms = duration_s * 1000 * speed if duration_s else None
    full = max_events is None or max_events <= 0

    def room(n):
        return full or sum(ops.values()) + n <= max_events

    if mode == "replay":
        for r in recs:
            if limit_ms is not None and r["t_ms"] > limit_ms:
                continue
            if not full and not room(1):
                break
            sid = r["sid"]
            reads = []
            read_tags = []
            for t in active:
                gets = set(r.get(f"get_{t}", []))
                if lookups:
                    for b in r.get(f"lookup_{t}", []):
                        for s in range(nsh):
                            var, bnd = _bind(names, ns_of[t], run_id, obj_key(t, r, b, s), shard_dirs=sd)
                            reads += [*bnd, {"stat": {"file": _ref(var), "expect": ["ENOENT"]}}]
                            read_tags.append({"rid": r["rid"], "tier": t, "op": "lookup", "planned": b in gets})
                            ops["lookup"] += 1
                for b in r.get(f"get_{t}", []):
                    for s in range(nsh):
                        var, bnd = _bind(names, ns_of[t], run_id, obj_key(t, r, b, s), shard_dirs=sd)
                        reads += [*bnd, *_read(var, obj_bytes, True)]
                        read_tags += [{"rid": r["rid"], "tier": t, "op": "get", "planned": True}] * 3
                        ops["get"] += 1
            if reads:
                info = turn_info(r, active, curve, meta)
                info["tiers"] = sorted({t for t in active if r.get(f"get_{t}") or r.get(f"lookup_{t}")})
                info["planned_gets"] = sum(len(r.get(f"get_{t}", [])) for t in active) * nsh
                info["read_shard"] = shard(sid, r)
                turns[r["rid"]] = info
                g = f"h{r['rid']}"
                add(("r", shard(sid, r)), r["t_ms"], [{"group": {"name": g, "measure": g, "body": reads}}],
                    [{"rid": r["rid"], "tier": None, "op": "group"}] + read_tags)
            if read_only:
                continue
            for t in active:
                for when, blocks in r.get(f"put_{t}", []):
                    if limit_ms is not None and float(when) > limit_ms:
                        continue
                    st, tags = [], []
                    for b in blocks:
                        for s in range(nsh):
                            k = obj_key(t, r, b, s)
                            if write_style == "staged":
                                vt, bt = _bind(names, ns_of[t], run_id, k, "tmp", shard_dirs=sd)
                                vf, bf = _bind(names, ns_of[t], run_id, k, "data", shard_dirs=sd)
                                st += [*bt, *bf, *_write(vt, obj_bytes), {"rename": {"from": _ref(vt), "to": _ref(vf)}}]
                                tags += [None] * 4
                            else:
                                vf, bf = _bind(names, ns_of[t], run_id, k, "data", shard_dirs=sd)
                                st += [*bf, *_write(vf, obj_bytes)]
                                tags += [None] * 3
                            ops["put"] += 1
                    if st:
                        add(("w",), float(when), [{"group": {"name": names("store"), "measure": f"store_{t}",
                                                                "body": st}}], tags)
                if r.get(f"del_{t}"):
                    st, tags = [], []
                    for b in r[f"del_{t}"]:
                        for s in range(nsh):
                            var, bnd = _bind(names, ns_of[t], run_id, obj_key(t, r, b, s), shard_dirs=sd)
                            st += [*bnd, {"unlink": {"file": _ref(var), "expect": ["ENOENT"]}}]
                            tags += [None]
                            ops["delete"] += 1
                    add(("d",), float(r.get("del_t_ms", r["t_ms"])), st, tags)
    else:
        # cleanup / prepopulate: untimed, one lane, objects named by the schedule
        keys = {t: {} for t in active}
        for r in recs:
            for t in active:
                blocks = list(r.get(f"get_{t}", []))
                if mode == "cleanup":
                    blocks += [b for _, bs in r.get(f"put_{t}", []) for b in bs]
                for b in blocks:
                    for s in range(nsh):
                        keys[t][obj_key(t, r, b, s)] = True
        st = []
        for t in active:
            for k in keys[t]:
                var, bnd = _bind(names, ns_of[t], run_id, k, "data", shard_dirs=sd)
                if mode == "cleanup":
                    st += [*bnd, {"unlink": {"file": _ref(var), "expect": ["ENOENT"]}}]
                    ops["delete"] += 1
                else:
                    st += [*bnd, *_write(var, obj_bytes)]
                    ops["put"] += 1
        if st:
            add(("u",), 0.0, st, [None] * sum(1 for x in st if "let" not in x))

    # ---- lanes -> timeline body with per-lane compute gaps, speedup applied
    lane_bodies = []
    lane_ops = []            # per lane, in lane order: list of tags for its ops (lets excluded)
    for lk in sorted(lanes, key=lambda k: ({"r": 0, "w": 1, "d": 2, "u": 3}[k[0]], str(k))):
        body, tags_out, prev = [], [], 0
        for t_ms, _, stmts, tags in sorted(lanes[lk], key=lambda e: (e[0], e[1])):
            t_ns = int(round(max(t_ms, 0.0) * 1_000_000 / speed))
            if t_ns > prev:
                body.append({"compute": {"ns": int(t_ns - prev)}})
            prev = max(prev, t_ns)
            body += stmts
            tags_out += [t for t in tags if not (t and t.get("op") == "group")]
        lane_bodies.append(body)
        lane_ops.append(tags_out)

    seed_ns = ns_of[active[0]]
    sv, sb = _bind(names, seed_ns, run_id, SEED_KEY, shard_dirs=sd)
    boot = [*sb, *_write(sv, 4096)]
    sv2, sb2 = _bind(names, seed_ns, run_id, SEED_KEY, shard_dirs=sd)
    boot += [*sb2, {"stat": {"file": _ref(sv2)}}, {"compute": {"ns": BOOT_NS}}]
    if len(lane_bodies) == 1:
        tl_body = boot + lane_bodies[0]
    elif lane_bodies:
        branches = []
        for i, b in enumerate(lane_bodies):
            branches.append({"cond": {"if": {"eq": [{"index": "ln"}, i]}, "then": b}})
        tl_body = boot + [{"parallel": {"index": "ln", "width": len(lane_bodies), "body": branches}}]
    else:
        tl_body = boot

    timeline = {"name": "kv", "order": "run", "body": tl_body}
    staging = None
    if mode == "replay" and not read_only and ops["put"] > 0:
        # write staging (M3): every store group is submitted to the `store` workers, whose staging
        # holds the bytes of submitted writes until they complete. Past `staging` bytes aeiou records
        # a would-be drop. Default capacity: the node's simulated DRAM KV tier (the host buffer the
        # writes are staged from), at least one object.
        dram_bytes = int(float((meta.get("topology") or {}).get("dram_kv_gib_per_vnode")
                               or meta.get("dram_kv_gib") or 0) * (1 << 30))
        # at least the largest single store submission (plus one object of slack), or that one
        # store alone would be a would-be drop
        staging = (int(staging_bytes) if staging_bytes
                   else max(obj_bytes * (_max_store_writes(tl_body) + 1), dram_bytes))
        n_sub = _submit_stores(tl_body)
        timeline["workers"] = [{"name": "store", "lanes": int(store_lanes), "staging": staging}]
    ast = {"ast": AST_VERSION, "name": f"kvbench_{run_id}", "namespaces": namespaces,
           "actors": {"client": {"count": 1, "body": [{"timeline": timeline}]}}}
    out.parent.mkdir(parents=True, exist_ok=True)
    ast_path = out.with_suffix(".ast.json") if out.suffix != ".json" else out
    ast_path.write_text(json.dumps(ast, separators=(",", ":")) + "\n")

    plan = {
        "plan_version": PLAN_VERSION, "mode": mode, "ast": ast_path.name, "schedule_dir": str(schedule_dir),
        "node": node, "run_id": run_id, "tiers": active, "protocol": protocol, "write_style": write_style,
        "read_only": read_only, "lookups": lookups, "speedup": speed, "object_bytes": obj_bytes,
        "shards_per_block": nsh, "ops": ops, "lanes": len(lane_bodies), "read_lanes": read_lanes,
        "namespaces": {ns_of[t]: t for t in active},
        "turns": [turns[k] for k in sorted(turns)],
        "prefill": curve.info() if curve else {"source": f"linear {meta.get('prefill_tps')} tok/s from the schedule"},
        "meta": {k: meta.get(k) for k in ("model", "gpu", "tp", "tiers", "preset", "mode", "arrival_rate", "nodes",
                                          "hosts", "hbm_kv_gib", "dram_kv_gib", "object_bytes", "trace",
                                          "scored_window_s", "topology")},
        "storage_io_fingerprint": (summary.get("storage_io_fingerprint") or {}).get("sha256"),
        "staging_bytes": staging, "store_lanes": int(store_lanes) if staging else None,
        "dir_sharding": dir_sharding,
        "audit": plan_audit(schedule_dir, meta, summary),
    }
    plan_path = ast_path.with_name(ast_path.name.replace(".ast.json", ".plan.json"))
    plan_path.write_text(json.dumps(plan, separators=(",", ":")) + "\n")
    return plan


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    fl = sub.add_parser("fleet", help="merge per-client plans into one abstract run as aeiou ranks")
    fl.add_argument("--out", required=True, help="fleet prefix: writes PREFIX.ast.json and PREFIX.fleet.json")
    fl.add_argument("plans", nargs="+", help="per-client plan prefixes, in node order")
    for name in ("compile", "cleanup", "prepopulate"):
        c = sub.add_parser(name)
        c.add_argument("--staging-bytes", type=int, default=None,
                       help="write-staging capacity for M3 (default: the node's DRAM KV tier, at least one object)")
        c.add_argument("--schedule", required=True)
        c.add_argument("--out", required=True, help="plan prefix: writes PREFIX.ast.json and PREFIX.plan.json")
        c.add_argument("--node", type=int, default=None, help="only nodeN.jsonl (one physical client host)")
        c.add_argument("--tier", default="auto", choices=["auto", "local", "shared", "both"])
        c.add_argument("--protocol", default="posix", choices=["posix", "s3"], help="protocol of the shared tier")
        c.add_argument("--run-id", default="kvbench")
        c.add_argument("--speedup", type=float, default=1.0)
        c.add_argument("--object-bytes", type=int, default=None)
        c.add_argument("--shards-per-block", type=int, default=None)
        c.add_argument("--read-lanes", type=int, default=4, help="concurrent read lanes; sessions sharded by crc32(session) %% N (default 4)")
        c.add_argument("--read-only", action="store_true")
        c.add_argument("--no-lookups", action="store_true")
        c.add_argument("--write-style", default="native", choices=["native", "staged"])
        c.add_argument("--store-lanes", type=int, default=STORE_LANES,
                       help=f"write worker lanes per client (default {STORE_LANES}); sensitivity knob, keep 1 for scored runs")
        c.add_argument("--dir-sharding", default="none", choices=list(DIR_SHARDING),
                       help="object layout: none (flat, default) or hex2 (2-level <h0>/<h1> subdirectories from sha256(key))")
        c.add_argument("--prefill", default=None, help="prefill curve JSON for M1 recompute times")
        c.add_argument("--max-events", type=int, default=None, help="smoke tests: keep only the first N object ops")
        c.add_argument("--duration", type=float, default=None, help="stop after this many seconds of run time")
    a = ap.parse_args(argv)
    if a.cmd == "fleet":
        print(json.dumps(merge_fleet(a.plans, a.out), indent=1))
        return 0
    p = compile_schedule(a.schedule, a.out, node=a.node, tier=a.tier, protocol=a.protocol, run_id=a.run_id,
                         speedup=a.speedup, object_bytes=a.object_bytes, read_only=a.read_only,
                         lookups=not a.no_lookups, write_style=a.write_style, shards=a.shards_per_block, read_lanes=a.read_lanes,
                         mode="replay" if a.cmd == "compile" else a.cmd, prefill_path=a.prefill, max_events=a.max_events,
                         duration_s=a.duration, staging_bytes=a.staging_bytes, store_lanes=a.store_lanes,
                         dir_sharding=a.dir_sharding)
    print(json.dumps({k: p[k] for k in ("mode", "ast", "tiers", "ops", "lanes", "shards_per_block",
                                       "storage_io_fingerprint")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
