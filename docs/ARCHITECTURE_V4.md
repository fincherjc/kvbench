# kvbench v4 architecture (Phase 1)

Status: design for the four pillars Jordan set, with the decisions he locked in:
1. The workload is fixed; benchmark clients are executors only. V virtual inference nodes are decoupled from P physical client hosts.
2. Simulated DRAM = a configurable fraction alpha of aggregate usable client RAM. HBM per virtual node comes from the GPU profile.
3. kvbench compiles execution plans that aeiou runs. Classifying write drops as FAIL lives in kvbench's scorer, so the upstream aeiou PR stays focused on S3 and S3/RDMA.
4. kvbench stays standalone for now, with no dependency on mlpstorage. The mlcommons/storage drop-in adapter comes later and plugs in through the interfaces below.

Phase 1 implements the trace adapters (kvbench/traces.py) and virtual-node tiering (kvbench/vnodes.py, optional schedule.py flags). Everything else here is the specification for later phases.

## 1. Standalone architecture and the future MLPerf boundary

    trace (any supported format)
      -> traces.py        canonical prompt-trace v1 JSONL (+ kvbench extension)
      -> schedule.py      tier simulation at virtual-node granularity -> node<p>.jsonl per physical host
      -> plan compiler    (later) schedule -> aeiou abstract / op plan, one plan per physical host
      -> executor         aeiou runner (POSIX io_uring/O_DIRECT, S3, S3/RDMA), or kvbench replay.py meanwhile
      -> telemetry        histograms + compact binary per-op log + per-second client headroom series
      -> score.py         M1-M5 gates, client-headroom validity, verdict PASS / FAIL / INVALID / UNSCORED
      -> report           kvbench report (standalone)

Boundary for the later mlcommons/storage adapter (not built, no imports):
- Inputs: the MLPerf invocation (mlpstorage <closed|open|whatif> kvcache run|datasize), its flags (--cache-dir, --results-dir, --hosts, --num-processes, --npernode, --systemname, ...) and the CLOSED locks (seed 42, 3 trials, 90 s between options). The adapter translates these into kvbench standalone arguments: trace, V, client RAM list, backend target.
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

## 3. Client-memory-scaled, shape-invariant virtual-node tiering

Definitions:
- P physical client hosts, with usable RAM R_1..R_P in GiB (--client-ram-gib "512,512" or "8x128"). Usable means MemTotal minus a fixed reserve for the OS and the benchmark.
- V virtual inference nodes (--vnodes), fixed by the workload definition.
- alpha (--dram-alpha, default 0.5).

Math:
- M = sum_p R_p, the aggregate usable client RAM.
- Total simulated DRAM KV D_total = alpha * M.
- DRAM KV per virtual node D_v = D_total / V.
- HBM KV per virtual node H_v = node_kv_capacity(gpu, model, tp): (HBM per GPU - weights per GPU - runtime reserve) * tp, i.e. one GPU server. --hbm-kv-gib overrides it.
- Local tier capacity, when used, is per virtual node (--local-cap-gib).
- Session -> virtual node: crc32(session) % V (sticky) or a seeded draw over V (random). Never routed by physical host.
- Virtual node -> physical host: v mod P (default), or an explicit map (--placement "0,0,0,0,1,1,1,1").

Why naive per-client sizing breaks invariance: if each physical client simulated one server with a cache the size of its own RAM, 2 x 512 GiB would give 2 large caches and 8 x 128 GiB would give 8 small ones. Small caches evict more, and routing spreads reuse over more caches, so storage reads and writes would depend on client shape.

Why this design is invariant: routing, tier capacities and the LRU tier simulation all run over the V virtual nodes. P only decides which node<p>.jsonl file a record is written to. So for fixed (trace, V, M, alpha, seed, tiers, policies), every storage lookup, GET, PUT and DELETE (time, virtual node, tier, block, bytes) is identical for any P and any split of M across hosts.

Outputs in virtual-node mode:
- node<p>.jsonl is physical host p. Each record has "vnode" (virtual node) and "node" (physical host).
- meta.topology and summary.topology record V, P, the RAM list, M, alpha, D_total, D_v, H_v and the placement.
- summary.storage_io_fingerprint is the SHA-256 over every storage-tier lookup/get/put/delete as (time_ms, vnode, tier, op, block, bytes), sorted. It is independent of P.

Tested: 2 x 512 GiB vs 8 x 128 GiB, and 256,128,512,128, with V=8 and alpha=0.5. The streams and fingerprints match for shared, local, both, write-through, evict-chain, random routing and rate mode.

Known follow-up for replay: replay.py prefixes local-tier keys with the physical node (a.node). When several virtual nodes share a host, local-tier keys must be prefixed by vnode instead, or colocated virtual nodes would share local objects. The schedule records vnode, so this is a replay-side change for the executor phase.

## 4. Keeping clients from becoming an artificial bottleneck

Execution:
- aeiou (Rust) executes the I/O: io_uring or O_DIRECT for POSIX, object_store for S3, cuObject for S3/RDMA.
- Pre-registered, pre-faulted, aligned buffer pools, stamped cheaply. No per-object allocation.
- Planned-time dispatch. Issue lateness is measured separately from storage service time.
- Telemetry: fixed-bucket latency histograms plus a compact binary per-op log written off the I/O path, not per-object CSV.
- Horizontal scaling without changing the workload: because of shape invariance, adding client hosts, NICs or CPUs adds headroom only.

Headroom gates, per host, per second. The proposed defaults:
- client CPU < 70%;
- NIC throughput < 80% of line rate;
- dispatch lateness p99 within budget (aeiou's 10 ms default);
- client-side in-flight caps and buffer pools not exhausted;
- no swapping.

A pre-run client ceiling test (kvbench ceiling mode against a fast target) must show each host can exceed the planned peak.

Verdicts:
1. INVALID if the run cannot be trusted: a headroom gate tripped; dispatch lateness over budget while clients were busy; clock skew or start-sync failure; results not on a separate filesystem from the data; configuration or trace/plan hash mismatch; client-side errors.
2. FAIL if storage did not hold up: write drops or staging overflow (M3); missing objects on read-after-write (M4); reads not keeping up or abandoned (M2); resume latency over budget (M5); recompute margin too small (M1); storage errors.
3. PASS otherwise. UNSCORED if there are too few qualifying turns.

Write-drop classification lives in kvbench's scorer. aeiou reports a staging overflow ("would-be drop") as invalid today. kvbench reads aeiou's report: the overflow is FAIL if the client headroom gates passed, and INVALID if the client was saturated. Storage-caused write saturation or missing objects are never INVALID. Client CPU or clock lateness is INVALID, never a storage FAIL.

## 5. Upstream aeiou PR scope (Phase 2)

- Timelines on object namespaces: lift the guard at runner/aeiou/src/main.rs:1815-1817 ("a timeline with an object namespace is not run yet"). The object transport is already reached from the timeline issue paths; add tests on MinIO.
- Direct-PUT object semantics for KV stores: PUT the final key, ranged GET, HEAD, DELETE, instead of emulating tmp + rename (CopyObject + DELETE on S3, not atomic, refused above 5 GiB).
- Multi-host checks for object namespaces.
- Optional --features cuobj with --s3 rdma: a small C++ shim over libcuobjclient (a C++ class taking a CUObjIOOps& callback table), loaded at run time so default builds need no CUDA. SigV4 signing that includes x-amz-rdma-token, x-amz-rdma-reply checking, no TCP fallback, registered buffer pools, configuration through the endpoint and CUFILE_ENV_PATH_JSON. The transport is recorded in the report.
- Not in the PR: verdict policy. That stays in kvbench.
