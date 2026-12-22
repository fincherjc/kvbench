# Lab Validation Runbook (6-UVM Cluster)

This runbook covers end-to-end validation of standalone `kvbench` (with the integrated `aeiou` Rust execution engine, `--object-direct-put`, and optional `--features cuobj` S3/RDMA transport) on a 6-UVM Ubuntu 26.04 lab cluster across POSIX/NVMe, NFS-RDMA, S3 (TCP), and S3/RDMA (`cuobj`).

---

## 1. Prerequisites & Building `aeiou` with `--cuobj`

On the build host (or each UVM):

1. Ensure Rust 1.99.1 (`cargo`), `cc`/`ar`, and `git` are installed.
2. Build `aeiou` from the bundled Phase 2 patch series (`third_party/aeiou-pr/`) with the optional `cuobj` feature enabled:

```bash
cd /workspace/kvbench-v3
./scripts/build_aeiou.sh --cuobj
./bin/aeiou --version
```

- `--features cuobj` compiles the thin C shim (`cuobj_shim.c`) that dynamically loads `libcuobjclient.so.1` at runtime via `dlopen`/`dlsym` (zero compile-time CUDA dependency).
- Verify RDMA / `cuObject` environment on each client UVM:

```bash
ibv_devinfo | grep -E "hca_id|state|link_layer"     # an RDMA device must be visible
export CUFILE_ENV_PATH_JSON=/workspace/kvbench-v3/kvbench/cufile.json
ldconfig -p | grep libcuobjclient || echo "Set LD_LIBRARY_PATH to libcuobjclient.so.1 dir"
```

- Ensure `--results-prefix` points to a directory on a **separate filesystem** from any POSIX/NFS storage under test (`aeiou` enforces `st_dev` + `link()` `EXDEV` separation at its gate).

---

## 2. Pre-Run Per-Client Ceiling & Headroom Check

Before running timed KV-cache schedules, verify that each client UVM can drive full storage bandwidth without saturating client CPU (< 70% p95) or NIC (< 80% p95):

```bash
# POSIX / NFS-RDMA ceiling
python3 kvbench/runner.py ceiling \
  --out /tmp/kvbench_ceil_nfs \
  --results-prefix /var/tmp/kvbench_res/ceil_nfs \
  --endpoint /mnt/nfs_rdma/kvbench_ceil \
  --protocol posix \
  --object-bytes 16777216 --count 64 --width 8

# S3 (async TCP) ceiling
AWS_ENDPOINT_URL=http://<objects-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
python3 kvbench/runner.py ceiling \
  --out /tmp/kvbench_ceil_s3 \
  --results-prefix /var/tmp/kvbench_res/ceil_s3 \
  --endpoint s3://<bucket>/kvbench_ceil \
  --protocol s3 --s3 async \
  --object-bytes 16777216 --count 64 --width 8

# S3/RDMA (cuobj) ceiling — fails loudly without TCP fallback if RDMA is unavailable
AWS_ENDPOINT_URL=http://<objects-rdma-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
CUFILE_ENV_PATH_JSON=/workspace/kvbench-v3/kvbench/cufile.json \
python3 kvbench/runner.py ceiling \
  --out /tmp/kvbench_ceil_s3rdma \
  --results-prefix /var/tmp/kvbench_res/ceil_s3rdma \
  --endpoint s3://<bucket>/kvbench_ceil_rdma \
  --protocol s3 --s3 rdma \
  --object-bytes 16777216 --count 64 --width 8
```

Inspect `ceiling.json` and `headroom_node0.json`: confirm `headroom_passed: true` and record baseline `read_gbps` / `write_gbps`.

---

## 3. Building Client-Shape-Invariant Schedules

Build a schedule from any supported inference trace (`auto|aiperf|mooncake|azure|sharegpt|agentx|prompt-trace`) using virtual nodes. Simulated DRAM per virtual node defaults to the SGLang standard of 2x the GPU KV pool, clipped conservatively at 75% of the platform's physical host DRAM: `min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)` (for example 1,536 GiB on an 8-GPU server with 2,048 GiB host DRAM). `--dram-kv-gib` overrides it. It is metadata only and never depends on physical client RAM, so the client shape never changes the simulated cache. `--nodes P` sets how many physical clients execute the V virtual nodes:

```bash
# Example A: 2 physical clients, V=6 virtual nodes, default DRAM
python3 kvbench/schedule.py build \
  --trace /data/traces/agentic_lab_2000s.jsonl \
  --trace-format auto \
  --out /tmp/sched_2x384 \
  --model mixtral-8x22b --gpu H100 --preset write-through --tiers shared \
  --nodes 2 --vnodes 6 \
  --shared-cap-gib 2048 --seed 42

# Example B: 6 physical clients, same V=6 virtual nodes
python3 kvbench/schedule.py build \
  --trace /data/traces/agentic_lab_2000s.jsonl \
  --trace-format auto \
  --out /tmp/sched_6x128 \
  --model mixtral-8x22b --gpu H100 --preset write-through --tiers shared \
  --nodes 6 --vnodes 6 \
  --shared-cap-gib 2048 --seed 42
```

Verify identical `storage_io_fingerprint.sha256` across both shapes before running:

```bash
jq '.storage_io_fingerprint' /tmp/sched_2x384/summary.json /tmp/sched_6x128/summary.json
```

Both SHA-256 hashes and total op counts must match identically.

---

## 4. Running Across Lab Storage Targets

### 4.1 POSIX / Local NVMe or Shared NFS / NFS-RDMA

```bash
python3 kvbench/plan.py compile \
  --schedule /tmp/sched_6x128 \
  --out /tmp/run_nfs \
  --protocol posix --run-id lab_nfs

python3 kvbench/runner.py run \
  --plan /tmp/run_nfs \
  --out /tmp/out_nfs \
  --results-prefix /var/tmp/kvbench_res/lab_nfs \
  --endpoint kv_shared=/mnt/nfs_rdma/lab_nfs \
  --drop-caches
```

*(Use `--drop-caches` under `sudo -n` on lab UVMs so each run starts cold; omit it for warm-cache tests.)*

### 4.2 S3 over TCP (`--s3 async --object-direct-put`)

```bash
python3 kvbench/plan.py compile \
  --schedule /tmp/sched_6x128 \
  --out /tmp/run_s3 \
  --protocol s3 --write-style staged --run-id lab_s3

AWS_ENDPOINT_URL=http://<objects-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
python3 kvbench/runner.py run \
  --plan /tmp/run_s3 \
  --out /tmp/out_s3 \
  --results-prefix /var/tmp/kvbench_res/lab_s3 \
  --endpoint kv_shared=s3://<bucket>/lab_s3 \
  --s3 async --object-direct-put
```

Confirm in `/tmp/out_s3/telemetry.json`:
- `object_direct_put: true`
- `object_copy_objects: 0`
- `object_retries: 0` (or inspect `object_retries_by_cause` for `503`/`429` throttling)

### 4.3 S3 over RDMA (`cuobj`, `--s3 rdma --object-direct-put`)

```bash
AWS_ENDPOINT_URL=http://<objects-rdma-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
CUFILE_ENV_PATH_JSON=/workspace/kvbench-v3/kvbench/cufile.json \
python3 kvbench/runner.py run \
  --plan /tmp/run_s3 \
  --out /tmp/out_s3rdma \
  --results-prefix /var/tmp/kvbench_res/lab_s3rdma \
  --endpoint kv_shared=s3://<bucket>/lab_s3rdma \
  --s3 rdma --object-direct-put
```

Verify RDMA counters on the NIC (`ethtool -S` / `rdma statistic`) and confirm `aeiou` did not fall back to TCP (if RDMA fails, `--s3 rdma` exits non-zero by design).

---

## 5. Verifying Few-Large vs Many-Small Invariance & Scoring

Score each run using `score.score_aeiou_run`:

```bash
python3 - <<'PY'
import json, sys
sys.path.insert(0, "kvbench")
import score

tel = json.load(open("/tmp/out_s3/telemetry.json"))
summary = json.load(open("/tmp/sched_6x128/summary.json"))
res = score.score_aeiou_run(tel, schedule_summary=summary)
print(json.dumps(res, indent=2))
PY
```

### Expected Verdict Classification
- **`PASS`**: Client headroom gates passed (CPU p95 < 70%, NIC p95 < 80%, dispatch lateness within budget, zero swap/buffer exhaustion), `fs_separation_ok: true`, and all storage gates M1–M5 passed.
- **`FAIL`**: Client headroom passed, but storage failed M1 (recompute margin < 2.0×), M2 (read keep-up < 0.95 or abandoned reads), M3 (write drops or `aeiou` staging `would_be_drops > 0` or write lag > 10 s), M4 (RAW miss > 1%), or M5 (resume latency p95 > 1000 ms).
- **`INVALID`**: Any client headroom gate tripped, `fs_separation` failed, clock skew > 50 ms, or config/trace hash mismatch. Client bottlenecks are never misattributed as storage `FAIL`s.

---

## 6. Lab Sign-Off Checklist (Pre-`mlcommons/storage` Integration)

- [ ] `python3 -m unittest discover -s kvbench/tests -p 'test_*.py'` passes on a lab UVM (or `kvbench/tests/test_e2e.sh`).
- [ ] Pre-run ceiling check passes with `headroom_passed: true` on all 6 UVMs.
- [ ] `2 × 384 GiB` vs `6 × 128 GiB` produce identical `storage_io_fingerprint` and matching aggregate `bytes_read`, `bytes_written`, and `by_kind` op counts through `aeiou`.
- [ ] S3 TCP run confirms `object_direct_put: true` and `object_copy_objects: 0`.
- [ ] S3/RDMA (`--s3 rdma`) run completes end-to-end against Nutanix Objects RDMA VIP with verified RDMA NIC traffic and zero TCP fallback.
- [ ] `score_aeiou_run` reports `PASS` on healthy runs, `FAIL` under deliberate storage throttling, and `INVALID` when a client UVM is artificially CPU-loaded past 70%.
