# kvbench v3

Benchmarks storage as a KV-cache tier for LLM inference, without GPUs. Client VMs replay the
lookups, reads, writes and deletes that a fleet of GPU servers would send to a local NVMe tier,
a shared tier (S3 or NFS, over TCP or RDMA), or both; results are scored only on what storage
controls, per tier and per resume.

* What it measures and how results are judged: [../docs/METHOD.md](../docs/METHOD.md)
* How to run it: [../docs/RUNBOOK.md](../docs/RUNBOOK.md); 128-GPU lab plan: [../DEPLOY.md](../DEPLOY.md)

## Quick start

```bash
cp cluster.env.example cluster.env && vi cluster.env
./deploy.sh && ./deploy.sh --rdma
MODEL=mixtral-8x22b TP=8 GPU=H100 ./curves.sh s3-rdma s3r                   # storage curve
BUILD="--trace T.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --nodes 6 --hosts 16 --duration-s 3600 \
  --tiers shared" RATES="0.1 0.2 0.3" SHARED_TARGET=s3-rdma ./sessions.sh s3r   # -> runs/s3r-sweep.md
```

Self-test on one machine (mock S3 + local folders): `./tests/test_e2e.sh`

## Files

| File | Role |
|---|---|
| `targets/*.env`, `targets.py` | storage targets: s3-tcp, s3-tls, s3-boto, s3-rdma, nfs-rdma, nfs-tcp, local-nvme |
| `curve.py`, `curves.sh` | storage curves per target: throughput/latency vs in-flight, resume probe, lookups, background writes |
| `schedule.py` | trace → per-node schedules: tiers, capacities, connector preset, session arrivals (`build`); `remap` |
| `replay.py` | runs on each client: replay (both tiers), prepopulate, ceiling, cleanup |
| `backends.py` | `s3` (obstore), `s3boto` (boto3), `s3rdma` (cuObject), `fs` (POSIX, O_DIRECT) |
| `analyze.py` | `run`, `sweep`, `compare`, `curve`: scores and reports |
| `score.py`, `report.py`, `charts.py` | scorecard, report layout, SVG charts |
| `models.py`, `prefill.py` | KV geometry and GPU templates; GPU recompute curves (`prefillprofiles/`) |
| `run.sh`, `sessions.sh`, `sweep.sh`, `lib.sh` | controller scripts: one run, sessions ladder, speed ladder |
| `mount.sh`, `mount-target.sh` | mount NFS targets / check local NVMe on every client, record options |
| `deploy.sh`, `setup.sh`, `setup-rdma.sh` | install on the client UVMs |
| `rdma_check.py`, `trace_stats.py` | RDMA round-trip check; trace statistics |
| `cuobj.json`, `cuobj_ext.json`, `cufile.json` | cuObject client configs (DC and RC transport) |
| `tests/` | self-test, tiny trace, test-only prefill curve |

## Licensing

obstore, aiperf, boto3, awscrt and multi-storage-client are open source (Apache-2.0/MIT).
elbencho (GPL-3.0) and warp (AGPL-3.0) are installed as unmodified CLIs. The cuObject client
libraries are NVIDIA proprietary (CUDA Toolkit) and are needed only by `s3-rdma`.
