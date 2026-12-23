# kvbench

Benchmarks storage as a KV-cache tier for LLM inference, without GPUs. `aeiou` is the only
workload driver: kvbench turns an inference trace into a schedule, compiles that schedule into an
aeiou timeline, runs it with `bin/aeiou`, and scores what aeiou measured. Targets are a local NVMe
tier, a shared tier (S3 or NFS, over TCP or RDMA), or both. kvbench uses only the Python 3
standard library.

- What it measures and how results are judged: [../docs/METHOD.md](../docs/METHOD.md)
- Architecture: [../docs/ARCHITECTURE_V4.md](../docs/ARCHITECTURE_V4.md)
- How to run it: [../docs/RUNBOOK.md](../docs/RUNBOOK.md); lab validation: [../docs/LAB_VALIDATION_RUNBOOK.md](../docs/LAB_VALIDATION_RUNBOOK.md)
- Repository overview: [../README.md](../README.md); lab deployment: [../DEPLOY.md](../DEPLOY.md)

## Quick start

```bash
cp cluster.env.example cluster.env && vi cluster.env
./deploy.sh && ./deploy.sh --rdma          # --rdma only for S3-over-RDMA lab hosts
./curves.sh s3-rdma s3r                    # storage curve (aeiou ceiling probes)
source cluster.env; P=${#HOSTS[@]}         # P = physical client hosts, any P >= 1
BUILD="--trace T.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --vnodes 8 --nodes $P --duration-s 3600 \
  --tiers shared" RATES="0.1 0.2 0.3" SHARED_TARGET=s3-rdma ./sessions.sh s3r
```

Any `P >= 1` physical client hosts can drive any V virtual nodes (`--vnodes`) without changing
the simulated workload (shape invariance). `--nodes P` must equal the number of `HOSTS`, and
`HOSTS[0]` is the controller and fleet rank 0.

Self-test on one machine: `./tests/test_e2e.sh`

## Pipeline

```
trace -> schedule.py (node*.jsonl + summary.json)
      -> plan.py     (aeiou timeline AST + plan: per-turn hydration groups h<rid>)
      -> runner.py   (bin/aeiou run, ceiling probe, headroom, fs_separation -> telemetry.json)
      -> analyze.py / score.py / report.py (M1-M5, INVALID vs FAIL, MLPerf-compatible headline metrics)
```

Simulated DRAM per virtual node defaults to 2x the GPU KV pool (the SGLang host-DRAM KV tier
default), clipped at 75% of the platform's physical host DRAM:
`min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)`
(see [gpuprofiles/README.md](gpuprofiles/README.md)). `--dram-kv-gib` is the only override.
Simulated DRAM is metadata only and never depends on physical client RAM.

Plans use `--write-style native` by default (the final object is written directly); `staged`
writes a `.tmp` object and renames it. Optional sensitivity knobs: `--store-lanes` (default 1
write worker lane) and `--dir-sharding hex2` (default `none`, flat layout).

## Files

| File | Role |
|---|---|
| `targets/*.env`, `targets.py` | storage targets: `s3-tcp`, `s3-tls`, `s3-rdma`, `nfs-rdma`, `nfs-tcp`, `nfs-rdma-uncached`, `nfs-tcp-uncached`, `local-nvme` |
| `schedule.py`, `traces.py`, `vnodes.py`, `trace_stats.py` | trace -> per-node schedules; trace adapters; virtual-node topology and DRAM sizing; trace statistics |
| `plan.py` | schedule -> aeiou timeline AST (POSIX and S3, native or staged writes, per-turn groups); `fleet` merges per-client plans |
| `runner.py` | runs a plan with `bin/aeiou` (`run`, `host`, `ceiling`, `clean`), headroom sampling, fs_separation, audit hashes, clock-offset sample, telemetry |
| `headroom.py` | client headroom sampler and gates; NTP clock-offset sampling |
| `analyze.py`, `score.py`, `report.py`, `charts.py` | scoring and reports from `telemetry.json` |
| `models.py`, `prefill.py` | KV geometry and GPU templates; GPU recompute curves (`prefillprofiles/`) |
| `run.sh`, `sessions.sh`, `sweep.sh`, `curves.sh`, `lib.sh` | controller scripts |
| `setup.sh`, `setup-rdma.sh`, `deploy.sh` | install; `setup.sh` builds aeiou via `../scripts/build_aeiou.sh` if `bin/aeiou` is missing |
| `mount.sh`, `mount-target.sh` | mount (NFS) or check (local) a filesystem target on every client and record the mount options |
| `cluster.env.example` | template for `cluster.env` |
| `cuobj.json`, `cuobj_ext.json`, `cufile.json` | cuObject client configuration for `aeiou --s3 rdma` (DC and RC transport) |
| `tests/` | unit and end-to-end tests, small trace fixture |

## Outputs

| File | Contents |
|---|---|
| `sched/<name>/node<p>.jsonl`, `summary.json` | per-host schedule; concurrency, tier demand, topology, working set, audit hashes, storage I/O fingerprint |
| `<plan>.ast.json`, `<plan>.plan.json` | aeiou timeline and the plan metadata kvbench scores against |
| `node<p>/telemetry.json` | one client's aeiou results, per-turn hydration and misses, headroom, audit, clock offset |
| `runs/<name>/result.json`, `report.md` | verdict, gates, headline metrics, audit, clock skew, working set |
| `runs/<prefix>-sweep.md`, `runs/<a>-compare.md`, `curves/<name>/curve.md` | ladder, comparison and curve summaries |

## Reports

Reports list M5 and M2-M4 (compute-independent) before M1 (depends on the prefill curve), and add
sections for audit hashes, clock-skew status and the working set (unique vs cloned sessions).

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `SHARED_TARGET`, `LOCAL_TARGET` | from `cluster.env` | target names in `targets/` |
| `KVBENCH_RESULTS` | `/dev/shm/kvbench-results` | aeiou results directory (separate from POSIX data; shared across clients for multi-host runs) |
| `KVBENCH_COORDINATOR`, `KVBENCH_COORD_PORT` | `HOSTS[0]`, random port | aeiou coordinator for multi-host runs |
| `KVBENCH_MAX_CLOCK_SKEW_MS` | 50 | clock-offset limit for validity |
| `AEIOU_BIN` | `../bin/aeiou` | aeiou binary |
| `CLUSTER_ENV` | `./cluster.env` | cluster configuration sourced by `lib.sh` |
| `LOCAL` | 0 | 1 runs every host command on this machine (self-test) |

## Licensing

kvbench is licensed under the Apache License 2.0 (see [../LICENSE](../LICENSE)). It has no Python
package dependencies. aeiou is built separately, with the patches in
[`../third_party/aeiou-pr/`](../third_party/aeiou-pr/PR_SUMMARY.md). The optional cuObject client
libraries used by `s3-rdma` are NVIDIA proprietary (CUDA Toolkit), are not distributed with
kvbench, and are needed only on S3-over-RDMA lab hosts.
