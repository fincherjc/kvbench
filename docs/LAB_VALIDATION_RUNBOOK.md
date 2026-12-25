# Lab Validation Runbook (P client hosts, any P >= 1)

Size-matched B300 + NFSv4.2 RDMA pNFS replay, telemetry mapping, and acceptance bars are in
[PROOF_OF_FIDELITY.md](PROOF_OF_FIDELITY.md).

This runbook validates standalone kvbench end to end on a lab cluster of `P >= 1` client hosts
(UVMs: Ubuntu virtual machines; `kvbench/setup.sh` targets Ubuntu 24.04 LTS and warns on other
versions). Ubuntu 24.04 LTS standard security maintenance runs through May 2029
([Ubuntu release cycle](https://ubuntu.com/about/release-cycle)). It covers local NVMe
(non-volatile memory express), NFS (Network File System) over RDMA (remote direct memory access)
and TCP (Transmission Control Protocol), S3 (S3-compatible object API) over TCP, and S3 over RDMA.
POSIX names the local-file interface; `O_DIRECT` is the open flag that bypasses the page cache. kvbench drives storage only through
the aeiou binary, which is built with the aeiou patches in `third_party/aeiou-pr/`: S3 timeline
execution, `--object-direct-put`, and the optional `--features cuobj` S3/RDMA transport.

No physical client count is assumed. **P** is the number of physical client hosts in `HOSTS`
(`cluster.env`), and **V** is the number of virtual inference nodes (`--vnodes V`). Any `P >= 1`
hosts can drive any V without changing the simulated workload: routing, tier capacities and the
tier simulation run over the V virtual nodes, so the storage I/O stream and
`storage_io_fingerprint` do not depend on P. The controller is `HOSTS[0]` (fleet rank 0 and
default coordinator). Examples below that name a specific P are illustrative only.

---

## 1. Prerequisites and building aeiou

Clone `https://github.com/fincherjc/kvbench.git` and work from that repository root.
`git clone` checks out the default branch, `main`. If the revision you are reading is not on
`main` yet, check out that branch or commit before continuing.
On the build host (or each client host):

1. Install the aeiou build tools listed in [../README.md](../README.md): rustup, Rust 1.99.1,
   `nightly-2026-10-15` with `rust-src`, `bpf-linker` v0.12.0 on `PATH`, `zstd`, `cc`/`ar`,
   and `git`. Also install `jq` for the fingerprint comparison in section 3. The build needs
   network access to clone aeiou.
2. Build `aeiou` with the patch series in `third_party/aeiou-pr/`. Add `--cuobj` to enable the
   optional `cuobj` feature for S3/RDMA:

```bash
cd <repository root>  # the kvbench repository (holds README.md, kvbench/, scripts/, docs/)
./scripts/build_aeiou.sh            # default build: POSIX and S3 over TCP/TLS (Transport Layer Security)
./scripts/build_aeiou.sh --cuobj    # plus --s3 rdma (NVIDIA cuObject)
./bin/aeiou --version
```

Commands in sections 2-5 are written from the repository root unless noted. The script clones
aeiou from [https://github.com/FileSystemGuy/aeiou](https://github.com/FileSystemGuy/aeiou) at
base commit [`fb85f5a6`](https://github.com/FileSystemGuy/aeiou/commit/fb85f5a6) into
`AEIOU_DIR` (default `<repository root>/.aeiou-src`) if it is absent, applies the patches,
builds `runner/target/release/aeiou` and links (or with `--copy`, copies) it to `bin/aeiou`.
Use `--copy` before `kvbench/deploy.sh`, so remote hosts receive a real binary.

- `--features cuobj` compiles a thin C shim (`csrc/cuobj_shim.c`) that loads
  `libcuobjclient.so.1` at run time with `dlopen`/`dlsym`, so there is no compile-time CUDA (Compute Unified Device Architecture)
  dependency. Without this feature, aeiou rejects `--s3 rdma`.
- Check the RDMA / cuObject environment on each client UVM:

```bash
ibv_devinfo | grep -E "hca_id|state|link_layer"     # an RDMA device must be visible
export CUOBJ_ENV_PATH_JSON=$PWD/kvbench/cuobj.json    # from the repository root
ldconfig -p | grep libcuobjclient || echo "Set LD_LIBRARY_PATH to the libcuobjclient.so.1 directory"
```

`kvbench/setup-rdma.sh` (run by `./deploy.sh --rdma`) installs the cuObject client runtime and
writes each host's RDMA interface addresses into `cuobj.json` (`rdma_transport_type` `DC_V1`),
`cuobj_ext.json` (`EXT_RC_V1`) and `cufile.json`. NVIDIA's cuObject client selects its JSON (JavaScript Object Notation) file with
`CUOBJ_ENV_PATH_JSON` or `/etc/cuobj.json`, and does not use `CUFILE_ENV_PATH_JSON` for that
selection ([cuObject getting started](https://docs.nvidia.com/gpudirect-storage/cuobject/cuobject-client-release-notes/getting-started.html)).
Those notes also require CUDA Toolkit 13.1.1 or later and a compatible NVIDIA GPU driver.

- Point results at a directory on a **separate filesystem** from any POSIX/NFS storage under
  test. kvbench records this as `fs_separation_ok` and marks a run INVALID when it fails.

---

## 2. Pre-run per-client ceiling and headroom check

Before running timed KV-cache (key-value cache) schedules, check that each of the P client hosts can drive full
storage bandwidth without saturating client CPU (p95 <= 70%) or NIC (network interface card; p95 <= 80% of line rate):

```bash
# POSIX / NFS-RDMA ceiling
python3 kvbench/runner.py ceiling \
  --out /tmp/kvbench_ceil_nfs \
  --results-prefix /var/tmp/kvbench_res/ceil_nfs \
  --endpoint /mnt/kv-nfs-rdma/kvbench_ceil \
  --protocol posix \
  --object-bytes 16777216 --count 64 --width 8

# S3 (async TCP, Transmission Control Protocol) ceiling
AWS_ENDPOINT_URL=http://<objects-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
python3 kvbench/runner.py ceiling \
  --out /tmp/kvbench_ceil_s3 \
  --results-prefix /var/tmp/kvbench_res/ceil_s3 \
  --endpoint s3://<bucket>/kvbench_ceil \
  --protocol s3 --s3 async \
  --object-bytes 16777216 --count 64 --width 8

# S3/RDMA (cuobj) ceiling: fails loudly, without TCP fallback, if RDMA is unavailable
AWS_ENDPOINT_URL=http://<objects-rdma-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
CUOBJ_ENV_PATH_JSON=$PWD/kvbench/cuobj.json \
python3 kvbench/runner.py ceiling \
  --out /tmp/kvbench_ceil_s3rdma \
  --results-prefix /var/tmp/kvbench_res/ceil_s3rdma \
  --endpoint s3://<bucket>/kvbench_ceil_rdma \
  --protocol s3 --s3 rdma \
  --object-bytes 16777216 --count 64 --width 8
```

`--target NAME` can replace `--endpoint` and `--protocol`; it takes the protocol, endpoint and S3
settings from `kvbench/targets/NAME.env`. Inspect `ceiling.json` and `headroom_node0.json`:
confirm `headroom_passed: true` and record the baseline `read_gbps` / `write_gbps`. On the
controller, `kvbench/curves.sh TARGET NAME` runs this probe on every client at several widths.

---

## 3. Building client-shape-invariant schedules

Build a schedule from any supported inference trace
(`auto|aiperf|mooncake|azure|sharegpt|agentx|prompt-trace`) using virtual nodes. The examples
use `traces/trace.jsonl`, an operator-supplied trace in one of those formats. This repository
does not ship a lab trace; the self-test fixture is `kvbench/tests/mini_trace.jsonl.gz`. Simulated DRAM
(dynamic random-access memory) per virtual node defaults to 2x the GPU KV pool (the SGLang, an LLM
(large language model) serving runtime, host-DRAM KV tier default), clipped at
75% of the platform's physical host DRAM. The GPU KV pool is the simulated HBM (high-bandwidth memory) KV:
`min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)`. For example, Mixtral
TP8 (tensor parallel size 8) on H100 gets 578.7 GiB, because 2x the 289.4 GiB GPU KV pool is below the 1,536 GiB cap; on
B200, B300 or MI300X TP8 it gets 1,536 GiB, where the cap binds. `--dram-kv-gib` sets it
explicitly. Simulated DRAM is metadata only and never depends on physical client RAM, so the
client shape never changes the simulated cache. `--nodes P` sets how many physical clients
execute the V virtual nodes (default 1 with `--vnodes`, and 6 without `--vnodes`); for
controller runs through `lib.sh`, P must equal the number of `HOSTS`.

```bash
# Illustrative example A: P=2 physical clients, V=8 virtual nodes, default DRAM
python3 kvbench/schedule.py build \
  --trace traces/trace.jsonl \
  --trace-format auto \
  --out /tmp/sched_p2 \
  --model mixtral-8x22b --gpu H100 --preset write-through --tiers shared \
  --nodes 2 --vnodes 8 \
  --shared-cap-gib 2048 --seed 42

# Illustrative example B: P=8 physical clients, same V=8 virtual nodes
python3 kvbench/schedule.py build \
  --trace traces/trace.jsonl \
  --trace-format auto \
  --out /tmp/sched_p8 \
  --model mixtral-8x22b --gpu H100 --preset write-through --tiers shared \
  --nodes 8 --vnodes 8 \
  --shared-cap-gib 2048 --seed 42
```

Check that `storage_io_fingerprint.sha256` is identical across both shapes before running:

```bash
jq '.storage_io_fingerprint, .working_set, .audit' /tmp/sched_p2/summary.json /tmp/sched_p8/summary.json
```

Both SHA-256 (Secure Hash Algorithm 256-bit digest) fingerprints and op counts must match. `schedule_sha256` differs between the two,
because the node files are split differently; the storage I/O stream does not.

`plan.py compile` without `--node` merges every `node<p>.jsonl` of the schedule, so the
single-host `runner.py run` commands in section 4 replay the whole workload whichever P built it.
Multi-host runs go through the controller scripts (`run.sh`, `sessions.sh`), which use `lib.sh`
`run_all`: with `HOSTS` > 1, every host builds the same fleet abstract (`plan.py fleet`) and runs
`bin/aeiou` as rank i with `--ranks P --rank i --coordinator HOST:PORT` (coordinator `HOSTS[0]`).
Only rank 0 prepares the namespace roots (`--clean-namespaces`), and each client empties its own
local tier first (`runner.py clean --tier local`). With `--read-only`, `--no-clean` keeps
prepopulated data.

---

## 4. Running across lab storage targets

### 4.1 POSIX / local NVMe or shared NFS / NFS-RDMA

```bash
python3 kvbench/plan.py compile \
  --schedule /tmp/sched_p8 \
  --out /tmp/run_nfs \
  --protocol posix --run-id lab_nfs

python3 kvbench/runner.py run \
  --plan /tmp/run_nfs \
  --out /tmp/out_nfs \
  --results-prefix /var/tmp/kvbench_res/lab_nfs \
  --endpoint kv_shared=/mnt/kv-nfs-rdma/lab_nfs \
  --drop-caches
```

`--drop-caches` needs passwordless sudo (`sudo -n`) on the client hosts so each run starts cold;
omit it for warm-cache tests. `runner.py run` uses the cache mode aeiou defaults to; the
controller path (`runner.py host`) passes `--cache direct` when the POSIX target sets
`FS_DIRECT=1`, as all shipped POSIX targets do.

For `--tiers both`, compile with the local tier as well and add `--endpoint kv_local=<dir>`.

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

`--write-style staged` is used here to exercise `--object-direct-put`; the default write style
is `native`, which writes the final key directly. Confirm in `/tmp/out_s3/telemetry.json`:

- `object_direct_put: true`
- `object_copy_objects: 0`

### 4.3 S3 over RDMA (`cuobj`, `--s3 rdma --object-direct-put`)

```bash
AWS_ENDPOINT_URL=http://<objects-rdma-vip>:80 \
AWS_ACCESS_KEY_ID=<key> AWS_SECRET_ACCESS_KEY=<secret> AWS_REGION=us-east-1 AWS_ALLOW_HTTP=true \
CUOBJ_ENV_PATH_JSON=$PWD/kvbench/cuobj.json \
python3 kvbench/runner.py run \
  --plan /tmp/run_s3 \
  --out /tmp/out_s3rdma \
  --results-prefix /var/tmp/kvbench_res/lab_s3rdma \
  --endpoint kv_shared=s3://<bucket>/lab_s3rdma \
  --s3 rdma --object-direct-put
```

Check RDMA counters on the NIC (`ethtool -S` / `rdma statistic`) and confirm aeiou did not fall
back to TCP: if RDMA fails, `--s3 rdma` exits non-zero by design.

### 4.4 Sensitivity checks (optional)

`plan.py compile` and `runner.py host` accept `--store-lanes N` (default 1 write worker lane)
and `--dir-sharding hex2` (default `none`, flat; `hex2` uses `<tier>/<h0>/<h1>/` directories
from sha256(key)). Use them to measure how write parallelism and directory layout affect a
target, and keep the defaults for scored comparisons.

---

## 5. Scoring and verdicts

Score a run folder that holds `node*/telemetry.json` with `analyze.py`:

```bash
python3 kvbench/analyze.py run --logs <run folder> --sched /tmp/sched_p8
```

For a single-host `runner.py run` output directory, score it directly:

```bash
python3 - <<'PY'
import json, sys
sys.path.insert(0, "kvbench")
import score

tel = json.load(open("/tmp/out_s3/telemetry.json"))
summary = json.load(open("/tmp/sched_p8/summary.json"))   # or /tmp/sched_p2: same workload
res = score.score_telemetry([tel], summary)
print(json.dumps(res, indent=2))
PY
```

### Verdict classification

- **`PASS`**: the run is valid and no gate failed. Client headroom held (CPU p95 <= 70%, NIC p95
  <= 80% of line rate, no swap), `fs_separation_ok: true`, audit hashes agree and clock offsets
  are within the limit. M1 may be `unscored` when fewer than 100 turns qualify. M5 is `n/a`, and
  does not fail the run, when no warm turn fetches 8k-64k tokens.
- **`FAIL`**: the run is valid, but storage missed a gate: M5 (resume hydration p95 > 1,000 ms
  for warm turns fetching 8k-64k tokens), M2 (read keep-up < 0.95, from aeiou timeline lag p99 /
  elapsed), M3 (staging would-be drops > 1% of writes + drops; `runner.py` passes
  `--on-certain-failure continue` so drops are counted over the whole replay), M4
  (read-after-write misses > 1% of planned GETs), or M1 (recompute margin p5 < 2.0x).
- **`INVALID`**: a client headroom gate tripped, aeiou host dispatch lateness p99 exceeded its
  10 ms limit, `fs_separation` failed, aeiou timeline lag p99 is missing on a replay client,
  staging telemetry is missing on a plan with writes, an audit hash differs across clients or
  from the schedule, or a clock offset (or the spread across clients) exceeds
  `KVBENCH_MAX_CLOCK_SKEW_MS` (default 50 ms). Client bottlenecks are never reported as storage
  `FAIL`s.

---

## 6. Lab sign-off checklist

- [ ] `python3 -m unittest discover -s kvbench/tests -p 'test_*.py'` passes on a lab client host
      (or `kvbench/tests/test_e2e.sh`). The suite needs `bin/aeiou` and Python 3. It does not
      start an external object server.
- [ ] The ceiling check reports `headroom_passed: true` on all P client hosts.
- [ ] The illustrative P=2 and P=8 schedules of the same V=8 workload have identical
      `storage_io_fingerprint`, and runs of both through aeiou move matching aggregate
      `bytes_read`, `bytes_written` and `by_kind` op counts.
- [ ] An S3 TCP run with staged writes reports `object_direct_put: true` and
      `object_copy_objects: 0`.
- [ ] An S3/RDMA (`--s3 rdma`) run completes end to end against the Objects RDMA endpoint, with
      RDMA NIC traffic and no TCP fallback.
- [ ] Every scored run's `audit.status` is `ok`, and `clock_skew.status` is `ok` or
      `unavailable`.
- [ ] Scoring reports `PASS` on healthy runs, `FAIL` under deliberate storage throttling, and
      `INVALID` when a client host is artificially CPU-loaded past 70%.
