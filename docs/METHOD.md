# kvbench method: is this storage good enough as a KV-cache tier?

kvbench tests whether a storage system can serve as a deep KV-cache tier (behind GPU HBM and host
DRAM) for LLM inference, without GPUs. It drives real storage with the reads and writes a fleet
of inference servers would issue, and scores only what storage controls. **aeiou is the only
workload driver**: kvbench plans the timeline, aeiou executes it and measures it, kvbench scores it.

## The question

A deep tier earns its place when, at a given number of **concurrent sessions**, it can

1. **deliver** a parked session's KV faster than the GPU could recompute it, and soon enough
   that the user does not wait,
2. **keep up** with the read and write traffic of the whole fleet,
3. **make new KV readable** in time for the next turn, and
4. do all of this **at a capacity larger than its own cache**.

The headline answer: **how many concurrent sessions (and GPU servers) the storage supports**, and
which gate runs out first.

## Tiers and topologies

| Tier | What it is | Targets | Shared across servers? |
|---|---|---|---|
| HBM, DRAM | GPU and host memory (simulated) | – | no |
| local | NVMe in each GPU server | `local-nvme` | no: a session that moves to another server misses |
| shared | storage for the whole fleet | `s3-tcp`, `s3-tls`, `s3-rdma`, `nfs-rdma`, `nfs-tcp` | yes |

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
1. ceiling (curves.sh)              aeiou ceiling probes per target at several in-flight widths,
                                     with client headroom recorded
2. demand model (schedule.py)        trace sessions; simulate HBM/DRAM/local/shared per virtual
                                     inference node -> per-host schedules (lookups, GETs, PUTs, DELETEs)
3. plan (plan.py)                    schedule -> aeiou timeline AST: sharded read lanes with one
                                     measured group h<rid> per turn, one write lane, one delete lane
4. run (runner.py, sessions.sh)      bin/aeiou run of each host's plan, with HeadroomSampler,
                                     fs_separation and the pre-run ceiling -> telemetry.json
5. score and report (analyze.py)     M1-M5 from aeiou's measurements, INVALID vs FAIL, sessions vs
                                     resume latency
```

**Measured by aeiou:** every storage operation, its latency and bytes, per-turn hydration (group
`h<rid>`), GET answers (present or missing), timeline lag and host lateness, staging.
**Sampled by kvbench:** client CPU, NIC, swap and dispatch lateness (`HeadroomSampler`).
**Simulated:** GPU memory, DRAM, cache hits, session arrivals (from the trace and GPU template).
**Looked up:** GPU prefill speed (the prefill curve), used only in M1.

### Virtual nodes and the DRAM default

The simulation runs over V virtual inference nodes (`--vnodes`), one GPU server each, independent
of how many physical client hosts run the I/O. Simulated DRAM per virtual node defaults to
the SGLang standard of 2× the GPU KV pool, clipped conservatively at 75% of the platform's
physical host DRAM:
`min(2 × GPU KV pool, 0.75 × host_dram_gib_per_8gpu × GPUs per node / 8)`. The GPU KV pool is the node's
simulated HBM KV (HBM − weights − runtime reserve). Each profile stores the reference host DRAM of
that platform's 8-GPU server: 2,048 GiB on A100-80, H100, H100-NVL, H200, B200, B300 and MI300X;
1,920 GiB on GB200; 1,024 GiB on A100-40 and MI250X; 3,840 GiB on GH200; 2,560 GiB on MI325X;
3,072 GiB on MI350X and MI355X. `--dram-kv-gib` is the only override and sets DRAM explicitly.
Simulated DRAM is metadata only and never depends on physical client RAM, so small clients run the
same GPU-server workload without warnings; HeadroomSampler watches real client headroom at runtime.
Because routing and tier capacities are per virtual node,
the storage operation stream is the same for few large or many small client hosts.

### Load is concurrent sessions

In session mode (`--arrival-rate R`), sessions start as a Poisson stream and keep their real
timeline: prefill, decode, think time between turns. Live sessions = arrival rate × session
lifetime. Each schedule runs at real time (speedup 1). The schedule summary reports the GPU
prefill load the sessions would need: if the peak exceeds 100%, no real fleet of that size could
generate the load, and the schedule warns.

Each live session costs the deep tiers three things: **parking capacity** (its KV held between
turns), **resume bandwidth** (reading it back) and **resume latency** (how long one resume waits).
The schedule summary gives parked KV, read and write GB/s, and resumes per second.

Rate mode (`--node-input-tps` with `sweep.sh` speedups) is still available for quick ladders, but
speedup compresses think time as well as arrivals, so it is a less faithful load axis. At high
speedups, reads on separate read lanes can also reach an object before a late write lane has
stored it; use speedup 1 for scored runs.

### One GPU server's traffic

| Operation | When | aeiou ops |
|---|---|---|
| lookup (stat / HEAD) | turn start, local first, then shared for what local lacks | `stat`, expecting ENOENT |
| GET | after lookups | `open` RDONLY (expecting ENOENT), `read`, `close` |
| PUT | when prefill finishes (write-through) or on eviction (evict-chain) | native: `open`/`write`/`close`; staged: `.tmp` then `rename` |
| DELETE | when a tier is over its capacity (`--local-cap-gib`, `--shared-cap-gib`) | `unlink` |

On S3, runs use `--object-direct-put`, so a staged write is one PUT of the final key instead of a
CopyObject plus DELETE; the report records `object_direct_put` and `object_copy_objects`.
`--s3 async` (default), `blocking` or `rdma` selects the S3 client mode.

### Timeline lanes

`plan.py` compiles each host's schedule into one aeiou actor with a timeline:

* **read lanes**: sessions are sharded over `--read-lanes` lanes (default 4) by
  crc32(session id) % read_lanes. Each turn's lookups and GETs sit in one measured group
  `h<rid>`, so aeiou reports that turn's hydration time. Reads of sessions on different shards
  overlap; the shard depends only on the session id, never on the physical client count.
* **write lane**: all PUTs, in scheduled order, so a slow write never delays a read.
* **delete lane**: capacity evictions.

One lane per session for reads and writes pushed aeiou's host lateness p99 past its 10 ms
validity limit on S3 (12–21 ms on the MinIO test). Sharding only the reads keeps lateness p99
around 0.01 ms there while letting reads overlap. The timeline runs with `order: "run"`, so a GET
whose open finds no object does not go on to read a failed handle.

## Ceiling probes

Before scored runs, `curves.sh TARGET NAME` (or `runner.py ceiling --target NAME`) runs aeiou
flat out at several in-flight widths (`WIDTHS`) with KV-sized objects, and records read and write
GB/s plus client headroom. It shows the bandwidth the clients can reach on that target, so a
client limit is not mistaken for a storage limit.

## The scorecard

All gates are computed from `telemetry.json`, which holds aeiou's report fields and per-turn results.

### What a resuming user sees (all deep tiers together)

| Gate | Question | Measure | Default bar |
|---|---|---|---|
| **M1 Token-rate margin** | Is a resume faster than recompute? | For warm turns fetching ≥ 8,192 tokens: GPU recompute time of those tokens (prefill curve stored in the plan) ÷ hydration time of group `h<rid>`, 5th percentile. Needs ≥ 100 such turns, else UNSCORED. | ≥ 2.0× |
| **M5 Resume latency** | How long does a resume wait? | p95 hydration of warm turns fetching 8k–64k tokens. Independent of the prefill curve. | ≤ 1,000 ms |

### Storage gates

| Gate | Question | Measure | Default bar |
|---|---|---|---|
| **M2 Read keep-up** | Do reads finish as fast as they are planned? | 1 − aeiou timeline lag p99 ÷ elapsed time (a missing lag makes the run INVALID, never 0) | ≥ 0.95 |
| **M3 Write absorption** | Does storage absorb new KV as fast as GPUs make it? | aeiou staging would-be drops ÷ writes | ≤ 1% |
| **M4 Read-after-write** | Is written KV there when needed? | Planned GETs minus reads aeiou completed, ÷ planned GETs. Per turn: planned GET opens minus GET opens aeiou answered "present" (aeiou's answers file), with the number and fraction of turns with misses and the worst turn. | ≤ 1% |

The report also gives aggregate read and write bandwidth, hydration p95 and storage throughput in
tokens/s (MLPerf-style headline metrics).

**Why M1.** Storage only helps if bytes arrive faster than the GPU can regenerate them. The
margin compares two times for the same tokens, so it does not depend on hit rates.

**Why M5.** M1 can pass while users wait seconds (a long prefix that is slow to recompute and slow
to fetch). M5 is an absolute budget that needs no GPU number.

**Why drops count.** A connector that cannot write fast enough skips the write; that KV is lost
and later turns recompute it. aeiou reports such staging overflow as would-be drops, so write
weakness shows up as drops (M3) and later misses (M4), not as hidden backlog.

### Verdicts

| Verdict | Meaning |
|---|---|
| PASS | Every gate passed |
| FAIL | Storage missed a gate (including staging drops while the client was healthy). The report names the failing gates |
| UNSCORED | M1 could not be scored (fewer than 100 qualifying turns); does not fail the run |
| INVALID | The client side cannot be trusted, so storage is not judged |

### Validity

A run is **INVALID** when any of these holds:

* a client headroom gate tripped (`HeadroomSampler`): CPU p95 ≥ 70%, NIC p95 ≥ 80% of line rate,
  dispatch lateness over budget, swap, or buffer exhaustion;
* results share a filesystem with POSIX data under test (`fs_separation`);
* aeiou invalidated the run because host dispatch lateness p99 exceeded its 10 ms limit.

Storage staging overflow with a healthy client is **FAIL (M3)**, never INVALID. Client problems
are never counted as storage failures.

## The answer

`sessions.sh` runs one schedule per arrival rate and reports, against live sessions:

* **Storage keeps up:** highest load where M2–M4 pass.
* **Resumes beat recompute and meet the latency budget:** highest load that passes everything.

Both are expressed as live sessions, GPUs, and GPUs per storage node; "≥" means the heaviest
load tested still passed.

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
* Turns outside the scored window (`warm` false) are not scored for M1 and M5.
* Reads of sessions on the same read shard run one after another; reads of different shards overlap.
* Host-to-GPU copies and GPUDirect paths are not measured; S3 over RDMA lands in host memory.
* LRU everywhere; production engines may retain prefixes more cleverly.
* Model geometry and GPU templates are approximations; check `models.py` against each model's
  config.json before publishing.

## Audit, clock skew and sensitivity knobs

Report the compute-independent gates first: **M5** and **M2-M4** use only storage measurements.
**M1** divides GPU recompute time from the prefill curve by hydration time, so it is curve-dependent.

* **Audit hashes.** `schedule.py` writes `working_set` (trace, unique and cloned session counts,
  unique KV blocks) and `audit` (trace, schedule and fingerprint SHA-256) to `summary.json`;
  `plan.py` copies the input hashes into `plan.json`; `runner.py host` records them, the plan and
  AST hashes and the target env file hashes in `telemetry.json`. `score.py` compares hashes that
  are present across clients and writes an `audit` section to the score JSON and `report.md`;
  a disagreement is INVALID.
* **Clock skew.** Each client samples its NTP offset (`chronyc tracking`, else
  `timedatectl timesync-status`; `unavailable` when neither works). An offset or cross-client
  spread above the limit (default 50 ms, `KVBENCH_MAX_CLOCK_SKEW_MS`) is INVALID.
* **Sensitivity knobs (defaults unchanged).** `--store-lanes N` (default 1) sets write worker
  lanes per client; `--dir-sharding hex2` (default `none`, flat) places objects in
  `<tier>/<h0>/<h1>/` from the first two hex digits of sha256(key), creating the directories with
  mkdir. Both pass through `runner.py host` and `lib.sh`.
* **Uncached NFS.** `targets/nfs-rdma-uncached.env` and `targets/nfs-tcp-uncached.env` mount with
  `lookupcache=none,actimeo=0`, so every lookup reaches the server, as an S3 HEAD does.

