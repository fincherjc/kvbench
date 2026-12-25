# Proof of Fidelity: kvbench against B300 + NFSv4.2 RDMA pNFS inference

This document records the empirical I/O of a real 8× B300 inference node writing and reading a
shared 3-node NFSv4.2 RDMA pNFS KV tier, then maps each observed invariant onto kvbench. It states
what matches 1:1, what still diverges and why, and the exact command plus pass/fail bars for a
size-matched storage replay.

kvbench does not run GPUs or vLLM. A fidelity pass means the storage stream (object size, O_DIRECT
1 MiB RPCs, staged rename writes, unlimited-capacity zero deletes, evict-chain fill-then-read,
cross-replica reuse) matches the lab telemetry. Token throughput, TTFT, and prompt-cache hit rate
are inference-engine results; they are cited here as ground truth for the *workload that produced
the I/O*, not as kvbench outputs.

## 1. Empirical ground truth

### 1.1 Hardware and software

| Item | Value |
|---|---|
| GPUs | 8× NVIDIA B300 SXM6 |
| Host DRAM | 2.0 TiB |
| Engine | vLLM with hierarchical KV offload (`TieringOffloadingSpec`) |
| Model | 2× TP4 `nvidia/Llama-3.1-Nemotron-70B-Instruct-HF` |
| Dataset | Weka AgentX agentic-code traces via AIPerf |
| Load | closed-loop concurrency 128, `benchmark_duration` 1800 s, seed 42 |
| Shared tier | 3-node NFSv4.2 RDMA pNFS file server (`LAYOUT_NFSV4_1_FILES`) |
| Mount | `/mnt/pnfs`, NFSv4.2, `proto=rdma`, `port=20049`, `rsize=wsize=1048576`, `nconnect=1`, `hard` |
| Example export | `<nfs-server>:/kv-export` |

Size-matched capacities for the golden tier-C runs: 800 GiB HBM per replica
(`--kv-cache-memory 200G` × 4 GPUs) and 400 GiB DRAM per replica. 400 GiB / 20 MiB = 20,480
rank objects.

A separate six-round A/B/C consistency sweep used 256 GiB DRAM/replica. That sweep is **not**
size-matched to the golden runs and is cited only for run-to-run variance.

### 1.2 Size-matched golden runs

| Run | Output tok/s | req/s | p95 TTFT | Prompt cache | Requests | Errors | vLLM pNFS read / write | R:W |
|---|---|---|---|---|---|---|---|---|
| Baseline Run (`C-ref-1`) | 890.63 | 1.315 | 26.07 s | 88.62% | 2,419 | 0 | 10,060.7 / 6,094.8 GiB | 1.65:1 |
| Instrumented Run (`C-ref-2`) | 962.98 (+8.1% vs `C-ref-1`) | 1.378 | 24.02 s | 92.03% | 2,536 | 1 `ServerDisconnectedError` | 11,416.2 / 6,346.6 GiB | 1.80:1 |

`C-ref-1` server-side 10-minute telemetry peaks: 7.86 GiB/s read / 3.01 GiB/s write
(11,069.4 / 6,717.4 GiB total). Server-side read total is ~10% above vLLM's client-side byte
count on `C-ref-1`.

`C-ref-2` client NFS counters (`mountstats` after − before) close that gap: applications read
11,443.07 GiB via O_DIRECT (1.6 MiB normal) and wrote 6,394.49 GiB via O_DIRECT (0 normal).
That is +0.24% read and +0.75% write versus vLLM's own pNFS accounting. The `C-ref-1` server-side
gap was not client page-cache re-reads or writeback. Zero retransmissions and zero READ/WRITE
errors.

### 1.3 Client NFS invariants (`C-ref-2`, `mountstats` deltas)

Mount:

```
vers=4.2,rsize=1048576,wsize=1048576,hard,proto=rdma,nconnect=1,port=20049
NFSv4 capability: pnfs=LAYOUT_NFSV4_1_FILES
```

Attribute cache on the live mount was the kernel default (`acregmin=3,acregmax=60,acdirmin=30,acdirmax=60`),
not `lookupcache=positive,actimeo=1`.

| Invariant | Measurement |
|---|---|
| O_DIRECT | 100% of `C-ref-2` payload bytes |
| Object size | 6,866,033,704,960 B / 20 MiB = **327,398** objects written |
| RPC size | mean 1,024.35 kB/op read and 1,024.36 kB/op write (`nfsiostat`) |
| RPCs per object | 20 × 1 MiB; WRITE delta 6,547,960 ≈ 327,398 × 20 |
| Staged write | OPEN = COMMIT = SETATTR = LAYOUTCOMMIT = LAYOUTRETURN = RENAME = **327,398** |
| Deletes | REMOVE delta **0** (`C-ref-1` had 2) |
| Reads | ~585,885 objects (11,717,732 × 1 MiB READ RPCs) |
| Metadata | LOOKUP 1,801,833 (458,550 ENOENT, 25.4%); ACCESS 1,142,605; CLOSE = GETDEVICEINFO = 913,315 |
| OPEN_NOATTR | 585,917 (matches object reads) |

**Object geometry.** Llama-3.1-70B-class BF16 KV is 320 KiB/token
(`2 × 80 layers × 8 KV heads × 128 × 2 bytes`). A 256-token chunk is 80 MiB. TP=4 stores one
20 MiB file per rank. 20 MiB is **not** an unsplit whole-chunk object: an 80 MiB file would have
been ~81,850 writes, and 400 GiB DRAM would hold 5,120 such chunks, not 20,480.

### 1.4 Two-phase timeline and 5 s micro-bursts

From `C-ref-2` `nfsiostat` (5 s samples), phases as elapsed time from run start:

| Phase | Window | Duration | Bytes | 5 s peak |
|---|---|---|---|---|
| Warmup | `T+0:00`–`T+16:20` | ~16 min (979.7 s) | write-only: 2,489.8 GiB written, 5.55 GiB read | 7.91 GiB/s write (8,094 ops/s) |
| Profiling | `T+16:20`–`T+47:00` | ~30 min (1,840.0 s) | 11,441.5 GiB read / 3,907.0 GiB written | 15.03 GiB/s read (15,386 ops/s); 7.72 GiB/s write |

Profiling 5 s read peak is 1.91× the `C-ref-1` server-side 10-minute read peak (7.86 GiB/s).
Profiling 5 s write peak is 2.63× the `C-ref-1` server-side 10-minute write peak (3.01 GiB/s).
A replay scored only on 10-minute averages will miss the burst envelope the file servers
actually saw.

Warmup writes ≈ 2,490 GiB sit next to fleet HBM+DRAM capacity 2 × (800 + 400) = 2,400 GiB. That
is the signature of hierarchical offload: HBM and DRAM fill first, then overflow cascades to
pNFS. Write-through would have written unique KV to pNFS during the fill, not waited for the
upper tiers to spill.

### 1.5 Latency versus queueing

Wire RTT stayed clean: read p50 3.80 ms / p95 9.92 ms / max 27.65 ms; write p50 10.01 ms /
p95 69.83 ms / max 162.11 ms. Client RPC queueing drove tail execute latency: read exe p95
380.0 ms / max 1,199.5 ms; write exe p95 212.0 ms / max 1,278.5 ms. Worst stall ≈ `T+45:00`
(~45 min into the run) with >1.1 s queues. `nconnect=1` means one RDMA connection's RPC slots,
so application concurrency piles up in the client's backlog even when the wire is healthy.

### 1.6 Six-round consistency sweep (not size-matched)

Sweep Rounds 2, 3, 4, 6 of tier C at 256 GiB DRAM/replica: 911.3–929.8 tok/s (mean 918.3).
Sweep Round 1 cold: 538.2 tok/s. Sweep Round 5 outlier: 633.3 tok/s and 4,339.64 GiB pNFS
delta. `C-ref-1` versus size-matched `C-ref-2` is +8.1% tok/s. Use **±8%** as the observed
real run-to-run band for inference metrics. Storage I/O bars below are tighter where the
telemetry is exact (object size, RPC size, delete count) and looser where closed-loop pacing
moves the totals.

## 2. Invariant → kvbench map

| Real invariant | kvbench implementation | Match |
|---|---|---|
| 20 MiB rank objects, 1 MiB aligned | `models.object_bytes("llama-3.1-nemotron-70b", 256, tp=4)` = 20 MiB; plan writes that many bytes per object | 1:1 |
| TP split, not whole-chunk files | one object per chunk per TP rank (`plan.shards_per_block` = objects_per_block_per_rank × tp) | 1:1 |
| O_DIRECT | POSIX targets set `FS_DIRECT=1`; `runner.py` passes `aeiou --cache direct` | 1:1 |
| 1 MiB transfer alignment | 20 MiB length is a multiple of 1 MiB; NFS `rsize`/`wsize` 1048576 | 1:1 on the wire once the kernel splits the 20 MiB read/write |
| Staged write temp → commit/close → rename | `--write-style staged`: write `{key}.tmp`, close, `rename` to `{key}.data`. NFS COMMIT on close is close-to-open; kvbench does not emit a separate `fsync` op | path 1:1; COMMIT count depends on the kernel client |
| Unlimited shared capacity, zero deletes | `--shared-cap-gib 0` (default) sizes the shared LRU at 10^15 blocks | 1:1 |
| Evict-chain HBM → DRAM → pNFS | `--preset evict-chain` (`write_policy=writeback`): DRAM spill writes the shared tier; warmup is write-heavy until the upper tiers fill | policy 1:1; exact byte totals depend on the trace and simulated prefill/decode clock |
| 800 / 400 GiB per replica | `--hbm-kv-gib 800 --dram-kv-gib 400`. Default DRAM formula is **not** 400; `--dram-kv-gib` is the sole unclipped override | 1:1 when the preset or flags set them |
| 2 replicas, cross-replica reuse | `--vnodes 2 --routing random` (lab used an RR proxy). Shared keys are `b<block>_s<shard>` | random ≈ RR; not identical order |
| pNFS RDMA mount | use a POSIX NFS target (for example `nfs-rdma`) whose live mount matches the golden options; point `FS_ROOT` at a writable directory on that mount | 1:1 when mount options match the lab |
| LOOKUP / ENOENT metadata | default plan `stat` of every shared lookup, expecting ENOENT | similar; kvbench uses `stat`, the vLLM client used LOOKUP+ACCESS+OPEN |
| Write-only warmup then mixed profiling | emergent from cold caches + evict-chain, not a separate warmup I/O mode. `--warmup-frac` only marks the scored window | qualitative |
| 5 s bursts ≫ 10 min averages | open-loop timeline with `--read-lanes` / `--store-lanes` concurrency; default 4 read / 1 store lane will **not** reproduce 15k ops/s | needs the validation run flags below |
| Closed-loop concurrency 128 | kvbench is open-loop: turns fire on the schedule clock | diverges (see §3) |
| `nconnect=1` RPC slot queues | real kernel client; aeiou issues POSIX O_DIRECT against the same mount when mounted with `nconnect=1` | mount 1:1; aeiou queueing is its own lane/worker model |

Default kvbench behaviour that would **fail** a size-matched comparison if left unchanged:

- `--preset write-through` (LMCache-style) writes every new chunk after prefill.
- `--write-style native` skips the `.tmp` + rename sequence (RENAME would not equal objects).
- `--tp` default 8 halves the object to 10 MiB.
- `--routing sticky` keeps a session on one replica and understates cross-replica pNFS hits.
- A shared mount with `lookupcache=positive,actimeo=1` is a shorter attribute cache than the
  golden-run client (kernel defaults).
- `--store-lanes 1` serializes writes.

Pass the size-matched flags explicitly (see §4). The default simulated DRAM formula is unchanged:

`min(2 × GPU KV pool, 0.75 × host_dram_gib_per_8gpu × gpus_per_vnode / 8)` with
`HOST_DRAM_USABLE_FRAC = 0.75`. The golden-run 400 GiB is an explicit `--dram-kv-gib` override,
which the preset supplies.

## 3. What still diverges, and how to read a result

1. **Closed-loop inference versus open-loop storage replay.** AIPerf kept 128 requests in flight
   and delayed later turns when TTFT grew. kvbench fires each turn at the scheduled time. Bytes
   and R:W move with that pacing. Compare storage invariants first; do not treat a kvbench
   timeline-lag number as a vLLM TTFT.

2. **Trace form.** Schedule simulation uses 512-token AIPerf `hash_ids`. A raw AgentX JSONL with
   `block_size` 64 is accepted but warned: convert to AIPerf/Mooncake 512-token hashes (the
   golden-run AIPerf path) before a size-matched replay. Prefix identity must be the same
   hash_ids the golden run used.

3. **`nconnect=1` client slot queueing.** Tail execute latency on the real client was a queueing
   effect. kvbench measures aeiou op latency and timeline lag, not `/proc/self/mountstats`
   backlog. Capture `nfsiostat`/`mountstats` beside a lab replay if queueing is the question.

4. **Server-side versus client accounting.** `C-ref-1` server-side 10-minute telemetry read ~10%
   above vLLM. `C-ref-2` O_DIRECT client counters matched vLLM within 1%. Score a replay against
   **client** O_DIRECT / vLLM bytes, not against server-side 10-minute totals.

5. **Metadata opcode mix.** The real client issued LOOKUP, ACCESS, OPEN_NOATTR, GETDEVICEINFO,
   LAYOUTCOMMIT. kvbench issues `stat` / `open` / `read`/`write` / `close` / `rename`. Data-path
   RPC size and object counts are the fidelity bar; opcode histograms will not match 1:1.

6. **fsync versus close COMMIT.** Real COMMIT count equalled objects written. kvbench staged
   writes close the `.tmp` file and rename; Linux NFS COMMITs on close (close-to-open). A lab
   mountstats COMMIT count near the object count is success; requiring a distinct `fsync` syscall
   is not.

7. **Round-robin versus random routing.** Both spread turns across replicas so one replica can
   read blocks the other spilled. Per-turn assignment order differs.

8. **Object tree path.** The golden run stored KV under `/mnt/pnfs/kv-offload`. Point the chosen
   NFS target `FS_ROOT` at a writable directory on the same export and client mount (for example
   `/mnt/pnfs/kvbench`). Directory layout does not change object size, O_DIRECT, or the staged
   rename sequence.

9. **No GPU token rate.** kvbench will not emit 890 or 963 tok/s. Those numbers bound how much
   real run-to-run noise to tolerate when comparing two inference runs, not a kvbench PASS gate.

## 4. Reproducible size-matched validation replay

Operator supplies the same Weka/AIPerf trace used for the golden runs (`traces/weka-aiperf.jsonl`
below). Build aeiou, install the kit, mount the shared NFS filesystem with the golden options
(for example NFSv4.2 RDMA pNFS with `nconnect=1` and 1 MiB `rsize`/`wsize`; kernel attribute
cache, not `actimeo=1`), point an NFS target `FS_ROOT` at a writable directory on that mount,
then:

```bash
cd kvbench
source cluster.env
P=${#HOSTS[@]}
# Mount with size-matched options; adjust targets/nfs-rdma.env FS_ROOT / MOUNT_* locally if needed
./mount.sh nfs-rdma

python3 schedule.py build \
  --trace traces/weka-aiperf.jsonl --trace-format aiperf \
  --model llama-3.1-nemotron-70b --gpu B300 --tp 4 \
  --vnodes 2 --nodes "$P" \
  --hbm-kv-gib 800 --dram-kv-gib 400 \
  --tiers shared --shared-cap-gib 0 \
  --preset evict-chain --routing random \
  --chunk-tokens 256 --seed 42 \
  --out sched/b300-c2

SHARED_TARGET=nfs-rdma ./run.sh sched/b300-c2 b300-c2 1 \
  --write-style staged --read-lanes 64 --store-lanes 16
```

Those flags set: model `llama-3.1-nemotron-70b`, GPU `B300`, TP 4, 2 vnodes, 800 GiB HBM,
400 GiB DRAM, shared unlimited, `evict-chain`, random routing, 256-token chunks, seed 42.
Do **not** pass `--arrival-rate` (that would replace the trace clock with a Poisson stream).
Replay at speedup 1.

Self-check without the lab trace:

```bash
python3 -m unittest tests.test_b300_fidelity -v
```

## 5. Quantitative pass/fail acceptance criteria

Score the **storage replay**, with client `mountstats`/`nfsiostat` captured before and after.
Inference tok/s is out of scope for kvbench.

| Check | Pass | Fail |
|---|---|---|
| Object size | every KV object 20 MiB (20,971,520 B); plan `object_bytes` = 20971520 | any other size, including 80 MiB whole-chunk or 10 MiB TP8 |
| 1 MiB alignment | object size modulo 1 MiB = 0; mean READ/WRITE `kB/op` in 1024 ± 1% once the run is in steady I/O | short RPCs or buffered non-O_DIRECT payload |
| O_DIRECT | `applications * via O_DIRECT` accounts for ≥ 99% of read and write bytes | page-cache `read(2)`/`write(2)` carries the payload |
| Staged rename | RENAME count equals objects written (±0.1% or ±2) | native writes (RENAME ≈ 0) |
| Unlimited cap | REMOVE/unlink count = 0 during the scored replay | any capacity delete |
| Evict-chain phases | first substantial read starts only after a write-heavy fill; warmup read bytes ≪ write bytes | read-heavy from t=0 on a cold share, or write-through volumes on a cold fill |
| R:W ratio | client read/write GiB in **1.50–1.95** (`C-ref-1` 1.65, `C-ref-2` 1.80, ±8% around that band) | outside that band on the same trace and capacities |
| Byte totals | client O_DIRECT read and write GiB within **±8%** of a same-lab reference replay, or within ±8% of `C-ref-2`'s 11,443 / 6,394 GiB when replaying the same size-matched trace on the same share | larger drift with healthy clients |
| 5 s burst envelope | peak 5 s read ≥ 1.5× the peak 10-minute average read; peak 5 s write ≥ 1.5× the peak 10-minute average write (`C-ref-1`/`C-ref-2` saw 1.91× and 2.63× versus server-side 10-minute peaks) | flat 10-minute-like pacing with 5 s peaks within 10% of the 10-minute average |
| RPC errors | READ/WRITE errors = 0; retransmissions = 0 on a healthy fabric | any data-path error |
| Mount | live mount options match the size-matched lab: `vers=4.2`, `proto=rdma`, `nconnect=1`, 1 MiB `rsize`/`wsize`, `hard` | TCP, `nconnect>1`, or buffered non-O_DIRECT payload |

±8% is the observed size-matched inference run-to-run tok/s delta (`C-ref-1` 890.63 vs
`C-ref-2` 962.98) and is reused as the byte-total and R:W tolerance because closed-loop pacing
and cache warmth move those totals. Object size, alignment, delete count, and O_DIRECT share
are exact.

A run that matches object size, staged RENAME, zero deletes, O_DIRECT, and the R:W band, but
misses the 5 s burst envelope, is a **concurrency** miss (`--read-lanes` / `--store-lanes`),
not a geometry miss.

## 6. Source files

Primary telemetry used for this proof (lab captures, not shipped in the git tree):

- client mount and `mountstats` before/after `C-ref-2`
- `nfsiostat` 5 s samples for `C-ref-2`
- golden-run AIPerf/vLLM configuration (the sweep YAML's 256 GiB DRAM is the consistency-sweep
  config, not the size-matched golden runs)
- six-round A/B/C summary

kvbench code paths: `kvbench/models.py`, `kvbench/schedule.py`, `kvbench/plan.py`
(`--write-style staged`), `kvbench/runner.py` (`--cache direct`),
`kvbench/targets/nfs-rdma.env`, `kvbench/vnodes.py` (DRAM formula),
`kvbench/tests/test_b300_fidelity.py`.
