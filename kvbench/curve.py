#!/usr/bin/env python3
"""Storage curves for one target: how a tier behaves as KV-cache load rises. No schedule needed.

Per host (run on every client at the same --start-at, see curves.sh):
  1. prepare   write a read set of --set-gib of KV-sized objects (each host its own set)
  2. steps     for each in-flight level: --step-s seconds of random GETs over the set, optionally
               with a paced background write stream (--bg-write-gbps per host); meanwhile
                 - a resume probe: every --probe-every-s, fetch one session's KV (--probe-tokens across
                   all TP ranks) at once and time it: the latency a resuming user would see under load
                 - a lookup probe: HEAD/stat at a low rate (--head-rate per s)
  3. cleanup   (--mode cleanup) delete the set and background objects

Levels are wall-clock aligned (start-at + k x (step + gap)), so all processes on all hosts move
together without talking to each other. Results: curve_h<host>_p<proc>.json with log-bucket
latency histograms (mergeable); `analyze.py curve` combines hosts into one curve.

Object size follows the workload: --model/--tp/--chunk-tokens/--layer-groups (as schedule.py), or
--object-mib directly.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import multiprocessing as mp
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import targets
from backends import make_backend
from models import MODELS, object_bytes

H_LO, H_PER_DEC, H_N = -2.0, 20, 140          # histogram: 10^-2 ms .. 10^5 ms, 20 buckets per decade


class Hist:
    def __init__(self):
        self.b = [0] * H_N
        self.n = 0
        self.max = 0.0

    def add(self, ms):
        i = int((math.log10(max(ms, 1e-2)) - H_LO) * H_PER_DEC)
        self.b[min(max(i, 0), H_N - 1)] += 1
        self.n += 1
        self.max = max(self.max, ms)

    def to(self):
        return {"n": self.n, "max": round(self.max, 3), "b": self.b}


def hist_pct(h, q):
    """Percentile (ms) from a histogram dict (upper edge of the bucket)."""
    if not h or not h["n"]:
        return None
    k, acc = q / 100 * h["n"], 0
    for i, c in enumerate(h["b"]):
        acc += c
        if acc >= k:
            return round(10 ** (H_LO + (i + 1) / H_PER_DEC), 3)
    return h["max"]


def hist_merge(hs):
    hs = [h for h in hs if h]
    if not hs:
        return None
    return {"n": sum(h["n"] for h in hs), "max": max(h["max"] for h in hs),
            "b": [sum(x) for x in zip(*(h["b"] for h in hs))]}


def key(a, kind, i):
    return f"{a.run_id}/curve/h{a.host}/{kind}/{i % 1024:04d}/{i}"


async def proc_main(a, proc, cfg, obj, nset, levels):
    probe_objs = a.probe_objects if proc == 0 and a.probe_every_s > 0 else 0
    max_get = max(levels) // a.procs + 1 + (min(probe_objs, a.probe_inflight) if probe_objs else 0) + 2
    put_cap = max(a.put_inflight // a.procs, 1)
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=max_get + put_cap + 4))
    be = make_backend(cfg, obj, max_get, put_cap, a.rdma_register)
    mine = list(range(proc, nset, a.procs))
    out = os.path.join(a.out, f"curve_h{a.host}_p{proc}.json")
    res = {"host": a.host, "proc": proc, "object_bytes": obj, "set_objects_host": nset, "levels": []}
    cpu0 = time.process_time()

    if a.mode in ("prepare", "cleanup"):
        sem = asyncio.Semaphore(put_cap)
        errs = 0
        keys = [key(a, "set", i) for i in mine]
        if a.mode == "cleanup":
            keys += [key(a, "bg", i) for i in range(proc, a.bg_objects, a.procs)]

        async def one(k):
            nonlocal errs
            async with sem:
                try:
                    await (be.put(k) if a.mode == "prepare" else be.delete(k))
                except FileNotFoundError:
                    pass
                except Exception as e:
                    errs += 1
                    if errs <= 3:
                        print(f"[h{a.host}p{proc}] {a.mode} error {k}: {e!r}", flush=True)
        t0 = time.time()
        await asyncio.gather(*(one(k) for k in keys))
        dt = max(time.time() - t0, 1e-9)
        gb = len(keys) * obj / 1e9
        if a.mode == "prepare":
            print(f"[h{a.host}p{proc}] prepared {len(keys)} objects ({gb:.1f} GB) in {dt:.0f}s = {gb/dt:.2f} GB/s, "
                  f"{errs} errors", flush=True)
        return

    rng = random.Random(a.host * 1000 + proc)
    for li, lvl in enumerate(levels):
        n_loop = lvl // a.procs + (1 if proc < lvl % a.procs else 0)
        t_start = a.start_at + li * (a.step_s + a.gap_s)
        t_meas = t_start + a.warm_s
        t_end = t_start + a.step_s
        await asyncio.sleep(max(0.0, t_start - time.time()))
        g, hd, pr = Hist(), Hist(), Hist()
        cnt = {"get_bytes": 0, "gets": 0, "get_err": 0, "get_404": 0, "put_bytes": 0, "puts": 0, "put_err": 0,
               "put_skipped": 0, "probes": 0, "probe_err": 0}

        async def loop():
            while time.time() < t_end:
                k = key(a, "set", mine[rng.randrange(len(mine))])
                s = time.time()
                try:
                    n = await be.get(k)
                    ok = True
                except FileNotFoundError:
                    ok, n = False, 0
                    cnt["get_404"] += 1
                except Exception:
                    ok, n = False, 0
                    cnt["get_err"] += 1
                if ok and s >= t_meas and time.time() <= t_end:
                    g.add((time.time() - s) * 1000)
                    cnt["get_bytes"] += n
                    cnt["gets"] += 1

        async def writer():
            rate = a.bg_write_gbps * 1e9 / obj / a.procs           # objects/s for this process
            if rate <= 0:
                return
            sem = asyncio.Semaphore(put_cap)
            i, nxt = proc, time.time()
            tasks = []

            async def one(k, s0):
                try:
                    await be.put(k)
                    if s0 >= t_meas:
                        cnt["put_bytes"] += obj
                        cnt["puts"] += 1
                except Exception:
                    cnt["put_err"] += 1
                finally:
                    sem.release()
            while time.time() < t_end:
                await asyncio.sleep(max(0.0, nxt - time.time()))
                nxt += 1 / rate
                if sem.locked():                          # writes can't keep up: count, don't queue
                    cnt["put_skipped"] += 1
                    continue
                await sem.acquire()
                tasks.append(asyncio.create_task(one(key(a, "bg", i % max(a.bg_objects, 1)), time.time())))
                i += a.procs
            await asyncio.gather(*tasks)

        async def prober():
            if not probe_objs:
                return
            sem = asyncio.Semaphore(a.probe_inflight)
            await asyncio.sleep(max(0.0, t_meas - time.time()))
            while time.time() + a.probe_every_s < t_end:
                s = time.time()
                ks = [key(a, "set", rng.randrange(nset)) for _ in range(probe_objs)]

                async def one(k):
                    async with sem:
                        try:
                            await be.get(k)
                            return True
                        except Exception:
                            return False
                ok = all(await asyncio.gather(*(one(k) for k in ks)))
                if ok:
                    pr.add((time.time() - s) * 1000)
                    cnt["probes"] += 1
                else:
                    cnt["probe_err"] += 1
                await asyncio.sleep(max(0.0, s + a.probe_every_s - time.time()))

        async def header():
            if proc != 0 or a.head_rate <= 0:
                return
            await asyncio.sleep(max(0.0, t_meas - time.time()))
            while time.time() < t_end:
                s = time.time()
                try:
                    await be.head(key(a, "set", mine[rng.randrange(len(mine))]))
                    hd.add((time.time() - s) * 1000)
                except Exception:
                    pass
                await asyncio.sleep(max(0.0, s + 1 / a.head_rate - time.time()))

        c0 = time.process_time()
        await asyncio.gather(*(loop() for _ in range(n_loop)), writer(), prober(), header())
        secs = max(t_end - t_meas, 1e-9)
        res["levels"].append({"inflight": lvl, "inflight_proc": n_loop, "seconds": round(secs, 3),
                              "cpu_s": round(time.process_time() - c0, 3), **cnt,
                              "get": g.to(), "head": hd.to(), "probe": pr.to()})
        print(f"[h{a.host}p{proc}] in-flight {lvl}: {cnt['get_bytes']/1e9/secs:.2f} GB/s, "
              f"p50 {hist_pct(g.to(), 50)} ms, writes {cnt['put_bytes']/1e9/secs:.2f} GB/s", flush=True)
    res["cpu_s"] = round(time.process_time() - cpu0, 3)
    json.dump(res, open(out, "w"))


def run(a, proc, cfg, obj, nset, levels):
    asyncio.run(proc_main(a, proc, cfg, obj, nset, levels))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", required=True, help="targets/<name>.env")
    ap.add_argument("--mode", choices=["prepare", "steps", "cleanup"], default="steps")
    ap.add_argument("--host", type=int, default=0, help="this client's index")
    ap.add_argument("--run-id", default="curve", help="object key prefix")
    ap.add_argument("--model", choices=list(MODELS), help="size objects like this model's KV chunks")
    ap.add_argument("--tp", type=int, default=8)
    ap.add_argument("--kv-bytes", type=int, default=2)
    ap.add_argument("--chunk-tokens", type=int, default=256)
    ap.add_argument("--layer-groups", type=int, default=1)
    ap.add_argument("--object-mib", type=float, help="object size instead of --model")
    ap.add_argument("--set-gib", type=float, default=64, help="read set per host (flash vs cache: see METHOD)")
    ap.add_argument("--inflight", default="8,16,32,64,128,256", help="GETs in flight per host, per level")
    ap.add_argument("--procs", type=int, default=4, help="client processes per host")
    ap.add_argument("--step-s", type=float, default=30)
    ap.add_argument("--warm-s", type=float, default=5, help="ignored at the start of each step")
    ap.add_argument("--gap-s", type=float, default=3)
    ap.add_argument("--bg-write-gbps", type=float, default=0, help="background writes per host during steps")
    ap.add_argument("--bg-objects", type=int, default=4096, help="background writes cycle over this many keys")
    ap.add_argument("--put-inflight", type=int, default=64, help="per host, prepare and background writes")
    ap.add_argument("--probe-tokens", type=int, default=32768, help="resume probe size (tokens)")
    ap.add_argument("--probe-every-s", type=float, default=2, help="0 = no resume probe")
    ap.add_argument("--probe-inflight", type=int, default=256)
    ap.add_argument("--head-rate", type=float, default=20, help="lookup probes per second (0 = none)")
    ap.add_argument("--start-at", type=float, default=0, help="epoch seconds, same on every host")
    ap.add_argument("--rdma-register", choices=["pool", "per-op"], default="pool")
    ap.add_argument("--out", default="curve")
    a = ap.parse_args()

    cfg = targets.load(a.target)
    if a.object_mib:
        obj, per_resume = int(a.object_mib * 2 ** 20), None
    elif a.model:
        obj = object_bytes(a.model, a.chunk_tokens, a.tp, a.kv_bytes, a.layer_groups)
        per_resume = a.probe_tokens // a.chunk_tokens * a.layer_groups * a.tp
    else:
        raise SystemExit("give --model (KV-sized objects) or --object-mib")
    a.probe_objects = per_resume or max(1, int(a.probe_tokens * 2 ** 20 / obj / 1000))
    nset = max(a.procs, int(a.set_gib * 2 ** 30 // obj))
    levels = sorted(int(x) for x in a.inflight.split(","))
    os.makedirs(a.out, exist_ok=True)
    if a.mode == "steps":
        a.start_at = a.start_at or time.time() + 3
        json.dump({"target": targets.describe(cfg), "host": a.host, "hostname": os.uname().nodename,
                   "cpus": os.cpu_count(), "object_bytes": obj, "model": a.model, "tp": a.tp,
                   "chunk_tokens": a.chunk_tokens, "layer_groups": a.layer_groups, "kv_bytes": a.kv_bytes,
                   "set_gib_per_host": round(nset * obj / 2 ** 30, 2), "levels": levels, "procs": a.procs,
                   "step_s": a.step_s, "warm_s": a.warm_s, "bg_write_gbps_per_host": a.bg_write_gbps,
                   "probe_tokens": a.probe_tokens, "probe_objects": a.probe_objects,
                   "probe_inflight": a.probe_inflight, "start_at": a.start_at},
                  open(os.path.join(a.out, f"curve_h{a.host}_run.json"), "w"), indent=2)
    if sys.platform.startswith("linux"):
        mp.set_start_method("fork", force=True)
    procs = [mp.Process(target=run, args=(a, p, cfg, obj, nset, levels)) for p in range(a.procs)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    sys.exit(max(p.exitcode or 0 for p in procs))


if __name__ == "__main__":
    main()
