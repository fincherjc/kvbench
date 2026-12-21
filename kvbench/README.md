# kvbench v3

Benchmarks storage as a KV-cache tier for LLM inference, without GPUs. `aeiou` is the only
workload driver: kvbench turns an inference trace into a schedule, compiles that schedule into an
aeiou timeline, runs it with `bin/aeiou`, and scores what aeiou measured. Targets are a local NVMe
tier, a shared tier (S3 or NFS, over TCP or RDMA), or both. kvbench is Python 3 standard library only.

* What it measures and how results are judged: [../docs/METHOD.md](../docs/METHOD.md)
* Architecture: [../docs/ARCHITECTURE_V4.md](../docs/ARCHITECTURE_V4.md)
* How to run it: [../docs/RUNBOOK.md](../docs/RUNBOOK.md); lab validation: [../docs/LAB_VALIDATION_RUNBOOK.md](../docs/LAB_VALIDATION_RUNBOOK.md)

## Quick start

```bash
cp cluster.env.example cluster.env && vi cluster.env
./deploy.sh && ./deploy.sh --rdma          # --rdma only for S3-over-RDMA lab hosts
./curves.sh s3-rdma s3r                    # storage curve (aeiou ceiling probes)
BUILD="--trace T.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --vnodes 8 --duration-s 3600 \
  --tiers shared" RATES="0.1 0.2 0.3" SHARED_TARGET=s3-rdma ./sessions.sh s3r
```

Self-test on one machine: `./tests/test_e2e.sh`

## Pipeline

```
trace -> schedule.py (node*.jsonl + summary.json)
      -> plan.py     (aeiou timeline AST + plan: per-turn hydration groups h<rid>)
      -> runner.py   (bin/aeiou run, ceiling probe, headroom, fs_separation -> telemetry.json)
      -> analyze.py / score.py / report.py (M1-M5, INVALID vs FAIL, MLPerf-style headline metrics)
```

Simulated DRAM per virtual node defaults to 2x the node's total GPU HBM, rounded to the nearest
power of two GiB (exact midpoint rounds up): 8x H100 80 GiB = 640 -> 1280 -> 1024 GiB;
8x B200 192 GiB = 1536 -> 3072 -> 4096 GiB. Tune with `--dram-hbm-mult` and
`--dram-round-pow2` / `--no-dram-round-pow2`. `--dram-alpha` with `--client-ram-gib` overrides it;
`--client-ram-gib` alone is only a physical headroom check and never sizes the simulated cache.

## Files

| File | Role |
|---|---|
| `targets/*.env`, `targets.py` | storage targets: s3-tcp, s3-tls, s3-rdma, nfs-rdma, nfs-tcp, local-nvme |
| `schedule.py`, `traces.py`, `vnodes.py` | trace -> per-node schedules; trace adapters; virtual-node topology and DRAM sizing |
| `plan.py` | schedule -> aeiou timeline AST (POSIX and S3, native or staged writes, per-turn groups) |
| `runner.py` | runs a plan with `bin/aeiou` (`run`, `host`, `ceiling`), headroom sampling, fs_separation, telemetry |
| `headroom.py` | client headroom sampler and gates |
| `analyze.py`, `score.py`, `report.py`, `charts.py` | scoring and reports from telemetry.json |
| `models.py`, `prefill.py` | KV geometry and GPU templates; GPU recompute curves (`prefillprofiles/`) |
| `run.sh`, `sessions.sh`, `sweep.sh`, `curves.sh`, `lib.sh` | controller scripts |
| `setup.sh`, `setup-rdma.sh`, `deploy.sh` | install; `setup.sh` builds aeiou via `../scripts/build_aeiou.sh` if `bin/aeiou` is missing |
| `cuobj.json`, `cuobj_ext.json`, `cufile.json` | cuObject client configs for `aeiou --s3 rdma` (DC and RC transport) |
| `tests/` | unit and E2E tests, tiny trace |

## Licensing

kvbench is licensed under the Apache License 2.0 (see [../LICENSE](../LICENSE)). It has no Python
package dependencies. aeiou is built separately; the optional cuObject client libraries used by
`s3-rdma` are NVIDIA proprietary (CUDA Toolkit), are not distributed with kvbench, and are needed
only on S3-over-RDMA lab hosts.
