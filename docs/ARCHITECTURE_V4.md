# kvbench architecture

kvbench benchmarks storage as a deep KV-cache (key-value cache) tier for LLM (large language
model) inference. aeiou is the only workload
driver: kvbench compiles execution plans, `bin/aeiou` runs them and measures every operation, and
kvbench scores the measurements. S3 is the S3-compatible object API. RDMA is remote direct
memory access.

The design rests on these principles:

1. **The workload is fixed; benchmark clients only execute it.** V virtual inference nodes are
   separate from the P physical client hosts that run them.
2. **Simulated DRAM (dynamic random-access memory) is sized from the GPU server, not the client.** DRAM per virtual node is
   `min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)`, following the SGLang
   host-DRAM KV tier default of 2x the GPU KV pool and capped at 75% of the platform's host DRAM
   (section 3). The GPU KV pool is the simulated HBM (high-bandwidth memory) KV after weights and
   runtime reserve. SGLang is an LLM serving runtime. `--dram-kv-gib` is the only override.
3. **Verdict policy lives in kvbench.** kvbench's scorer decides whether a write drop, a miss or a
   client bottleneck makes a run FAIL or INVALID. The aeiou patches in `third_party/aeiou-pr/`
   only add S3 timeline, direct-PUT and S3/RDMA capabilities to aeiou.
4. **Standalone.** kvbench is a standalone tool with no dependency on MLPerf Storage
   (`mlpstorage`).

## 1. Pipeline

The pipeline below is the kvbench data flow, from a supported trace to a scored report:

```
trace (any supported format)
  -> traces.py        canonical prompt-trace v1 JSON Lines (JSON is JavaScript Object Notation; + kvbench extension)
  -> schedule.py      tier simulation at virtual-node granularity -> node<p>.jsonl per physical host
                      + summary.json (topology, working set, audit hashes, storage_io_fingerprint)
  -> plan.py          schedule -> aeiou timeline AST (abstract syntax tree; PREFIX.ast.json) + plan (PREFIX.plan.json),
                      one per physical host; plan.py fleet merges them for multi-host runs
  -> runner.py        bin/aeiou run (POSIX, the local-file interface; S3 async|blocking; S3/RDMA), ceiling probe, headroom,
                      clock-offset sample, fs_separation -> telemetry.json
  -> score.py         M1-M5 gates, validity checks (headroom, audit hashes, clock skew)
                      -> PASS / FAIL / INVALID (M1 may be unscored)
  -> analyze.py       result.json + report.md per run; sweep, compare and curve summaries
```

The controller scripts (`run.sh`, `sessions.sh`, `sweep.sh`, `curves.sh`) drive this pipeline
across the hosts in `HOSTS` through the helpers in `lib.sh`.

## 2. Normalized trace schema and adapters

Canonical form: aeiou's common prompt trace v1 (JSON Lines, one JSON object per line), extended
with a `kvbench` object.

Header: `{"aeiou_prompt_trace": 1, "source", "block_tokens", "blocks": "session"|"trace", "clock": "session"|"trace", "kvbench": {...}}`.

Request: `{"session", "node", "parent", "start_s", "service_s", "in_tokens", "out_tokens", "model", "blocks", "kvbench": {"turn", "new_blocks", "input_length", "output_length", "delay_ms" | "timestamp_s"}}`.

- `blocks`: the prompt's block ids, as prompt trace v1 defines them. Prompts share leading blocks
  as far as their ids agree.
- `kvbench.new_blocks`: the block ids the turn adds to its session's context. `schedule.py`
  replays these as `hash_ids`. Keeping both lets a canonical file round-trip exactly and still be
  read by aeiou tooling, which ignores unknown keys.
- Timing: the first turn of a session carries `timestamp_s`. Later turns carry `delay_ms`, the
  think time after the previous answer, matching AIPerf's `delay` field.

| Format | `--trace-format` | Block ids | Timing |
|---|---|---|---|
| AIPerf / Mooncake JSON Lines (JSONL; `.gz` accepted) | `aiperf`, `mooncake` | recorded `hash_ids` (per-turn deltas), kept exactly | `timestamp` / `delay`, kept exactly |
| Azure LLM Inference CSV (comma-separated values) | `azure` | synthetic, unique per request: the source records no prefix identity | `TIMESTAMP` |
| ShareGPT JSON / JSONL | `sharegpt` | synthetic, prefix-chained from conversation text; complete blocks only; tokens estimated as chars / 4 (`--chars-per-token`) | none: sessions start at 0, turns spaced by the prefill/decode model |
| AgentX JSONL | `agentx` | recorded `hash_ids` (whole prompts); `new_blocks` derived; sub-agents become sessions `"<id>/a<n>"` with `node`/`parent` | `t`; delay = `t - (previous t + api_time)` of the same agent |
| common prompt trace v1 | `prompt-trace` | `blocks` as written; kvbench fields used when present, otherwise `new_blocks` derived | `start_s`, `service_s` |

`schedule.py build --trace-format` accepts `auto|aiperf|mooncake|azure|sharegpt|agentx|prompt-trace`
(default `auto`). With `auto`, AIPerf/Mooncake input is read by `schedule.py`'s own JSONL reader;
the other formats go through `traces.py`. `traces.py convert` writes the canonical file and
records the input SHA-256 (Secure Hash Algorithm 256-bit digest), and `traces.py detect` prints the detected format.

Blocks are 512 tokens (`models.TRACE_BLOCK_TOKENS`), matching AIPerf agentic-code `hash_ids`.
A size-matched B300 + pNFS schedule is `schedule.py build --replay-preset b300-c2` (see
[PROOF_OF_FIDELITY.md](PROOF_OF_FIDELITY.md)).

## 3. GPU-server-scaled, shape-invariant virtual-node tiering

Definitions:

- **V**: virtual inference nodes (`--vnodes`), fixed by the workload definition. Virtual-node mode
  is on when `--vnodes` is given. With `--vnodes`, `--nodes` defaults to 1.
- **P**: physical client hosts (`--nodes`).
- **GPU KV pool** per virtual node, `H_v` = `(hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node`,
  or `--hbm-kv-gib`. In virtual-node mode, GPUs per node = `--tp` (tensor parallel size).

Default DRAM:

- host DRAM per virtual node = `host_dram_gib_per_8gpu` (GPU profile) x GPUs per node / 8.
- usable host DRAM per virtual node = 0.75 x host DRAM per virtual node. This conservative cap
  leaves RAM for the OS, the runtime and I/O buffers.
- DRAM per node = `min(2 x GPU KV pool, usable host DRAM per virtual node)`.
- Host DRAM stored figure per 8-GPU node: 2,048 on A100-80, H100, H200, B200, B300 and MI300X;
  1,920 on GB200; 1,024 on A100-40 and MI250X; 3,840 on GH200 (modeling assumption: 8 × the
  GH200 superchip's up-to-480 GB LPDDR5X figure); 2,560 on MI325X;
  3,072 on MI350X and MI355X. H100-NVL uses a modeling assumption of 2,048; NVIDIA
  documents H100 NVL as a 94 GB PCIe GPU, and no official HGX H100 NVL platform page states
  2 TB system memory. Sources and the GB/TB storage rule are in
  [kvbench/gpuprofiles/README.md](../kvbench/gpuprofiles/README.md).
- Examples: Mixtral TP8 on H100 gives 578.7 GiB (2 x the 289.4 GiB GPU KV pool, below the
  1,536 GiB cap). Mixtral TP8 on B200, B300 or MI300X gives 1,536 GiB, where the cap binds.

Override: `--dram-kv-gib` sets DRAM per node explicitly (the only DRAM override).

Simulated DRAM is metadata for the tier simulation only. It never depends on the RAM of the
physical clients, so small clients run the same GPU-server workload, and `schedule.py` emits no
client-RAM warning. `HeadroomSampler` monitors real client RAM pressure (swap), CPU and NIC (network interface card)
headroom at run time.

Other tier rules:

- HBM KV per virtual node `H_v` = `node_kv_capacity(gpu, model, tp)`, or `--hbm-kv-gib`.
- Local tier capacity, when used, is per virtual node (`--local-cap-gib`).
- Shared tier capacity is for the whole fleet (`--shared-cap-gib`; 0 = unlimited).
- Session -> virtual node: `crc32(session) % V` (sticky) or a seeded draw over V (random).
  Sessions are never routed by physical host.
- Virtual node -> physical host: `v mod P` (default), or an explicit map
  (`--placement "0,0,1,1,..."` with V host indices; every host must get at least one node).

Why sizing per physical client would break invariance: if each physical client simulated one
server with a cache the size of its own RAM, a few large clients and many small clients would
simulate different numbers of caches of different sizes. Small caches evict more, and routing
spreads reuse over more caches, so storage reads and writes would depend on the client shape.

Why this design is invariant: routing, tier capacities and the LRU (least recently used) tier simulation all run over
the V virtual nodes. P only decides which `node<p>.jsonl` file a record is written to. So for a
fixed (trace, V, GPU server, seed, tiers, policies), every storage lookup, GET, PUT and DELETE
(time, virtual node, tier, block, bytes) is identical for any P.

Outputs in virtual-node mode:

- `node<p>.jsonl` is physical host p. Each record has `vnode` (virtual node) and `node`
  (physical host).
- `meta.topology` and `summary.topology` record V, P, `H_v`, the DRAM multiplier, host DRAM,
  the KV-pool and host-cap terms, `D_v`, the placement and `vnodes_per_host`.
- `summary.storage_io_fingerprint` is the SHA-256 over every storage-tier lookup, GET, PUT and
  DELETE as `(time_ms, vnode, tier, op, block, bytes)`, sorted. It is independent of P.
- `summary.working_set` records `trace_sessions`, `sessions`, `unique_sessions`,
  `cloned_sessions` and `unique_blocks`.
- `summary.audit` records `trace_sha256`, `schedule_sha256` (over the `node<N>.jsonl` files in
  node order) and `storage_io_fingerprint`.

Without `--vnodes`, `schedule.py` runs in a per-client mode where each of the `--nodes` clients
simulates its own share of the fleet (`--hosts`, `--fleet-gpus` or `--gpus-per-node`). In that
mode `--nodes` defaults to 6, the simulated caches depend on the client count, and no
fingerprint is written. With `--vnodes`, `--nodes` defaults to 1. Use `--vnodes` for
shape-invariant workloads.

Local-tier keys: `plan.py` names local objects `v<vnode>_b<block>_s<shard>`, so virtual nodes
placed on the same host never share local objects. Shared-tier objects are `b<block>_s<shard>`.
Each tier lives under its own directory (`local/`, `shared/`), so two POSIX (local-file interface) tiers can share a
root without colliding.

`schedule.py remap --src DIR --targets N --out DIR` redistributes a shared-tier schedule over a
different number of client files and updates `audit.schedule_sha256`.

## 4. Execution plan

`plan.py` builds one aeiou actor whose timeline has lanes by role:

- **Read lanes.** Sessions are sharded over `--read-lanes` lanes (default 4) by
  `crc32(session id) % read_lanes`, independent of the physical client count. At each turn, the
  lookups (`stat`, expecting ENOENT) and GETs (`open` RDONLY expecting ENOENT, `read`, `close`)
  sit inside one measured group `"h<rid>"`, so aeiou reports that turn's hydration time.
- **Write lane.** PUTs at their scheduled times. `--write-style native` (the default) writes the
  final object directly (`open`/`write`/`close`, one PUT on S3). `--write-style staged` writes a
  `.tmp` object and renames it; on S3, kvbench passes `--object-direct-put`, so a staged write is
  still one PUT of the final key.
- **Delete lane.** Capacity evictions (`unlink`) at the record's `del_t_ms`.

Writes are submitted to aeiou `store` workers with `--store-lanes` lanes (default 1, so writes
stay serialized). The workers' staging buffer holds submitted writes until they complete; past
its capacity aeiou records a would-be drop, which M3 scores. The default staging capacity is the
node's simulated DRAM KV tier, but never less than the largest single store submission plus one
object. `--staging-bytes` sets it explicitly.

`--dir-sharding hex2` (default `none`, a flat layout) places objects at
`<tier>/<h0>/<h1>/<run_id>_<key>.<ext>`, where `h0` and `h1` are the first two hex digits of
sha256(key). aeiou does not create parent directories on open, so the plan creates the directory
levels with `mkdir` (accepting EEXIST) through helper namespaces. `mkdir` sends nothing on S3.

The timeline runs with order `"run"`, so a GET whose open finds no object does not continue with a
read on the failed handle. A small seed object is written and checked before the lanes start, so
the order log exists before any expected ENOENT can arrive. Times are divided by `--speedup`.
`plan.py cleanup` and `plan.py prepopulate` build untimed plans that delete or write every object
the schedule names.

## 5. Execution

`runner.py` has four subcommands:

- `run`: run a compiled plan on one host with explicit `--endpoint NS=DIR|s3://bucket/prefix`.
- `host`: compile this host's `node<N>.jsonl` slice for the targets named by `SHARED_TARGET` /
  `LOCAL_TARGET`, then run it. The controller scripts call this.
- `ceiling`: a flat-out write/read/delete probe at a given width, with headroom recorded.
- `clean`: empty this host's POSIX target roots.

During a run, `runner.py`:

- passes `--cache direct` when a POSIX target used by the plan has `FS_DIRECT=1` (all shipped
  POSIX targets do), so every POSIX open uses O_DIRECT (the open flag that bypasses the page cache);
- uses `--posix io_uring` when a run mixes POSIX and asynchronous S3 namespaces;
- always passes `--object-direct-put` for S3 namespaces and `--on-certain-failure continue`, so
  aeiou counts staging would-be drops over the whole replay instead of stopping at the first;
- runs `HeadroomSampler` (CPU from `/proc/stat`, NIC bytes from `/proc/net/dev`, swap from
  `/proc/vmstat`, every 0.5 s);
- checks that the results directory is on a different filesystem (`st_dev`) from every POSIX data
  directory (`fs_separation`);
- samples the clock offset against NTP (Network Time Protocol; `chronyc tracking`, else `timedatectl timesync-status`;
  `unavailable` when neither works);
- decodes per-turn hydration from the measured groups `h<rid>` and per-turn GET answers from
  aeiou's answers file (`order/*.answers`: path XXH3-64, issued/done time, op kind, present flag),
  matched to planned GET opens by path and order.

It writes `telemetry.json`, which records aeiou's report fields, bytes, timeline lag, lateness,
staging, turns, headroom, `fs_separation_ok`, `clock_skew`, `store_lanes`, `dir_sharding`,
`object_direct_put`, `object_copy_objects`, and an `audit` block with the trace, schedule,
summary, plan and AST hashes, the storage I/O fingerprint and the target env file hashes.

**Multiple physical clients** (`lib.sh` `run_all`, `HOSTS` > 1): every host compiles all P client
slices and merges them with `plan.py fleet` into one fleet abstract. Each host runs `bin/aeiou` as
rank i with `--ranks P --rank i --coordinator HOST:PORT`, with the coordinator on `HOSTS[0]`
(`KVBENCH_COORDINATOR` / `KVBENCH_COORD_PORT` override). aeiou's coordinator releases all ranks at
one start gate. Only rank 0 prepares (`--clean-namespaces`) the namespace roots, so no client
empties the shared tier under another; each client empties its own local tier beforehand
(`runner.py clean --tier local`). `--read-only` passes `--no-clean`. Rank 0 reads its own metrics
from `this_host` in the merged `report.json`; other ranks read `rank-<R>.report.json`. With one
host, no fleet flags are passed. Multi-rank runs share one results directory
(`KVBENCH_RESULTS`, default `/dev/shm/kvbench-results`), which must be on a filesystem every
client shares and that is separate from the data.

## 6. Keeping clients from becoming an artificial bottleneck

Execution:

- aeiou (Rust) executes the I/O: io_uring or O_DIRECT for POSIX, `object_store` for S3,
  cuObject for S3/RDMA.
- aeiou dispatches operations at their planned times and measures issue lateness separately from
  storage service time.
- Horizontal scaling without changing the workload: because of shape invariance, adding client
  hosts, NICs or CPUs adds headroom only.

Headroom gates, per host (`headroom.py`):

- client CPU p95 <= 70%;
- NIC throughput p95 <= 80% of line rate;
- no swap-in/out during the run;
- the client dispatch-lateness (fraction <= 1%, p95 <= 50 ms) and buffer-exhaustion limits are
  evaluated when those fields are recorded. `runner.py` does not record them, so in normal runs
  they stay at zero. aeiou's own host lateness p99 limit of 10 ms is checked separately.

Ceiling probes (`curves.sh`, `runner.py ceiling`) show the bandwidth the clients can reach flat
out on each target, with headroom recorded, so a client limit is not mistaken for a storage limit.

## 7. Scoring and verdicts

Gates, from `telemetry.json` (`score.py`):

- **M5**: p95 hydration of warm turns fetching 8k-64k tokens <= 1,000 ms. Compute-independent.
  If no warm turn falls in that window, M5 is `n/a` and does not fail the run.
- **M2**: 1 - aeiou timeline lag p99 / elapsed time >= 0.95 (worst client). A missing lag p99 on a
  replay client makes the run INVALID. Compute-independent.
- **M3**: aeiou staging would-be drops / (writes + drops) <= 1%. A plan with writes but no staging
  telemetry is INVALID. Compute-independent.
- **M4**: (planned GETs - reads aeiou completed) / planned GETs <= 1%. A GET whose open finds no
  object is never read. Per turn, `score.py` reports turns with misses, their fraction and the
  worst turn, from the answers file. Compute-independent.
- **M1**: p5 of recompute time / hydration time over warm turns fetching >= 8,192 tokens.
  Recompute comes from the prefill curve stored in the plan. Fewer than 100 such turns: M1 is
  `unscored`. Curve-dependent.

Audit: `score.py` compares the storage I/O fingerprint and the trace, schedule and summary hashes
across clients, compares each client's fingerprint with the schedule summary's, and compares the
target env file hashes per tier. A hash is compared only where it is present.

Clock skew: a client whose absolute NTP offset exceeds the limit, or a spread between clients'
offsets above the limit, is INVALID. The default limit is 50 ms (`KVBENCH_MAX_CLOCK_SKEW_MS`).
Missing or unavailable samples are never flagged.

Verdicts:

1. **INVALID** if the run cannot be trusted: a client headroom gate tripped; aeiou host dispatch
   lateness p99 over its 10 ms limit; results on the same filesystem as the POSIX data
   (`fs_separation`); aeiou timeline lag p99 missing on a replay client; staging telemetry missing
   on a plan with writes; an audit hash mismatch; or clock skew over the limit.
2. **FAIL** if the run is valid and storage missed a gate: write drops (M3), read-after-write
   misses (M4), reads not keeping up (M2), resume latency over budget (M5), or recompute margin
   too small (M1).
3. **PASS** otherwise. An unscored M1 does not fail the run. An M5 status of `n/a` does not
   fail the run.

Write drops are classified by kvbench's scorer. aeiou reports a staging overflow (a would-be
drop) by exiting non-zero; `runner.py` keeps the completed run and its staging telemetry, and the
overflow becomes an M3 result. A storage-caused write overflow or missing objects is never
INVALID. Client saturation or clock problems are INVALID, never a storage FAIL.

## 8. aeiou patches kvbench relies on

The patches in `third_party/aeiou-pr/` extend upstream aeiou (base commit
[`fb85f5a6`](https://github.com/FileSystemGuy/aeiou/commit/fb85f5a6)):

- `0001`: timeline execution on S3 object namespaces, with the object runtime warmed before the
  timeline starts.
- `0002`: `--object-direct-put` for direct-PUT object semantics on KV writes. A staged write
  (`.tmp` + rename) becomes one PUT of the final key instead of CopyObject + DELETE. The report
  records `object_direct_put` and `object_copy_objects`.
- `0003`: optional `--features cuobj` with `--s3 rdma`. A small C shim over `libcuobjclient` is
  loaded at run time, so default builds need no CUDA (Compute Unified Device Architecture). Requests are SigV4-signed (AWS Signature
  Version 4) with `x-amz-rdma-token`, the `x-amz-rdma-reply` header is checked, there is no TCP
  fallback, and buffers come from registered pools. TCP is the Transmission Control Protocol. kvbench selects the cuObject JSON (JavaScript Object Notation) file
  through `CUOBJ_ENV_PATH_JSON`. NVIDIA's cuObject client notes say the client does not use
  `CUFILE_ENV_PATH_JSON` for configuration-file selection.

Verdict policy is not part of the patches; it stays in kvbench.
