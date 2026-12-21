#!/usr/bin/env python3
"""Replay one client node's schedule against storage. One process per TP rank; each rank moves its
shard of every chunk. A turn's hydration time = its slowest rank (computed by analyze.py).

Tiers: the schedule says which deep tiers exist (meta.tiers = local | shared | both). Give a target
(targets/<name>.env) for each: --local-target local-nvme, --shared-target s3-rdma. Each tier gets
its own backend, its own in-flight caps and its own write queue, so a slow tier cannot hide behind
a fast one.

Per turn, in order: local lookups (stat), then shared lookups (HEAD) for what local lacks, then all
GETs from both tiers at once. PUTs go to each tier's queue at their scheduled time (after prefill);
DELETEs (capacity evictions) at turn start.

Modes
  replay       timed, as above
  prepopulate  write every object a tier will be read from (untimed), for read-only runs
  ceiling      untimed GET loop over prepopulated objects of one tier at fixed concurrency
  cleanup      delete every object of one tier the schedule references
(untimed modes act on --tier, default shared)

Per rank it writes <tag>_req.csv (one row per turn with deep-tier reads), <tag>_put.csv (one row
per write/delete batch), <tag>_obj.csv (one row per object op, --log-objects) and <tag>_stats.json.

Load-generator rules (so the client never becomes the bottleneck or flatters storage):
  - all of a turn's objects are issued at once; only the per-rank, per-tier in-flight cap limits them
  - writes never block reads; if a tier's write queue exceeds --put-backlog-gib or --put-backlog-s the
    batch is DROPPED (as a real connector would) and counted; it is never replayed later
  - client CPU seconds are recorded so CPU-per-GB can be compared across targets
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import targets
from backends import make_backend
from models import object_key

LATE_S = 0.05
_BUF = 1 << 20
TIERS = ("local", "shared")


def load_schedule(path):
    with open(path) as f:
        meta = json.loads(f.readline())["meta"]
        return meta, [json.loads(l) for l in f if l.strip()]


def tiers_of(meta):
    t = meta.get("tiers", "shared")
    return ["local", "shared"] if t == "both" else [t]


async def bounded(items, limit, fn):
    sem = asyncio.Semaphore(max(1, limit))

    async def one(x):
        async with sem:
            return await fn(x)
    return await asyncio.gather(*(one(x) for x in items))


class Tier:
    """One deep tier as seen by one rank: backend, caps, write queue, key naming."""

    def __init__(self, a, name, meta, rank, cfg):
        self.name, self.rank, self.meta = name, rank, meta
        self.get_inflight = a.local_get_inflight if name == "local" else a.get_inflight
        self.put_inflight = a.local_put_inflight if name == "local" else a.put_inflight
        self.be = make_backend(cfg, meta["object_bytes"], self.get_inflight, self.put_inflight, a.rdma_register)
        self.gsem = asyncio.Semaphore(self.get_inflight)
        self.psem = asyncio.Semaphore(self.put_inflight)
        # local tiers are private to one virtual/physical node: namespace by vnode when present
        # so colocated virtual nodes on the same physical host never collide on local NVMe
        self.run_id = a.run_id
        self.node = a.node
        self.prefix = f"{a.run_id}/n{a.node}" if name == "local" else a.run_id
        self.nobj = meta["objects_per_block_per_rank"]
        self.queued = {"bytes": 0, "items": collections.OrderedDict(), "seq": 0}
        self.dropped = {"batches": 0, "objects": 0, "bytes": 0}
        self.wq = None

    def prefix_for(self, vnode=None):
        if self.name != "local":
            return self.run_id
        if vnode is None:
            return self.prefix
        return f"{self.run_id}/v{vnode}"

    def keys(self, blocks, vnode=None):
        m = self.meta
        pfx = self.prefix_for(vnode)
        return [object_key(pfx, m["model"], m["chunk_tokens"], m["tp"], b, s, self.rank)
                for b in blocks for s in range(self.nobj)]


async def rank_main(a, rank, meta, reqs, cfgs):
    names = [n for n in tiers_of(meta) if n in cfgs]
    caps = sum((a.get_inflight + a.put_inflight) if n == "shared" else (a.local_get_inflight + a.local_put_inflight)
               for n in names)
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=caps + 4))
    T = {n: Tier(a, n, meta, rank, cfgs[n]) for n in names}
    obj_bytes = meta["object_bytes"]
    tag = f"node{a.node}_r{rank}"
    os.makedirs(a.out, exist_ok=True)
    cpu0, wall0 = time.process_time(), time.time()
    stats = {"rank": rank, "node": a.node, "mode": a.mode, "tiers": names}

    def finish():
        stats["cpu_s"] = round(time.process_time() - cpu0, 3)
        stats["wall_s"] = round(time.time() - wall0, 3)
        json.dump(stats, open(os.path.join(a.out, f"{tag}_stats.json"), "w"), indent=1)

    # ---------- untimed modes (one tier) ----------
    def key_set(t, tier, limit_gib, include_puts=False):
        pairs, seen = [], set()
        for r in reqs:
            vn = r.get("vnode") if tier == "local" else None
            for b in r[f"get_{tier}"]:
                item = (vn, b)
                if item not in seen:
                    seen.add(item)
                    pairs.append(item)
        if limit_gib:
            cap = int(limit_gib * 1024 ** 3 // (obj_bytes * t.nobj * meta["tp"]))
            pairs = pairs[:cap]
        if include_puts and not limit_gib:
            for r in reqs:
                vn = r.get("vnode") if tier == "local" else None
                for _, bs in r[f"put_{tier}"]:
                    for b in bs:
                        item = (vn, b)
                        if item not in seen:
                            seen.add(item)
                            pairs.append(item)
        return [k for vn, b in pairs for k in t.keys([b], vnode=vn)]

    if a.mode in ("prepopulate", "cleanup", "ceiling") and a.tier not in tiers_of(meta):
        raise SystemExit(f"schedule has tiers {tiers_of(meta)}; --tier {a.tier} is not one of them")

    if a.mode in ("prepopulate", "cleanup"):
        t = T[a.tier]
        keys = key_set(t, a.tier, a.limit_gib, include_puts=(a.mode == "cleanup"))
        errs = 0

        async def op(k):
            nonlocal errs
            try:
                await (t.be.put(k) if a.mode == "prepopulate" else t.be.delete(k))
            except FileNotFoundError:
                pass
            except Exception as e:
                errs += 1
                if errs <= 3:
                    print(f"[{tag}] {a.mode} {a.tier} error {k}: {e!r}", flush=True)
        t0 = time.time()
        await bounded(keys, t.put_inflight, op)
        dt = max(time.time() - t0, 1e-9)
        gb = len(keys) * obj_bytes / 1e9 if a.mode == "prepopulate" else 0
        print(f"[{tag}] {a.mode} {a.tier}: {len(keys)} objects, {errs} errors, {gb:.2f} GB in {dt:.1f}s "
              f"({gb/dt:.2f} GB/s)", flush=True)
        stats.update(tier=a.tier, objects=len(keys), errors=errs)
        return finish()

    fobj = None
    if a.log_objects or a.mode == "ceiling":
        fobj = open(os.path.join(a.out, f"{tag}_obj.csv"), "w", buffering=_BUF)
        fobj.write("tier,op,rid,start,lat_ms,bytes,status\n")

    async def obj_op(t, kind, k, rid):
        async with t.gsem:
            s = time.time()
            n, st = 0, "ok"
            try:
                if kind == "g":
                    n = await t.be.get(k)
                else:
                    await t.be.head(k)
            except FileNotFoundError:
                st = "404"
            except Exception as ex:
                st = "err:" + type(ex).__name__
            if fobj:
                fobj.write(f"{t.name},{kind},{rid},{s:.6f},{(time.time()-s)*1000:.3f},{n},{st}\n")
            return n, st

    # ---------- ceiling (one tier) ----------
    if a.mode == "ceiling":
        t = T[a.tier]
        keys = key_set(t, a.tier, a.limit_gib)
        if not keys:
            print(f"[{tag}] ceiling: no {a.tier} GET keys in schedule", flush=True)
            return finish()
        t_end = time.time() + (a.duration or 30)
        total = [0, 0]

        async def worker(i):
            j = i
            while time.time() < t_end:
                n, st = await obj_op(t, "g", keys[j % len(keys)], -1)
                total[0] += n
                total[1] += st != "ok"
                j += t.get_inflight
        t0 = time.time()
        await asyncio.gather(*(worker(i) for i in range(t.get_inflight)))
        dt = time.time() - t0
        fobj.close()
        stats.update(tier=a.tier, bytes=total[0], errors=total[1], seconds=round(dt, 3),
                     GBps=round(total[0] / 1e9 / dt, 3), inflight=t.get_inflight)
        print(f"[{tag}] ceiling {a.tier}: {total[0]/1e9:.2f} GB in {dt:.1f}s = {total[0]/1e9/dt:.2f} GB/s "
              f"at {t.get_inflight} in flight", flush=True)
        return finish()

    # ---------- timed replay ----------
    freq = open(os.path.join(a.out, f"{tag}_req.csv"), "w", buffering=_BUF)
    freq.write("rid,warm,sched,issue,lookup_local_done,lookup_done,done,local_done,shared_done,n_lookup_local,n_lookup_shared,"
               "n_get_local,n_get_shared,bytes_local,bytes_shared,missing_local,missing_shared,errors\n")
    fput = open(os.path.join(a.out, f"{tag}_put.csv"), "w", buffering=_BUF)
    fput.write("tier,op,rid,sched,start,done,nobj,bytes,errors,dropped\n")

    async def lookups(t, blocks, planned, rid, vnode=None):
        if not blocks or a.no_lookups:
            return 0, 0, 0
        lk = [(b, k) for b in blocks for k in t.keys([b], vnode=vnode)]
        res = await asyncio.gather(*(obj_op(t, "h", k, rid) for _, k in lk))
        miss = sum(st == "404" and b in planned for (b, _), (_, st) in zip(lk, res))
        err = sum(st.startswith("err") for _, st in res)
        return len(lk), miss, err

    async def gets(t, blocks, rid, vnode=None):
        res = await asyncio.gather(*(obj_op(t, "g", k, rid) for k in t.keys(blocks, vnode=vnode)))
        return (len(res), sum(n for n, _ in res), sum(st == "404" for _, st in res),
                sum(st.startswith("err") for _, st in res), time.time())

    async def do_req(r, sched):
        issue = time.time()
        rid = r["rid"]
        vnode = r.get("vnode")
        nl = {n: 0 for n in TIERS}
        miss = {n: 0 for n in TIERS}
        errors = 0
        lk_end = {}
        for n in names:                                       # local first, then shared
            nl[n], miss[n], e = await lookups(T[n], r[f"lookup_{n}"], set(r[f"get_{n}"]), rid, vnode=vnode)
            errors += e
            lk_end[n] = time.time()
        lookup_done = time.time()
        jobs = {n: gets(T[n], r[f"get_{n}"], rid, vnode=vnode) for n in names if r[f"get_{n}"]}
        out = dict(zip(jobs, await asyncio.gather(*jobs.values())))
        ng = {n: out[n][0] if n in out else 0 for n in TIERS}
        by = {n: out[n][1] if n in out else 0 for n in TIERS}
        dn = {n: out[n][4] if n in out else lookup_done for n in TIERS}
        for n, v in out.items():
            miss[n] += v[2]
            errors += v[3]
        done = max(dn.values()) if out else lookup_done
        freq.write(f"{rid},{int(r.get('warm', True))},{sched:.6f},{issue:.6f},{lk_end.get('local', issue):.6f},"
                   f"{lookup_done:.6f},{done:.6f},"
                   f"{dn['local']:.6f},{dn['shared']:.6f},{nl['local']},{nl['shared']},{ng['local']},{ng['shared']},"
                   f"{by['local']},{by['shared']},{miss['local']},{miss['shared']},{errors}\n")

    async def write_batch(t, op, rid, blocks, sched, vnode=None):
        keys = t.keys(blocks, vnode=vnode)
        start, errs = time.time(), 0

        async def one(k):
            nonlocal errs
            async with t.psem:
                try:
                    await (t.be.put(k) if op == "put" else t.be.delete(k))
                except FileNotFoundError:
                    pass
                except Exception:
                    errs += 1
        await asyncio.gather(*(one(k) for k in keys))
        nbytes = len(keys) * obj_bytes if op == "put" else 0
        fput.write(f"{t.name},{op},{rid},{sched:.6f},{start:.6f},{time.time():.6f},{len(keys)},{nbytes},{errs},0\n")

    limit_bytes = a.put_backlog_gib * 1024 ** 3

    async def write_worker(t):
        while True:
            item = await t.wq.get()
            if item is None:
                t.wq.task_done()
                return
            seq, op, rid, blocks, sched, nbytes, vnode = item
            try:
                await write_batch(t, op, rid, blocks, sched, vnode=vnode)
            finally:
                t.queued["bytes"] -= nbytes
                t.queued["items"].pop(seq, None)
                t.wq.task_done()

    def enqueue_write(t, op, rid, blocks, sched, vnode=None):
        q = t.queued
        nbytes = len(blocks) * t.nobj * obj_bytes if op == "put" else 0
        lag = time.time() - next(iter(q["items"].values())) if q["items"] else 0.0
        if op == "put" and ((limit_bytes and q["bytes"] + nbytes > limit_bytes)
                            or (a.put_backlog_s and lag > a.put_backlog_s)):
            t.dropped["batches"] += 1
            t.dropped["objects"] += len(blocks) * t.nobj
            t.dropped["bytes"] += nbytes
            now = time.time()
            fput.write(f"{t.name},put,{rid},{sched:.6f},{now:.6f},{now:.6f},{len(blocks)*t.nobj},{nbytes},0,1\n")
            return
        q["bytes"] += nbytes
        q["seq"] += 1
        q["items"][q["seq"]] = sched
        t.wq.put_nowait((q["seq"], op, rid, blocks, sched, nbytes, vnode))

    workers = []
    for t in T.values():
        t.wq = asyncio.Queue()
        workers += [asyncio.create_task(write_worker(t)) for _ in range(max(1, min(t.put_inflight, 16)))]

    ev = []
    writes = not a.no_puts
    for r in reqs:
        if any(r[f"get_{n}"] or (r[f"lookup_{n}"] and not a.no_lookups) for n in names):
            ev.append((r["t_ms"], 0, "read", None, r, None))
        if writes:
            for n in names:
                for when, blocks in r[f"put_{n}"]:
                    ev.append((when, 1, "put", n, r, blocks))
                if r[f"del_{n}"]:
                    ev.append((r.get("del_t_ms", r["t_ms"]), 2, "delete", n, r, r[f"del_{n}"]))
    ev.sort(key=lambda x: (x[0], x[1]))
    if a.duration:
        ev = [e for e in ev if e[0] / 1000 / a.speedup <= a.duration]

    reads, late = [], 0
    for t_ms, _, kind, tier, r, blocks in ev:
        sched = a.start_at + t_ms / 1000 / a.speedup
        delay = sched - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        elif kind == "read" and delay < -LATE_S:
            late += 1
        if kind == "read":
            reads.append(asyncio.create_task(do_req(r, sched)))
            if len(reads) > 4096:
                reads = [x for x in reads if not x.done()]
        else:
            enqueue_write(T[tier], kind, r["rid"], blocks, sched, vnode=r.get("vnode"))

    n_reads = sum(1 for e in ev if e[2] == "read")
    abandoned_reads = 0
    if reads:
        _, still = await asyncio.wait(reads, timeout=a.drain_timeout)
        for x in still:
            x.cancel()
        abandoned_reads = len(still)
    t_drain = time.time() + a.drain_timeout
    for t in T.values():
        try:
            await asyncio.wait_for(t.wq.join(), timeout=max(0.1, t_drain - time.time()))
        except asyncio.TimeoutError:
            pass
    for w in workers:
        w.cancel()
    for f in (freq, fput):
        f.close()
    if fobj:
        fobj.close()
    stats.update(read_events=n_reads, late=late, abandoned_reads=abandoned_reads,
                 write_events=sum(1 for e in ev if e[2] != "read"),
                 per_tier={n: {"put_dropped_batches": t.dropped["batches"], "put_dropped_objects": t.dropped["objects"],
                               "put_dropped_bytes": t.dropped["bytes"], "abandoned_writes": t.wq.qsize(),
                               "get_inflight": t.get_inflight, "put_inflight": t.put_inflight}
                           for n, t in T.items()})
    stats["put_dropped_batches"] = sum(t.dropped["batches"] for t in T.values())
    stats["abandoned_writes"] = sum(t.wq.qsize() for t in T.values())
    print(f"[{tag}] replay done: reads={n_reads} late={late} dropped_put_batches={stats['put_dropped_batches']} "
          f"abandoned reads={abandoned_reads} writes={stats['abandoned_writes']}", flush=True)
    finish()


def worker(a, rank, meta, reqs, cfgs):
    asyncio.run(rank_main(a, rank, meta, reqs, cfgs))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--schedule", required=True, help="nodeN.jsonl from schedule.py")
    ap.add_argument("--node", type=int, required=True)
    ap.add_argument("--shared-target", help="target for the shared tier (targets/<name>.env)")
    ap.add_argument("--local-target", help="target for the local tier (targets/<name>.env)")
    ap.add_argument("--tier", choices=TIERS, default="shared", help="prepopulate/ceiling/cleanup: which tier")
    ap.add_argument("--rdma-register", choices=["pool", "per-op"], default="pool")
    ap.add_argument("--mode", choices=["replay", "prepopulate", "ceiling", "cleanup"], default="replay")
    ap.add_argument("--run-id", required=True, help="object key prefix")
    ap.add_argument("--speedup", type=float, default=1.0)
    ap.add_argument("--start-at", type=float, default=0, help="epoch seconds, same on every UVM")
    ap.add_argument("--duration", type=float, default=0, help="replay: stop after N wall s; ceiling: run N s")
    ap.add_argument("--no-puts", action="store_true", help="read-only: skip PUTs and DELETEs")
    ap.add_argument("--no-lookups", action="store_true", help="skip HEAD/stat lookups before GETs")
    ap.add_argument("--get-inflight", type=int, default=32, help="shared tier, per rank, GET+HEAD")
    ap.add_argument("--put-inflight", type=int, default=16, help="shared tier, per rank, PUT+DELETE")
    ap.add_argument("--local-get-inflight", type=int, default=64, help="local tier, per rank, read+stat")
    ap.add_argument("--local-put-inflight", type=int, default=16, help="local tier, per rank, write+delete")
    ap.add_argument("--put-backlog-gib", type=float, default=8.0, help="per rank per tier queued write bytes before dropping")
    ap.add_argument("--put-backlog-s", type=float, default=30.0, help="oldest queued write age before dropping")
    ap.add_argument("--drain-timeout", type=float, default=120)
    ap.add_argument("--limit-gib", type=float, default=0,
                    help="prepopulate/ceiling/cleanup: only the first N GiB (this node, all ranks) of the read set")
    ap.add_argument("--log-objects", action=argparse.BooleanOptionalAction, default=True,
                    help="per-object CSV (default on; --no-log-objects lowers client CPU)")
    ap.add_argument("--out", default="logs")
    a = ap.parse_args()
    meta, reqs = load_schedule(a.schedule)
    if meta.get("version", 2) < 3:
        raise SystemExit("schedule is from kvbench v2; rebuild it with this version's schedule.py")
    if a.mode != "replay" and a.tier not in tiers_of(meta):
        raise SystemExit(f"schedule has tiers {tiers_of(meta)}; --tier {a.tier} is not one of them")
    need = tiers_of(meta) if a.mode == "replay" else [a.tier]
    cfgs = {}
    for n in need:
        name = getattr(a, f"{n}_target")
        if not name:
            raise SystemExit(f"schedule uses the {n} tier: give --{n}-target")
        cfgs[n] = targets.load(name)
    if a.mode in ("replay", "ceiling"):
        a.start_at = a.start_at or time.time() + 3
        os.makedirs(a.out, exist_ok=True)
        json.dump({"schedule_meta": meta, "node": a.node, "speedup": a.speedup, "start_at": a.start_at,
                   "run_id": a.run_id, "mode": a.mode, "tier": a.tier if a.mode == "ceiling" else None,
                   "targets": {n: targets.describe(cfgs[n]) for n in need},
                   "no_puts": a.no_puts, "no_lookups": a.no_lookups,
                   "get_inflight": a.get_inflight, "put_inflight": a.put_inflight,
                   "local_get_inflight": a.local_get_inflight, "local_put_inflight": a.local_put_inflight,
                   "put_backlog_gib": a.put_backlog_gib, "put_backlog_s": a.put_backlog_s,
                   "rdma_register": a.rdma_register, "hostname": os.uname().nodename, "cpus": os.cpu_count()},
                  open(os.path.join(a.out, f"node{a.node}_run.json"), "w"), indent=2)
        if a.mode == "ceiling":
            time.sleep(max(0.0, a.start_at - time.time()))
    if sys.platform.startswith("linux"):
        mp.set_start_method("fork", force=True)  # ranks share the loaded schedule copy-on-write
    procs = [mp.Process(target=worker, args=(a, r, meta, reqs, cfgs)) for r in range(meta["tp"])]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    sys.exit(max(p.exitcode or 0 for p in procs))


if __name__ == "__main__":
    main()
