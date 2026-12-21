# kvbench method: is this storage good enough as a KV-cache tier?

kvbench tests whether a storage system can serve as a deep KV-cache tier (behind GPU HBM and host
DRAM) for LLM inference, without GPUs. It drives real storage with the reads and writes a fleet
of inference servers would issue, and scores only what storage controls.

## The question

A deep tier earns its place when, at a given number of **concurrent sessions**, it can

1. **deliver** a parked session's KV faster than the GPU could recompute it, and soon enough
   that the user does not wait,
2. **keep up** with the read and write traffic of the whole fleet,
3. **make new KV readable** in time for the next turn, and
4. do all of this **at a capacity larger than its own cache**.

The headline answer: **how many concurrent sessions (and GPU servers) the storage supports**, and
which tier and gate runs out first.

## Tiers and topologies

| Tier | What it is | Targets | Shared across servers? |
|---|---|---|---|
| HBM, DRAM | GPU and host memory (simulated) | – | no |
| local | NVMe in each GPU server | `local-nvme` | no: a session that moves to another server misses |
| shared | storage for the whole fleet | `s3-tcp`, `s3-tls`, `s3-boto`, `s3-rdma`, `nfs-rdma`, `nfs-tcp` | yes |

Schedules are built for one topology: `--tiers local`, `--tiers shared` or `--tiers both`
(local first, then shared). The **value of the shared tier** is the difference between a `local`
run and a `both` run of the same workload.

Connector behaviour (`--preset`):

| Preset | Writes | Like |
|---|---|---|
| `write-through` (default) | every new chunk goes to the deep tiers after prefill; in `both`, to local and shared | LMCache |
| `evict-chain` | deep tiers only see what falls out of the tier above (DRAM → local → shared) | tiered block managers such as Dynamo KVBM |

Both promote shared hits into local. `--layer-groups N` splits each chunk into N objects
(layer-wise transfer, smaller objects). Individual policies can be overridden
(`--write-policy`, `--shared-policy`, `--promote`).

## How it works

```
1. storage curves (curves.sh)        per target: GB/s and latency vs in-flight, with and without
                                      background writes; resume probe; lookup latency
2. demand model (schedule.py)        trace sessions arrive at a rate; simulate HBM/DRAM/local/shared
                                      per GPU server -> per-node schedules (lookups, GETs, PUTs, DELETEs)
3. predict                           curve knee / per-session demand -> expected max sessions
4. confirm (sessions.sh)             replay schedules around the prediction on real storage
5. report (analyze.py)               sessions vs resume latency, first failing tier and gate
```

**Measured:** every storage operation, its latency and bytes, client CPU.
**Simulated:** GPU memory, cache hits, session arrivals (from the trace and GPU template).
**Looked up:** GPU prefill speed (the prefill curve), used only in M1.

### Load is concurrent sessions

In session mode (`--arrival-rate R`), sessions start as a Poisson stream and keep their real
timeline: prefill, decode, think time between turns. Live sessions = arrival rate × session
lifetime. Each schedule is replayed at real time (speedup 1). The fleet is fixed (`--hosts`), and
the schedule summary reports the GPU prefill load the sessions would need: if the peak exceeds
100%, no real fleet of that size could generate the load, and the schedule warns.

Each live session costs the deep tiers three things: **parking capacity** (its KV held between
turns), **resume bandwidth** (reading it back) and **resume latency** (how long one resume waits).
The schedule summary gives parked KV, read and write GB/s, and resumes per second.

Rate mode (`--node-input-tps` with `sweep.sh` speedups) is still available for quick ladders, but
speedup compresses think time as well as arrivals, so it is a less faithful load axis.

### One GPU server's traffic

| Operation | When | Shape |
|---|---|---|
| lookup (stat / HEAD) | turn start, local first, then shared for what local lacks | one per chunk per rank, until the first miss |
| GET | after lookups; local and shared GETs at once | every chunk of the cached prefix, all ranks in parallel |
| PUT | when prefill finishes (write-through) or on eviction (evict-chain) | every new chunk, per rank, per tier |
| DELETE | when a tier is over its capacity (`--local-cap-gib`, `--shared-cap-gib`) | LRU blocks, after the turn's loads |

Each tier has its own in-flight caps and write queue in the replay, so a slow tier cannot hide
behind a fast one.

## Storage curves

Before any replay, `curves.sh` measures each target the same way: KV-sized objects, read set per
host (`SET_GIB`), and a step per in-flight level. At each step it records read GB/s, GET
p50/p99, lookup latency, and a **resume probe**: one session's KV (32k tokens, all ranks) fetched
under that load. Run it with `BG="0 N"` to repeat under N GB/s of background writes per host.

The curve's **knee** is the last step where throughput still grows faster than latency. Divided
by the read demand per live session (from a schedule), it predicts how many sessions the target
supports. The replays then confirm or correct the prediction.

Curves also generalize: a different trace changes the demand per session, not the curve.

## The scorecard

### What a resuming user sees (all deep tiers together)

| Gate | Question | Measure | Default bar |
|---|---|---|---|
| **M1 Token-rate margin** | Is a resume faster than recompute? | For warm resumes fetching ≥ 8,192 tokens: GPU recompute time of those tokens ÷ hydration time, 5th percentile. Needs ≥ 100 such turns, else unscored. Also reported with the GPU 30% faster and 30% slower than the curve. | ≥ 2.0× |
| **M5 Resume latency** | How long does a resume wait? | p95 hydration of warm resumes fetching 8k–64k tokens. Independent of the prefill curve. | ≤ 1,000 ms (`--resume-budget-ms`) |

### Per tier (every tier present must pass)

| Gate | Question | Measure | Default bar |
|---|---|---|---|
| **M2 Read keep-up** | Does the tier finish reads as fast as they arrive? | Issue window ÷ time until the tier's last read finished, counting only the tier's own lookups and GETs; its fetch p95 in the last third vs the first third | ≥ 0.95, p95 not growing > 2×, no abandoned reads |
| **M3 Write absorption** | Does it absorb new KV as fast as GPUs make it? | Share of write bytes dropped because the tier's queue overflowed; write lag p99 and its growth | ≤ 1% dropped, lag p99 ≤ 10 s, not growing |
| **M4 Read-after-write** | Is written KV there when needed? | Share of resumes from this tier that found a planned object missing | ≤ 1% |

The report also gives per tier: GB/s offered, delivered and peak, GET and lookup latency, peak
vs measured ceiling, errors; and per turn type (local only, shared only, both): hydration and margin.

**Why M1.** Storage only helps if bytes arrive faster than the GPU can regenerate them. The
margin compares two times for the same tokens, so it does not depend on hit rates. The ±30% band
shows how much the verdict depends on the prefill curve; a pass that fails at +30% is thin.

**Why M5.** M1 can pass while users wait seconds (a long prefix that is slow to recompute and slow
to fetch). M5 is an absolute budget that needs no GPU number.

**Why drops count.** A connector that cannot write fast enough skips the write; that KV is lost
and later turns recompute it. The replay does the same, so write weakness shows up as drops (M3)
and misses (M4), not as hidden backlog.

### Verdicts

| Verdict | Meaning |
|---|---|
| PASS | Every gate passed with a calibrated prefill curve |
| FAIL | A gate failed or storage returned errors. The report names the first failing tier and gate (tier failures first: they usually cause M1 and M5 to fail) |
| UNSCORED | I/O gates passed but M1 could not be scored (no calibrated curve, or fewer than 100 long resumes) |
| INVALID | The load generators fell behind while storage had headroom: fix the clients, then rerun |

### Validity

* **Client-bound → INVALID** when more than 1% of reads were dispatched > 50 ms late, storage was
  below 85% of its measured ceiling, and either the clients were busy (host CPU > 80% or one rank's
  event loop > 85%) or no storage backlog explains it.
* **Late because of a storage backlog → FAIL, not INVALID.** If reads piled up in a tier (M2
  failed) while the clients were idle, the lateness is the storage's fault and the run is scored.
* **Client CPU:** CPU-seconds per GB moved compares client stacks (`s3-boto` vs `s3-rdma` share boto3).
* **Capacity:** shared working set vs `--storage-cache-gib`. A working set that fits the storage
  cache measures the cache, not flash.
* **Hard errors:** any non-404 error fails the run.

## The answer

`sessions.sh` replays one schedule per arrival rate and reports, against live sessions:

* **Storage keeps up:** highest load where every tier passes M2–M4.
* **Resumes beat recompute and meet the latency budget:** highest load that passes everything.

Both are expressed as live sessions, GPUs, and GPUs per storage node; "≥" means the heaviest
load tested still passed. The sweep chart plots resume p95 against live sessions with the budget line.

## Prefill curves

`prefillprofiles/*.json` hold T(n), the seconds one GPU server (a TP group) needs to prefill n
tokens. A curve must match the schedule's model, GPU and TP exactly; `calibrated: false` leaves M1
unscored.

| Curve | Status |
|---|---|
| mixtral-8x22b, H100, TP8 | Calibrated: 32,768 tok/s from a batched vLLM measurement; linear, so slightly favours the GPU at long context |
| gpt-oss-120b, H100, TP1 | Calibrated: measured TTFT at concurrency 1; use only with `--tp 1` schedules |
| dense-320k, H100, TP8 | **Not calibrated**: order-of-magnitude estimate, about 10× too slow. Measure and fit a real curve first |

Fit a curve from measurements with
`prefill.py fit points.csv --model M --gpu G --tp N --dtype D --source "..." --out prefillprofiles/X.json`.

## Assumptions and limits

* Open loop: turns arrive on the trace's clock, not when the previous answer finishes.
* Session mode clones trace sessions (fresh block ids, shared system prompts kept) when a rate
  needs more sessions than the trace has.
* The first 10% of the timeline (warm-up) is not scored.
* Host-to-GPU copies and GPUDirect paths are not measured; S3 over RDMA lands in host memory.
* LRU everywhere; production engines may retain prefixes more cleverly. Blocks being loaded are
  pinned (evictions land after the turn's loads).
* A local tier is pooled per client UVM (one LRU for the servers it plays, slightly optimistic) and stored on its NVMe, so one UVM holds
  the local tiers of all the servers it plays. Size `--local-cap-gib` per server; the UVM needs
  that times servers per UVM.
* Model geometry and GPU templates are approximations; check `models.py` against each model's
  config.json before publishing.
