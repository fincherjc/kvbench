# kvbench architecture

Status: implemented. aeiou is the only workload driver. The legacy Python I/O path (replay.py,
backends.py, curve.py, rdma_check.py, aeiou_exec.py, the boto3 target) has been removed.
The design follows four pillars:
1. The workload is fixed; benchmark clients are executors only. V virtual inference nodes are decoupled from P physical client hosts.
2. Simulated DRAM per node = min(2 x GPU KV pool, 75% of the platform's host DRAM `host_dram_gib_per_8gpu` scaled by GPUs per node / 8), the SGLang 2x KV pool standard (see section 3). --dram-kv-gib is the only override.
3. kvbench compiles execution plans that aeiou runs. Classifying write drops as FAIL lives in kvbench's scorer, so the upstream aeiou PR stays focused on S3 and S3/RDMA.
4. kvbench stays standalone for now, with no dependency on mlpstorage. The mlcommons/storage drop-in adapter comes later and plugs in through the interfaces below.


## 1. Standalone architecture and the future MLPerf boundary

    trace (any supported format)
      -> traces.py        canonical prompt-trace v1 JSONL (+ kvbench extension)
      -> schedule.py      tier simulation at virtual-node granularity -> node<p>.jsonl per physical host
      -> plan.py          schedule -> aeiou timeline AST (PREFIX.ast.json) + plan (PREFIX.plan.json), one per physical host
      -> runner.py        bin/aeiou run (POSIX, S3 async|blocking, S3/RDMA), ceiling probe, headroom, fs_separation
      -> telemetry        telemetry.json: aeiou report fields, per-turn hydration from measured groups h<rid>, headroom
      -> score.py         M1-M5 gates, client-headroom validity, verdict PASS / FAIL / INVALID / UNSCORED
      -> report           kvbench report (standalone)

Boundary for the later mlcommons/storage adapter (not built, no imports):
- Inputs: the MLPerf invocation (mlpstorage <closed|open|whatif> kvcache run|datasize), its flags (--cache-dir, --results-dir, --hosts, --num-processes, --npernode, --systemname, ...) and the CLOSED locks (seed 42, 3 trials, 90 s between options). The adapter translates these into kvbench standalone arguments: trace, V, P, backend target.
- Outputs: the MLPerf result tree option_O/trial_T/rank_N/kvcache_results_*.json, plus summary.json and metadata.json, with the existing headline fields (aggregate read/write bandwidth, device read/write p95, storage throughput). kvbench adds verdict, gates, topology and fingerprints as extra fields.
- The adapter only translates and packages. Workload definition, execution, scoring and verdicts stay in kvbench, so standalone and MLPerf runs score identically.

## 2. Normalized trace schema and adapters

Canonical form: aeiou's common prompt trace v1 (aeiou workloads/kvcache/lmcache-local-disk/kit/prompt_trace.py), extended.

Header: {"aeiou_prompt_trace": 1, "source", "block_tokens", "blocks": "session"|"trace", "clock": "session"|"trace", "kvbench": {...}}.

Request: {"session", "node", "parent", "start_s", "service_s", "in_tokens", "out_tokens", "model", "blocks", "kvbench": {"turn", "new_blocks", "input_length", "output_length", "delay_ms" | "timestamp_s"}}.
- blocks: the prompt's block ids, as prompt trace v1 defines them. Prompts share leading blocks as far as their ids agree.
- kvbench.new_blocks: the block ids the turn adds to its session's context. This is what schedule.py replays as hash_ids. Keeping both lets a canonical file round-trip exactly and still be read by aeiou tooling, which ignores unknown keys.
- Timing: the first turn of a session carries timestamp_s. Later turns carry delay_ms, the think time after the previous answer, matching AIPerf's delay field.

| Format | --trace-format | Block ids | Timing |
|---|---|---|---|
| AIPerf / Mooncake JSONL (.gz ok) | aiperf, mooncake | recorded hash_ids (deltas), kept exactly | timestamp / delay, kept exactly |
| Azure LLM Inference CSV | azure | synthetic, unique per request: the source records no prefix identity | TIMESTAMP |
| ShareGPT JSON / JSONL | sharegpt | synthetic, prefix-chained from conversation text; complete blocks only; tokens estimated as chars / 4 | none: sessions start at 0, turns spaced by the prefill/decode model |
| AgentX JSONL | agentx | recorded hash_ids (whole prompts); new_blocks derived; sub-agents become sessions "<id>/a<n>" with node/parent, as aeiou kit/read_agentx.py numbers them | t; delay = t - (previous t + api_time) of the same agent |
| common prompt trace v1 | prompt-trace | blocks as written; kvbench fields used when present, otherwise new_blocks derived | start_s, service_s |

schedule.py build gains --trace-format auto|aiperf|mooncake|azure|sharegpt|agentx|prompt-trace (default auto). AIPerf/Mooncake input still goes through the original reader, so existing invocations produce byte-identical schedules (tested against baseline commit 23f46b1). traces.py convert writes the canonical file and records the input SHA-256.

## 3. GPU-server-scaled, shape-invariant virtual-node tiering

Definitions:
- V virtual inference nodes (--vnodes), fixed by the workload definition. Virtual-node mode is on when --vnodes is given.
- P physical client hosts (--nodes). With --vnodes the default is P = 1.
- GPU KV pool per virtual node H_v = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node. H100 80 GiB, B200 180 GiB.

Default DRAM (the same rule in legacy mode):
- host DRAM per virtual node = host_dram_gib_per_8gpu (GPU profile) x GPUs per node / 8.
- usable host DRAM per virtual node = 0.75 x host DRAM per virtual node (conservative cap; leaves RAM for the OS, runtime and I/O buffers).
- DRAM per node = min(2 x GPU KV pool, usable host DRAM per virtual node), the SGLang 2x KV pool standard clipped at 75% of host DRAM.
- Host DRAM per 8-GPU node: 2048 GiB on A100-80, H100, H100-NVL, H200, B200, B300, MI300X; 1920 GiB on GB200;
  1024 GiB on A100-40 and MI250X; 3840 GiB on GH200; 2560 GiB on MI325X; 3072 GiB on MI350X/MI355X.

Override:
- --dram-kv-gib sets DRAM per node explicitly (the only DRAM override).

Simulated DRAM is metadata for the tier simulation only. It never depends on the RAM of the
physical clients, so small clients run the same GPU-server workload and schedule.py emits no
client-RAM warning. HeadroomSampler monitors real client RAM, CPU and NIC headroom at runtime.

Other tier rules:
- HBM KV per virtual node H_v = node_kv_capacity(gpu, model, tp), or --hbm-kv-gib.
- Local tier capacity, when used, is per virtual node (--local-cap-gib).
- Session -> virtual node: crc32(session) % V (sticky) or a seeded draw over V (random). Never routed by physical host.
- Virtual node -> physical host: v mod P (default), or an explicit map (--placement "0,0,0,0,1,1,1,1").

Why naive per-client sizing breaks invariance: if each physical client simulated one server with a cache the size of its own RAM, 2 x 512 GiB would give 2 large caches and 8 x 128 GiB would give 8 small ones. Small caches evict more, and routing spreads reuse over more caches, so storage reads and writes would depend on client shape.

Why this design is invariant: routing, tier capacities and the LRU tier simulation all run over the V virtual nodes. P only decides which node<p>.jsonl file a record is written to. So for fixed (trace, V, GPU server, seed, tiers, policies), every storage lookup, GET, PUT and DELETE (time, virtual node, tier, block, bytes) is identical for any P.

Outputs in virtual-node mode:
- node<p>.jsonl is physical host p. Each record has "vnode" (virtual node) and "node" (physical host).
- meta.topology and summary.topology record V, P, H_v, the DRAM multiplier, host DRAM, the KV-pool and host-cap terms, D_v and the placement.
- summary.storage_io_fingerprint is the SHA-256 over every storage-tier lookup/get/put/delete as (time_ms, vnode, tier, op, block, bytes), sorted. It is independent of P.

Tested: P=2 vs P=8 physical clients (and an explicit 4-host placement) with V=8. The streams and fingerprints match for shared, local, both, write-through, evict-chain, random routing and rate mode.

Local-tier keys: plan.py names local objects v<vnode>_b<block>_s<shard>, so virtual nodes colocated on one host never share local objects. Shared-tier objects are b<block>_s<shard>. Tested in test_05_plan_vnode_local_key_isolation, and shape invariance is tested end to end through bin/aeiou (illustrative P=2 vs P=8 physical clients).

## 3a. Execution plan and scoring from aeiou

plan.py builds one aeiou actor whose timeline has one lane per role:
- read lanes: sessions sharded over --read-lanes lanes (default 4) by crc32(session id) % read_lanes, independent of the physical client count; at each turn, lookups (stat, expecting ENOENT) and GETs, inside one measured group "h<rid>", so aeiou reports that turn's hydration time;
- write lane: PUTs at their scheduled times (native, or staged .tmp + rename; S3 staged writes use --object-direct-put);
- delete lane: capacity evictions.
Writes and deletes stay on one lane each. One lane per session for both reads and writes pushed aeiou's host lateness p99 past its 10 ms validity limit on S3 (12-21 ms on the MinIO test); sharding reads and writes per session gave 3-8 ms at 3-8 shards. Sharding only the reads keeps p99 near 0.01 ms and lets reads of different shards overlap (aeiou's answers file shows up to 3 read-side ops in flight with 4 read lanes, and never more than 1 with one read lane).
The timeline runs with order "run" so a GET that finds no object does not continue with a read on the failed handle. A seed object is written first to work around an aeiou 0.9 bug where an early ENOENT arrives before the order log exists.

runner.py runs the AST, samples headroom, checks that results and data are on different filesystems, and writes telemetry.json. POSIX targets with FS_DIRECT=1 (all shipped POSIX targets) make runner.py pass --cache direct, so every POSIX open uses O_DIRECT. runner.py always passes --on-certain-failure continue, so aeiou counts staging would-be drops over the whole replay instead of stopping at the first one.

Multiple physical clients (lib.sh run_all, HOSTS > 1): every host compiles all P client slices and merges them with plan.py fleet into one fleet abstract; each host runs bin/aeiou as rank i with --ranks P --rank i --coordinator HOST:PORT, with the coordinator on HOSTS[0] (KVBENCH_COORDINATOR / KVBENCH_COORD_PORT override). aeiou lets only rank 0 prepare (--clean-namespaces) the namespace roots, so shared tiers are not wiped by other ranks; each client empties its own local tier beforehand (runner.py clean --tier local); --read-only passes --no-clean. Rank 0 reads its own metrics from this_host in the merged report.json, other ranks from rank-<R>.report.json. With one host, no fleet flags are passed.

score.py, from telemetry only:
- M1: p5 of recompute_ms / hydration_ms over warm turns fetching >= 8192 tokens; recompute comes from the prefill curve stored in the plan. Fewer than 100 such turns: UNSCORED.
- M5: p95 hydration of warm turns fetching 8k-64k tokens <= 1000 ms.
- M4: planned GETs minus reads aeiou completed, over planned GETs <= 1%. A GET whose open finds no object is never read. Per turn, runner.py matches planned GET opens to aeiou's answers file (order/*.answers: path XXH3-64, issued/done time, op kind, present flag) by path and order, and score.py reports turns with misses, their fraction, and the worst turn.
- M2: 1 - aeiou timeline lag p99 / elapsed time, keep-up >= 0.95 (worst client); a missing lag p99 on a replay client makes the run INVALID.
- M3: aeiou staging would-be drops / (writes + drops) <= 1%; staging overflow on a healthy client is FAIL, and a plan with writes but no staging telemetry is INVALID.
- INVALID: headroom gate tripped, fs_separation failed, or aeiou invalidated the run for host lateness. FAIL: a storage gate missed while the client was healthy.

## 4. Keeping clients from becoming an artificial bottleneck

Execution:
- aeiou (Rust) executes the I/O: io_uring or O_DIRECT for POSIX, object_store for S3, cuObject for S3/RDMA.
- Pre-registered, pre-faulted, aligned buffer pools, stamped cheaply. No per-object allocation.
- Planned-time dispatch. Issue lateness is measured separately from storage service time.
- Telemetry: fixed-bucket latency histograms plus a compact binary per-op log written off the I/O path, not per-object CSV.
- Horizontal scaling without changing the workload: because of shape invariance, adding client hosts, NICs or CPUs adds headroom only.

Headroom gates, per host (implemented in headroom.py):
- client CPU < 70%;
- NIC throughput < 80% of line rate;
- client dispatch lateness fraction <= 1% and p95 <= 50 ms (aeiou's own host lateness p99 limit of 10 ms is checked separately);
- client-side in-flight caps and buffer pools not exhausted;
- no swapping.

A pre-run client ceiling test (kvbench ceiling mode against a fast target) must show each host can exceed the planned peak.

Verdicts:
1. INVALID if the run cannot be trusted: a client headroom gate tripped (CPU p95, NIC p95, dispatch lateness fraction or p95, swap, buffer exhaustion); aeiou host dispatch lateness p99 over its 10 ms limit; results not on a separate filesystem from the POSIX data (fs_separation); aeiou timeline lag p99 missing on a replay client; staging telemetry missing on a plan with writes. kvbench records audit hashes (trace, schedule, summary, target env files, storage_io_fingerprint) and a per-client NTP clock-offset sample; score.py marks a run INVALID when a hash present on several clients disagrees, or when a measured clock offset (or the spread across clients) exceeds the limit (default 50 ms, KVBENCH_MAX_CLOCK_SKEW_MS). Missing hashes or unavailable clock tools are never flagged.
2. FAIL if storage did not hold up: write drops or staging overflow (M3); missing objects on read-after-write (M4); reads not keeping up or abandoned (M2); resume latency over budget (M5); recompute margin too small (M1); storage errors.
3. PASS otherwise. UNSCORED if there are too few qualifying turns.

Write-drop classification lives in kvbench's scorer. aeiou reports a staging overflow ("would-be drop") as invalid today. kvbench reads aeiou's report: the overflow is FAIL if the client headroom gates passed, and INVALID if the client was saturated. Storage-caused write saturation or missing objects are never INVALID. Client CPU or clock lateness is INVALID, never a storage FAIL.

## 5. Upstream aeiou PR scope (Phase 2)

- Timelines on object namespaces: lift the guard at runner/aeiou/src/main.rs:1815-1817 ("a timeline with an object namespace is not run yet"). The object transport is already reached from the timeline issue paths; add tests on MinIO.
- Direct-PUT object semantics for KV stores: PUT the final key, ranged GET, HEAD, DELETE, instead of emulating tmp + rename (CopyObject + DELETE on S3, not atomic, refused above 5 GiB).
- Multi-host checks for object namespaces.
- Optional --features cuobj with --s3 rdma: a small C++ shim over libcuobjclient (a C++ class taking a CUObjIOOps& callback table), loaded at run time so default builds need no CUDA. SigV4 signing that includes x-amz-rdma-token, x-amz-rdma-reply checking, no TCP fallback, registered buffer pools, configuration through the endpoint and CUFILE_ENV_PATH_JSON. The transport is recorded in the report.
- Not in the PR: verdict policy. That stays in kvbench.
