# kvbench method: is this storage good enough as a KV-cache tier?

kvbench tests whether a storage system can serve as a deep KV-cache (key-value cache) tier
(behind GPU HBM, high-bandwidth memory, and host DRAM, dynamic random-access memory) for LLM
(large language model) inference, without GPUs. It drives real storage with the reads and writes a fleet of
inference servers would issue, and scores only what storage controls. **aeiou is the only workload
driver**: kvbench plans the timeline, aeiou executes it and measures it, and kvbench scores it.

## The question

A deep tier earns its place when, at a given number of **concurrent sessions**, it can

1. **deliver** a parked session's KV faster than the GPU could recompute it, and soon enough that
   the user does not wait,
2. **keep up** with the read and write traffic of the whole fleet,
3. **make new KV readable** in time for the next turn, and
4. do all of this **at a capacity larger than its own cache**.

The headline answer: **how many concurrent sessions (and GPUs) the storage supports**, and which
gate runs out first.

## Tiers and topologies

| Tier | What it is | Targets | Shared across servers? |
|---|---|---|---|
| HBM, DRAM | GPU and host memory (simulated) | – | no |
| local | NVMe (non-volatile memory express) in each GPU server | `local-nvme` | no: a session that moves to another server misses |
| shared | storage for the whole fleet | `s3-tcp`, `s3-tls`, `s3-rdma`, `nfs-rdma`, `nfs-rdma-pnfs`, `nfs-tcp`, `nfs-rdma-uncached`, `nfs-tcp-uncached` (S3 is the S3-compatible object API; NFS is the Network File System; TCP is the Transmission Control Protocol; TLS is Transport Layer Security; RDMA is remote direct memory access) | yes |

Schedules are built for one topology: `--tiers local`, `--tiers shared` or `--tiers both`
(local first, then shared). Comparing a `local` run with a `both` run of the same workload shows
the value of the shared tier.

Connector behaviour (`--preset`):

| Preset | Writes | Like |
|---|---|---|
| `write-through` (default) | every new chunk goes to the deep tiers after prefill; in `both`, to local and shared | LMCache |
| `evict-chain` | deep tiers only see what falls out of the tier above (DRAM -> local -> shared) | tiered block managers such as Dynamo KVBM (KV block manager) |

Both promote shared hits into local. `--layer-groups N` splits each chunk into N objects
(layer-wise transfer, smaller objects). Individual policies can be overridden (`--write-policy`,
`--shared-policy`, `--promote`/`--no-promote`).

A turn reuses the longest cached prefix of its context, looking in HBM, DRAM, local and shared in
that order; everything after the first miss is recomputed.

## How it works

The numbered pipeline below is the kvbench measurement flow:

```
1. ceiling (curves.sh)              aeiou ceiling probes per target at several in-flight widths,
                                     with client headroom recorded
2. demand model (schedule.py)        trace sessions; simulate HBM/DRAM/local/shared per virtual
                                     inference node -> per-host schedules (lookups, GETs, PUTs, DELETEs)
3. plan (plan.py)                    schedule -> aeiou timeline AST (abstract syntax tree): sharded read lanes with one
                                     measured group h<rid> per turn, write lane(s), one delete lane
4. run (runner.py, sessions.sh)      bin/aeiou run of each host's plan, with HeadroomSampler,
                                     fs_separation, audit hashes and a clock-offset sample -> telemetry.json
5. score and report (analyze.py)     M1-M5 from aeiou's measurements, INVALID vs FAIL, highest
                                     passing load in sessions and GPUs
```

**Measured by aeiou:** every storage operation, its latency and bytes, per-turn hydration (group
`h<rid>`), GET answers (present or missing), timeline lag, host lateness and write staging.
**Sampled by kvbench:** client CPU, NIC (network interface card) and swap (`HeadroomSampler`), and the clock offset against NTP (Network Time Protocol).
**Simulated:** GPU memory, DRAM, cache hits and session arrivals (from the trace and the GPU template).
**Looked up:** GPU prefill speed (the prefill curve), used only in M1.

### Virtual nodes and the DRAM default

The simulation runs over V virtual inference nodes (`--vnodes`), one GPU server each, independent
of how many physical client hosts run the I/O. Simulated DRAM per virtual node defaults to 2x the
GPU KV pool (the SGLang, an LLM serving runtime, host-DRAM KV tier default), clipped at 75% of the platform's physical host
DRAM:
`min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)`. The GPU KV pool is the
node's simulated HBM KV (HBM - weights - runtime reserve). Each profile stores the reference host
DRAM of that platform's 8-GPU server: 2,048 on A100-80, H100, H200, B200, B300 and
MI300X; 1,920 on GB200; 1,024 on A100-40 and MI250X; 3,840 on GH200; 2,560 on
MI325X; 3,072 on MI350X and MI355X. The GH200 3,840 figure is a modeling assumption:
8 × the GH200 superchip's up-to-480 GB LPDDR5X capacity. H100-NVL uses a modeling assumption
of 2,048, which is not an official NVIDIA HGX H100 NVL platform claim. Unit storage is
described in [kvbench/gpuprofiles/README.md](../kvbench/gpuprofiles/README.md). For example, Mixtral TP8 (tensor parallel size 8) on H100 gets 578.7 GiB, and
Mixtral TP8 on B200 gets 1,536 GiB, where the host-DRAM cap binds. `--dram-kv-gib` is the only
override and sets DRAM explicitly. Simulated DRAM is metadata only and never depends on physical
client RAM, so small clients run the same GPU-server workload; `HeadroomSampler` watches real
client headroom at run time. Because routing and tier capacities are per virtual node, the storage
operation stream is the same whether the I/O is issued by few large or many small client hosts.

### Load is concurrent sessions

In session mode (`--arrival-rate R`), sessions start as a Poisson stream and keep their real
timeline: prefill, decode, and think time between turns. Live sessions = arrival rate x session
lifetime. Each schedule is replayed at real time (speedup 1). The scored window starts after
concurrency has built up (the shorter of one mean session lifetime and half the arrival span) and
ends at the last arrival. The schedule summary reports the GPU prefill load the sessions would
need: if the peak exceeds 100%, no real fleet of that size could generate the load, and the
schedule warns.

When a rate needs more sessions than the trace has, the schedule clones trace sessions with fresh
block ids; block ids shared by several sessions (common system prompts) stay shared across clones.
`summary.json` `working_set` records the trace session count, the scheduled session count, unique
and cloned sessions, and the number of unique KV blocks.

Each live session costs the deep tiers three things: **parking capacity** (its KV held between
turns), **resume bandwidth** (reading it back) and **resume latency** (how long one resume waits).
The schedule summary gives parked KV, read and write GB/s, and resumes per second.

Rate mode (`--node-input-tps` with `sweep.sh` speedups) runs one schedule at several trace
speeds. A speedup compresses think time as well as arrivals, so it is a less faithful load axis
than concurrent sessions. At high speedups, reads on separate read lanes can also reach an object
before a late write lane has stored it; use speedup 1 for scored runs.

### One GPU server's traffic

| Operation | When | aeiou ops |
|---|---|---|
| lookup (stat / HEAD) | turn start, local first, then shared for what local lacks | `stat`, expecting ENOENT |
| GET | after lookups, for planned hits | `open` RDONLY (expecting ENOENT), `read`, `close` |
| PUT | when prefill finishes (write-through) or on eviction (evict-chain) | native: `open`/`write`/`close`; staged: `.tmp` then `rename` |
| DELETE | when a tier is over its capacity (`--local-cap-gib`, `--shared-cap-gib`) | `unlink` |

The default write style is `native`. On S3 (the S3-compatible object API), kvbench passes aeiou's `--object-direct-put` (from the
aeiou patch series), so a staged write is one PUT of the final key instead of a CopyObject plus
DELETE; the report records `object_direct_put` and `object_copy_objects`.
`--s3 async` (default for `s3-tcp`/`s3-tls`), `blocking` or `rdma` selects the S3 client mode.

### Timeline lanes

`plan.py` compiles each host's schedule into one aeiou actor with a timeline:

- **Read lanes**: sessions are sharded over `--read-lanes` lanes (default 4) by
  crc32(session id) % read_lanes. Each turn's lookups and GETs sit in one measured group `h<rid>`,
  so aeiou reports that turn's hydration time. Reads of sessions on different shards overlap; the
  shard depends only on the session id, never on the physical client count.
- **Write lane**: PUTs in scheduled order, submitted to aeiou `store` workers with
  `--store-lanes` lanes (default 1), so a slow write never delays a read.
- **Delete lane**: capacity evictions.

The timeline runs with `order: "run"`, so a GET whose open finds no object does not go on to read
a failed handle. `--dir-sharding hex2` optionally spreads objects over
`<tier>/<h0>/<h1>/` subdirectories taken from the first two hex digits of sha256(key).

## Ceiling probes

Before scored runs, `curves.sh TARGET NAME` (or `runner.py ceiling --target NAME`) runs aeiou
flat out at several in-flight widths (`WIDTHS`) with KV-sized objects, and records read and write
GB/s plus client headroom. It shows the bandwidth the clients can reach on that target, so a
client limit is not mistaken for a storage limit.

## The scorecard

All gates are computed from `telemetry.json`, which holds aeiou's report fields and per-turn results.
Reports list the compute-independent gates first: **M5** and **M2-M4** use only storage
measurements. **M1** divides GPU recompute time from the prefill curve by hydration time, so it is
curve-dependent.

### What a resuming user sees (all deep tiers together)

| Gate | Question | Measure | Default bar |
|---|---|---|---|
| **M5 Resume latency** | How long does a resume wait? | p95 hydration of warm turns fetching 8k-64k tokens. Independent of the prefill curve. If no warm turn falls in that window, M5 is `n/a` and does not fail the run. | <= 1,000 ms |
| **M1 Token-rate margin** | Is a resume faster than recompute? | For warm turns fetching >= 8,192 tokens: GPU recompute time of those tokens (prefill curve stored in the plan) / hydration time of group `h<rid>`, 5th percentile. Needs >= 100 such turns, otherwise UNSCORED. | >= 2.0x |

### Storage gates

| Gate | Question | Measure | Default bar |
|---|---|---|---|
| **M2 Read keep-up** | Do reads finish as fast as they are planned? | 1 - aeiou timeline lag p99 / elapsed time, worst client (a missing lag makes the run INVALID, never 0) | >= 0.95 |
| **M3 Write absorption** | Does storage absorb new KV as fast as GPUs make it? | aeiou staging would-be drops / (writes + drops) | <= 1% |
| **M4 Read-after-write** | Is written KV there when needed? | Planned GETs minus reads aeiou completed, / planned GETs. Per turn: planned GET opens minus GET opens aeiou answered "present" (aeiou's answers file), with the number and fraction of turns with misses and the worst turn. | <= 1% |

The report also gives aggregate read and write bandwidth, hydration p95 and storage throughput in
tokens/s. These are kvbench headline metrics. kvbench has no MLPerf Storage dependency and does
not claim MLPerf (a machine-learning benchmark suite published by MLCommons) submission
compatibility. The result JSON (JavaScript
Object Notation) still stores them under the key
`mlperf_metrics`.

**Why M5.** M1 can pass while users wait seconds (a long prefix that is slow to recompute and slow
to fetch). M5 is an absolute budget that needs no GPU number.

**Why M1.** Storage only helps if bytes arrive faster than the GPU can regenerate them. The margin
compares two times for the same tokens, so it does not depend on hit rates.

**Why drops count.** A connector that cannot write fast enough skips the write; that KV is lost
and later turns recompute it. aeiou reports such staging overflow as would-be drops, so write
weakness shows up as drops (M3) and later misses (M4), not as hidden backlog.

### Verdicts

| Verdict | Meaning |
|---|---|
| PASS | The run is valid and no gate failed. M1 may be unscored. M5 may be `n/a` when no warm turn fetches 8k-64k tokens. |
| FAIL | Storage missed a gate (including staging drops while the client was healthy). The report names the failing gates. |
| INVALID | The client side or the run's inputs cannot be trusted, so storage is not judged |
| M1 unscored | M1 could not be scored (fewer than 100 qualifying turns); does not fail the run |

### Validity

A run is **INVALID** when any of these holds:

- a client headroom gate tripped (`HeadroomSampler`): CPU p95 above 70%, NIC p95 above 80% of
  line rate, or swap activity (the dispatch-lateness and buffer-exhaustion limits are also
  evaluated when those values are recorded);
- aeiou invalidated the run because host dispatch lateness p99 exceeded its 10 ms limit;
- results share a filesystem with POSIX (local-file interface) data under test (`fs_separation`);
- aeiou timeline lag p99 is missing on a replay client, or staging telemetry is missing on a
  replay plan with writes;
- an audit hash present on several clients disagrees, or a client's storage I/O fingerprint
  differs from the schedule's (see below);
- a measured clock offset, or the spread of offsets across clients, exceeds the limit (see below).

Storage staging overflow with a healthy client is **FAIL (M3)**, never INVALID. Client problems
are never counted as storage failures.

### Audit hashes and clock skew

- **Audit hashes.** `schedule.py` writes `audit` (trace, schedule and storage I/O fingerprint
  SHA-256, the Secure Hash Algorithm 256-bit digest) to `summary.json`. `plan.py` copies the trace, schedule and summary hashes and the
  fingerprint into `plan.json`. `runner.py` records them, the plan and AST hashes, and the
  SHA-256 of the target env files named by `SHARED_TARGET` / `LOCAL_TARGET`, in
  `telemetry.json`. `score.py` compares hashes that are present across clients and writes an
  `## Audit` section to `report.md` and the score JSON. A disagreement is INVALID; hashes that
  were not recorded are not flagged.
- **Clock skew.** Each client samples its NTP offset after the run (`chronyc tracking`, else
  `timedatectl timesync-status`; `unavailable` when neither works). An offset, or the spread of
  offsets across clients, above the limit (default 50 ms, `KVBENCH_MAX_CLOCK_SKEW_MS`) is INVALID.

## The answer

`sessions.sh` runs one schedule per arrival rate and writes `runs/<prefix>-sweep.md`, which
reports the highest passing load as live sessions, GPUs, and GPUs per storage node, followed by a
table of every rate with its verdict, failing gates, M1 margin and M5 p95. "`>=`" means the
heaviest load tested still passed. `sweep.sh` produces the same summary against trace speed.

## Prefill curves

`prefillprofiles/*.json` hold T(n), the seconds one GPU server (a TP group) needs to prefill n
tokens. A curve must match the schedule's model, GPU and TP exactly; there is no fallback to
another TP. Each curve carries a `calibrated` flag that `prefill.py list` shows. The scorer does
not read this flag, so check it before relying on M1.

| Curve | Status |
|---|---|
| mixtral-8x22b, H100, TP8 | Calibrated: 32,768 tok/s from a batched vLLM measurement ([vLLM PR 9384 comment](https://github.com/vllm-project/vllm/pull/9384#issuecomment-2421448973)). The curve is linear and has no long-context attention term, so it overstates GPU speed at 64k+ tokens. That overstatement is conservative for storage, because M1 then demands a faster hydration to beat the GPU. |
| gpt-oss-120b, H100, TP1 | Calibrated from a third-party TTFT (time to first token) measurement at concurrency 1 ([Millstone AI benchmark](https://www.millstoneai.com/inference-benchmark/gpt-oss-120b-mxfp4-1x-h100-sxm), Secondary). Use only with `--tp 1` schedules. MXFP4 is the microscaling 4-bit weight format named by that benchmark. |
| dense-320k, H100, TP8 | **Not calibrated**: llm-d order-of-magnitude estimate ([latency profiles](https://github.com/llm-d/llm-d-inference-sim/blob/main/docs/latency-profiles.md)). Do not treat M1 from this curve as a measured GPU speed. Measure and fit a real curve first. |

Fit a curve from measurements with
`prefill.py fit points.csv --model M --gpu G --tp N --dtype D --source "..." --out prefillprofiles/X.json`.

## Sensitivity knobs

Two optional plan settings vary how writes and objects are laid out. Keep the defaults for scored
runs and report any deviation.

- `--store-lanes N` (default 1): write worker lanes per client.
- `--dir-sharding hex2` (default `none`, flat): two-level `<tier>/<h0>/<h1>/` directories.

Both are accepted by `plan.py`, `runner.py host` and the controller scripts (for example
`EXTRA="--dir-sharding hex2" ./sessions.sh ...`), and are recorded in `plan.json` and
`telemetry.json`.

## Assumptions and limits

- Open loop: turns arrive on the trace's clock, not when the previous answer finishes.
- Session mode clones trace sessions when a rate needs more sessions than the trace has.
- Turns outside the scored window (`warm` false) are not scored for M1 and M5.
- Reads of sessions on the same read shard run one after another; reads of different shards overlap.
- Host-to-GPU copies and GPUDirect paths are not measured; S3 over RDMA (remote direct memory
  access) lands in host memory.
- LRU (least recently used) everywhere; production engines may retain prefixes more cleverly.
- Model geometry and GPU templates are approximations; check `models.py` against each model's
  config.json before publishing.
- Size-matched B300 + pNFS replay, telemetry mapping, and acceptance bars:
  [PROOF_OF_FIDELITY.md](PROOF_OF_FIDELITY.md).
