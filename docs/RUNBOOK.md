# kvbench runbook: 6 client UVMs, Ubuntu 24.04

From empty VMs to a scored answer. What the numbers mean is in [METHOD.md](METHOD.md); the
128-GPU lab walk-through is [../DEPLOY.md](../DEPLOY.md).

## 1. Lab

| Item | Requirement |
|---|---|
| Client UVMs | 6 × Ubuntu 24.04 LTS, 32 vCPU, 64 GiB RAM, a vNIC on the storage data network. The first is also the controller |
| RDMA (`s3-rdma`, `nfs-rdma`) | A ConnectX-5+ function in each UVM (SR-IOV VF or passthrough), RoCEv2 to the storage RDMA interfaces |
| Local tier (`local-nvme`) | An NVMe device per UVM with a filesystem (XFS) mounted at `/mnt/nvme` |
| Shared storage | An S3 bucket and keys, and/or an NFS export (`NFS_EXPORT`) for `nfs-rdma` / `nfs-tcp` |
| Clocks | chrony on every UVM (installed by setup); all clients start each run on the same second |

## 2. Install and targets

```bash
cp cluster.env.example cluster.env && vi cluster.env   # HOSTS, endpoints, keys, NFS_EXPORT, SHARED/LOCAL_TARGET
./deploy.sh            # packages, venv, sysctls on all six
./deploy.sh --rdma     # cuObject client for s3-rdma
python3 targets.py     # list targets
```

A **target** is a file in `targets/` that says how to reach one tier: backend (`s3`, `s3boto`,
`s3rdma`, `fs`) and its settings. Shipped targets:

| Target | Tier | Backend | Notes |
|---|---|---|---|
| `s3-tcp` | shared | obstore, HTTP | |
| `s3-tls` | shared | obstore, HTTPS | `S3_INSECURE=1` for self-signed certs |
| `s3-boto` | shared | boto3, HTTP | same client stack as `s3-rdma`: the like-for-like TCP control |
| `s3-rdma` | shared | cuObject | `cuobj.json` (DC); switch `CUFILE_ENV_PATH_JSON` to `cuobj_ext.json` for RC |
| `nfs-rdma` | shared | files, O_DIRECT | `vers=4.2,proto=rdma,port=20049,rsize/wsize=1M,lookupcache=positive,actimeo=1` |
| `nfs-tcp` | shared | files, O_DIRECT | same with `proto=tcp,nconnect=16` |
| `local-nvme` | local | files, O_DIRECT | per server; not shared |

Edit a copy to change options (e.g. `targets/nfs-rdma-nolookupcache.env`). Mount and record:

```bash
./mount.sh nfs-rdma        # mounts on all clients, prints findmnt/nfsstat per host -> runs/mounts/
./mount.sh local-nvme      # checks the mount, prints device and filesystem
```

Checks: `./tests/test_e2e.sh` on the controller (mock S3 + local folders, ~15 min, must end
`ALL OK`) and, for RDMA, `./venv/bin/python rdma_check.py` on each client (both lines MATCH).

## 3. Storage curves (every target, before any replay)

```bash
MODEL=mixtral-8x22b TP=8 GPU=H100 SET_GIB=512 BG="0 2" STORAGE_CACHE_GIB=<cache> ./curves.sh s3-rdma s3r
MODEL=mixtral-8x22b TP=8 GPU=H100 SET_GIB=512 BG="0 2" ./curves.sh nfs-rdma nfsr
MODEL=mixtral-8x22b TP=8 GPU=H100 SET_GIB=256 BG="0 2" ./curves.sh local-nvme nvme
```

| Setting | Default | Meaning |
|---|---|---|
| `SET_GIB` | 256 | read set per host; × hosts should exceed the storage cache for flash numbers |
| `INFLIGHT` | `8,16,32,64,128,256` | GETs in flight per host, one step each |
| `STEP_S`, `PROCS` | 30, 4 | step length; client processes per host |
| `BG` | `0` | background write GB/s per host; one full curve per value |
| `SCHED` | – | a schedule folder: adds the predicted session capacity |

Output: `curves/<name>-bg<W>/curve.md` with the table, knee, peak and two charts. Look at the
knee GB/s, GET p99 and resume p95 at the knee, and how much background writes move them.

## 4. Schedules (session mode)

```bash
./venv/bin/python schedule.py build --trace TRACE.jsonl --model mixtral-8x22b --gpu H100 --tp 8 \
  --nodes 6 --hosts 16 --dram-kv-gib 1365 \
  --tiers both --local-cap-gib 3000 --shared-cap-gib 20000 --preset write-through \
  --arrival-rate 0.3 --duration-s 3600 --out sched/both-r0.3
```

| Flag | Meaning |
|---|---|
| `--hosts` | GPU servers in the fleet (16 × TP8 = 128 GPUs), spread over `--nodes` client UVMs |
| `--tiers`, `--local-cap-gib`, `--shared-cap-gib` | topology and per-tier capacity (local per server) |
| `--preset` | `write-through` (LMCache-like) or `evict-chain` (offload on eviction) |
| `--layer-groups` | N objects per chunk (layer-wise transfer) |
| `--arrival-rate`, `--duration-s` | sessions per second, for how long |
| `--routing random` | stateless routing: resumes land on other servers (shared tier matters more) |

Read `summary.json`: `concurrency.mean_live_sessions`, `resumes_per_s`, `token_share`, per-tier
GB/s, and `gpu_feasibility.peak_minute_util` (must stay ≤ 100%; aim for 50–90% at the top rate).

## 5. Sessions ladder

```bash
BUILD="--trace TRACE.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --nodes 6 --hosts 16 --dram-kv-gib 1365 \
  --tiers shared --shared-cap-gib 20000 --duration-s 3600" \
RATES="0.1 0.2 0.3 0.4" STORAGE_NODES=<n> STORAGE_CACHE_GIB=<cache> SHARED_TARGET=s3-rdma \
  ./sessions.sh s3r-shared
```

Pick `RATES` around the curve prediction (0.75×, 1×, 1.25×). Results:
`runs/<prefix>-r<rate>/report.md` per rate and `runs/<prefix>-sweep.md` (+ chart). Each step
writes fresh keys and is cleaned up after scoring (`CLEANUP=1`).

Topology comparison (same BUILD otherwise):

```bash
BUILD="... --tiers local --local-cap-gib 3000"            ./sessions.sh nvme-only
BUILD="... --tiers both --local-cap-gib 3000 ..."         ./sessions.sh nvme-s3r
./venv/bin/python analyze.py compare --runs runs/nvme-only-r0.3 runs/nvme-s3r-r0.3   # value of shared
```

Other tools: `./run.sh SCHED NAME 1 [replay flags]` for one run; `./sweep.sh SCHED PREFIX` for a
trace-speed ladder of one schedule (`PHASE=ro` for read-only); `analyze.py run|sweep|compare|curve`.

## 6. Reading a report

1. **Verdict** and the first failing tier and gate. INVALID: fix the clients. UNSCORED: usually too
   few long resumes or no calibrated prefill curve.
2. **What a resuming user sees:** M1 margin (and its ±30% band), M5 resume p95.
3. **Each tier:** which tier failed M2/M3/M4, by how much.
4. **Throughput and latency by tier:** offered vs delivered, peak vs ceiling, GET and lookup latency.
5. **Validity:** client CPU, late dispatch and whether a backlog explains it, capacity label.
6. **Resumes by source and by size:** local-only vs shared resumes; where latency grows.

## 7. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| INVALID, busy clients | client UVMs or one rank's event loop saturated | `--no-log-objects`, fewer `--get-inflight`, more clients |
| FAIL with "late ... storage backlog" warning | reads piled up in a tier | a real limit: lower the rate, or fix the tier |
| M3 drops at low load | write path slow, or `--put-backlog-gib` too small | check write latency per tier |
| M4 misses without drops | writes acknowledged before readable (NFS attribute cache, S3 consistency) | report as a finding; check `lookupcache`/`actimeo`, consistency settings |
| local M4 misses | local capacity far below one session's context | raise `--local-cap-gib` |
| `CuObjError ... declined` / token rejected | endpoint not RDMA-enabled, or it rejects the DC token | enable RDMA; try `cuobj_ext.json` (RC) |
| `no prefill curve` | model/GPU/TP has no profile | add one (`prefill.py fit`) or pass `--prefill` |
| GPU feasibility warning | the rate needs more prefill than the fleet has | lower the rate or raise `--hosts` |
