# Lab Validation Runbook (P client hosts, any P >= 1)

This runbook covers end-to-end validation of standalone `kvbench` (with the integrated `aeiou` Rust execution engine, `--object-direct-put`, and optional `--features cuobj` S3/RDMA transport) on a lab cluster of P >= 1 client hosts (UVMs; `kvbench/setup.sh` targets Ubuntu 24.04 LTS and warns on other versions) across POSIX/NVMe, NFS-RDMA, S3 (TCP), and S3/RDMA (`cuobj`).

No physical client count is assumed. **P** is the number of physical client hosts in `HOSTS` (`cluster.env`), **V** the virtual inference nodes (`--vnodes V`). Any `P >= 1` hosts can drive any V without changing the simulated workload: routing, tier capacities and the tier simulation run over the V virtual nodes, so the storage I/O stream and `storage_io_fingerprint` do not depend on P. The controller is `HOSTS[0]` (fleet rank 0 and default coordinator). Examples below that name a specific P are illustrative only.

---

## 1. Prerequisites & Building `aeiou` with `--cuobj`

On the build host (or each client host):

1. Ensure Rust 1.99.1 (`cargo`), `cc`/`ar`, and `git` are installed.
2. Build `aeiou` from the bundled Phase 2 patch series (`third_party/aeiou-pr/`) with the optional `cuobj` feature enabled:

```bash
cd <repository root>  # the unpacked kvbench repository (holds kvbench/, scripts/, docs/)
./scripts/build_aeiou.sh --cuobj
./bin/aeiou --version
```

Commands in sections 2-5 are written from the repository root.

- `--features cuobj` compiles the thin C shim (`cuobj_shim.c`) that dynamically loads `libcuobjclient.so.1` at runtime via `dlopen`/`dlsym` (zero compile-time CUDA dependency).
- Verify RDMA / `cuObject` environment on each client UVM:

```bash
ibv_devinfo | grep -E "hca_id|state|link_layer"     # an RDMA device must be visible
export CUFILE_ENV_PATH_JSON=$PWD/kvbench/cufile.json    # from the repository root
ldconfig -p | grep libcuobjclient || echo "Set LD_LIBRARY_PATH to libcuobjclient.so.1 dir"
```

- Ensure `--results-prefix` points to a directory on a **separate filesystem** from any POSIX/NFS storage under test (`aeiou` enforces `st_dev` + `link()` `EXDEV` separation at its gate).

---

## 2. Pre-Run Per-Client Ceiling & Headroom Check

Before running timed KV-cache schedules, verify that each of the P client hosts can drive full storage bandwidth without saturating client CPU (< 70% p95) or NIC (< 80% p95):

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
CUFILE_ENV_PATH_JSON=$PWD/kvbench/cufile.json \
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

Build a schedule from any supported inference trace (`auto|aiperf|mooncake|azure|sharegpt|agentx|prompt-trace`) using virtual nodes. Simulated DRAM per virtual node defaults to the SGLang standard of 2x the GPU KV pool, clipped conservatively at 75% of the platform's physical host DRAM: `min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)` (for example 578.7 GiB for Mixtral TP8 on H100, where 2x the 289.4 GiB GPU KV pool is below the 1,536 GiB cap; 1,536 GiB on B200, B300 or MI300X TP8, where the cap binds). `--dram-kv-gib` overrides it. It is metadata only and never depends on physical client RAM, so the client shape never changes the simulated cache. `--nodes P` sets how many physical clients execute the V virtual nodes (default 1 with `--vnodes`); for controller runs through `lib.sh`, P must equal the number of `HOSTS`:

```bash
# Illustrative example A: P=2 physical clients, V=8 virtual nodes, default DRAM
python3 kvbench/schedule.py build \
  --trace /data/traces/agentic_lab_2000s.jsonl \
  --trace-format auto \
  --out /tmp/sched_p2 \
  --model mixtral-8x22b --gpu H100 --preset write-through --tiers shared \
  --nodes 2 --vnodes 8 \
  --shared-cap-gib 2048 --seed 42

# Illustrative example B: P=8 physical clients, same V=8 virtual nodes
python3 kvbench/schedule.py build \
  --trace /data/traces/agentic_lab_2000s.jsonl \
  --trace-format auto \
  --out /tmp/sched_p8 \
  --model mixtral-8x22b --gpu H100 --preset write-through --tiers shared \
  --nodes 8 --vnodes 8 \
  --shared-cap-gib 2048 --seed 42
```

Verify identical `storage_io_fingerprint.sha256` across both shapes before running:

```bash
jq '.storage_io_fingerprint' /tmp/sched_p2/summary.json /tmp/sched_p8/summary.json
```

Both SHA-256 hashes and total op counts must match identically.

`plan.py compile` without `--node` merges every `node<p>.jsonl` of the schedule, so the single-host `runner.py run` commands in section 4 replay the whole workload whichever P built it. Multi-host runs go through the controller scripts (`run.sh`, `sessions.sh`), which use `lib.sh` `run_all`: with `HOSTS` > 1 every host builds the same fleet abstract (`plan.py fleet`) and runs `bin/aeiou` as rank i with `--ranks P --rank i --coordinator HOST:PORT` (coordinator `HOSTS[0]`); only rank 0 prepares the namespace roots (`--clean-namespaces`), and each client empties its own local tier first (`runner.py clean --tier local`). With `--read-only`, `--no-clean` keeps prepopulated data.

---

## 4. Running Across Lab Storage Targets

### 4.1 POSIX / Local NVMe or Shared NFS / NFS-RDMA

```bash
python3 kvbench/plan.py compile \
  --schedule /tmp/sched_p8 \
  --out /tmp/run_nfs \
  --protocol posix --run-id lab_nfs

python3 kvbench/runner.py run \
  --plan /tmp/run_nfs \
  --out /tmp/out_nfs \
  --results-prefix /var/tmp/kvbench_res/lab_nfs \
  --endpoint kv_shared=/mnt/nfs_rdma/lab_nfs \
  --drop-caches
```

*(Use `--drop-caches` under `sudo -n` on lab client hosts so each run starts cold; omit it for warm-cache tests.)*

### 4.2 S3 over TCP (`--s3 async --object-direct-put`)

```bash
python3 kvbench/plan.py compile \
  --schedule /tmp/sched_p8 \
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

### 4.3 S3 over RDMA (`cuobj`, `--s3 rdma --object-direct-put`)

```bash
AWS_ENDPOINT_URL=http://<objects-rdma-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
CUFILE_ENV_PATH_JSON=$PWD/kvbench/cufile.json \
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
summary = json.load(open("/tmp/sched_p8/summary.json"))   # or /tmp/sched_p2: same workload
res = score.score_aeiou_run(tel, schedule_summary=summary)
print(json.dumps(res, indent=2))
PY
```

### Expected Verdict Classification
- **`PASS`**: Client headroom gates passed (CPU p95 < 70%, NIC p95 < 80%, dispatch lateness within budget, zero swap/buffer exhaustion), `fs_separation_ok: true`, and all storage gates M1–M5 passed.
- **`FAIL`**: Client headroom passed, but storage failed M1 (recompute margin < 2.0×), M2 (read keep-up < 0.95, from aeiou timeline lag p99 / elapsed), M3 (aeiou staging would-be drops > 1% of writes + drops; `runner.py` passes `--on-certain-failure continue` so drops are counted over the whole replay), M4 (RAW miss > 1%), or M5 (resume latency p95 > 1000 ms).
- **`INVALID`**: Any client headroom gate tripped (CPU p95 > 70%, NIC p95 > 80% of line rate, dispatch lateness fraction > 1% or p95 > 50 ms, swap, buffer exhaustion), aeiou host dispatch lateness p99 over its 10 ms limit, `fs_separation` failed, aeiou timeline lag p99 missing on a replay client, or staging telemetry missing on a plan with writes. Client bottlenecks are never misattributed as storage `FAIL`s.

---

## 6. Lab Sign-Off Checklist (Pre-`mlcommons/storage` Integration)

- [ ] `python3 -m unittest discover -s kvbench/tests -p 'test_*.py'` passes on a lab client host (or `kvbench/tests/test_e2e.sh`).
- [ ] Pre-run ceiling check passes with `headroom_passed: true` on all P client hosts.
- [ ] The illustrative P=2 and P=8 schedules of the same V=8 workload produce identical `storage_io_fingerprint` and matching aggregate `bytes_read`, `bytes_written`, and `by_kind` op counts through `aeiou`.
- [ ] S3 TCP run confirms `object_direct_put: true` and `object_copy_objects: 0`.
- [ ] S3/RDMA (`--s3 rdma`) run completes end-to-end against Nutanix Objects RDMA VIP with verified RDMA NIC traffic and zero TCP fallback.
- [ ] `score_aeiou_run` reports `PASS` on healthy runs, `FAIL` under deliberate storage throttling, and `INVALID` when a client host is artificially CPU-loaded past 70%.
