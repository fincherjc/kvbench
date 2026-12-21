# Deploying kvbench v3 in the lab (128-GPU KV-cache test)

Installs v3 **next to** earlier kits (`/opt/kvbench-v3`) on the 6 client UVMs, measures each
target's storage curve, then finds how many concurrent sessions each topology supports. Run
everything on client-1 (the controller). Scoring background: `docs/METHOD.md`. Reference: `docs/RUNBOOK.md`.

What changed from v2: load is **concurrent sessions** (arrival rate, real time) instead of trace
speed; targets for S3/TCP, S3/TLS, S3/RDMA, NFS/RDMA, NFS/TCP and local NVMe; topologies
local, shared or both, scored per tier; storage curves; M1 needs 100 long resumes; new M5 resume
latency gate; lateness caused by a storage backlog is now FAIL, not INVALID. v2 schedules and
results do not load in v3: rebuild schedules.

## 0. Before you start

- 6 Ubuntu 24.04 client UVMs, passwordless SSH from client-1 to all six (including itself), sudo on each.
- S3: the Objects test bucket, keys, HTTP/HTTPS endpoints, and the RDMA endpoint if different.
- NFS: an export reachable over RDMA (port 20049) and TCP, for `nfs-rdma` / `nfs-tcp`.
- Local tier: an NVMe filesystem mounted at `/mnt/nvme` on each UVM (or edit `targets/local-nvme.env`).

## 1. Unpack and configure

```bash
scp kvbench-v3.zip client-1:~ && ssh client-1
unzip kvbench-v3.zip && cd kvbench-v3/kvbench && chmod +x *.sh *.py tests/*.sh
cp cluster.env.example cluster.env && vi cluster.env
```

| Variable | Value |
|---|---|
| `HOSTS`, `SSH_USER` | the 6 client IPs (client-1 first), your lab user |
| `REMOTE_DIR` | `/opt/kvbench-v3` |
| `S3_HTTP_ENDPOINT`, `S3_HTTPS_ENDPOINT`, `S3_RDMA_ENDPOINT`, `S3_BUCKET`, `AWS_*` | Objects |
| `NFS_EXPORT` | e.g. `nfs-server:/kvcache` |
| `SHARED_TARGET`, `LOCAL_TARGET` | defaults for runs (`s3-rdma`, `local-nvme`); override per command |

Targets live in `targets/*.env` (`python3 targets.py` lists them). If Objects rejects
cuObject's DC token, set `CUFILE_ENV_PATH_JSON=${KVBENCH_DIR}/cuobj_ext.json` (RC) in
`targets/s3-rdma.env`.

## 2. Install and check

```bash
./deploy.sh && ./deploy.sh --rdma          # every host: "setup complete", "connected to RDMA fabric: True"
cd /opt/kvbench-v3
./venv/bin/pip install -q "moto[server]" && ./tests/test_e2e.sh     # ~15 min, must end ALL OK
./mount.sh nfs-rdma && ./mount.sh nfs-tcp && ./mount.sh local-nvme # mounts + records options per host
source cluster.env; for h in "${HOSTS[@]}"; do ssh $h "cd /opt/kvbench-v3 && source cluster.env && \
  CUFILE_ENV_PATH_JSON=/opt/kvbench-v3/cuobj.json ./venv/bin/python rdma_check.py"; done   # both MATCH
```

## 3. Storage curves (about 10 minutes per target and background level)

Same object size as the workload (Mixtral TP8 chunks). Make `SET_GIB × 6` larger than the
storage cache so the shared numbers are flash numbers.

```bash
export MODEL=mixtral-8x22b TP=8 GPU=H100 BG="0 2"
SET_GIB=512 STORAGE_CACHE_GIB=<objects cache GiB> ./curves.sh s3-rdma s3r
SET_GIB=512 STORAGE_CACHE_GIB=<objects cache GiB> ./curves.sh s3-tcp  s3t
SET_GIB=512 ./curves.sh nfs-rdma nfsr
SET_GIB=512 ./curves.sh nfs-tcp  nfst
SET_GIB=256 ./curves.sh local-nvme nvme
```

Each gives `curves/<name>-bg0/curve.md` and `-bg2/curve.md`: GB/s and latency per in-flight
level, the knee, and the resume probe (one 32k-token session fetched under load). The S3 knee
should be near the ~50 GB/s Objects can do; if it stalls far below with low client CPU, look at
the storage or network first.

## 4. Size the 128-GPU fleet and pick rates

128 GPUs = 16 eight-GPU servers on 6 clients. Find how session concurrency scales with arrival
rate for your trace (reuse v1's 2000-session agentic trace; it is cloned if a rate needs more):

```bash
mkdir -p traces && cp /opt/kvbench/traces/agentic_lab_2000s.jsonl traces/
FLEET="--trace traces/agentic_lab_2000s.jsonl --model mixtral-8x22b --gpu H100 --tp 8 \
  --nodes 6 --hosts 16 --dram-kv-gib 1365 --duration-s 3600"
./venv/bin/python schedule.py build $FLEET --tiers shared --shared-cap-gib 20000 --arrival-rate 0.2 \
  --out sched/probe > /dev/null
python3 -c "import json;s=json.load(open('sched/probe/summary.json'));print(s['concurrency']);\
print('gpu',s['gpu_feasibility']);print('shared',s['tiers']['shared'])"
./venv/bin/python analyze.py curve --logs curves/s3r-bg2 --sched sched/probe | grep Predicted
```

- Live sessions and per-tier GB/s scale roughly linearly with the rate. Choose a top rate whose
  GPU `peak_minute_util` stays at or below ~0.9: above 1.0 no real 16-server fleet could
  generate that load (the schedule warns).
- The curve's prediction is the session count the target should support; set `RATES` to about
  0.75×, 1× and 1.25× of the rate that gives it.

## 5. Sessions ladders (one hour per rate)

Shared tier only, S3 over RDMA:

```bash
BUILD="$FLEET --tiers shared --shared-cap-gib 20000" RATES="<r1> <r2> <r3>" \
STORAGE_NODES=<objects nodes> STORAGE_CACHE_GIB=<objects cache GiB> SHARED_TARGET=s3-rdma \
EXTRA="--duration 3600" nohup ./sessions.sh s3r-shared > s3r-shared.out 2>&1 &
tail -f runs/s3r-shared-sessions.log
```

Then one change at a time:

| Run | Change |
|---|---|
| S3 over TCP | `SHARED_TARGET=s3-tcp` (and `s3-boto` for the same client stack as RDMA) |
| NFS over RDMA / TCP | `SHARED_TARGET=nfs-rdma` / `nfs-tcp` |
| Local NVMe only | `BUILD="$FLEET --tiers local --local-cap-gib <GiB per server>"` |
| Local + shared | `BUILD="$FLEET --tiers both --local-cap-gib <GiB> --shared-cap-gib 20000"` |
| Offload on eviction | add `--preset evict-chain` to BUILD |
| Stateless routing | add `--routing random` to BUILD |
| FP8 KV | add `--kv-bytes 1` to BUILD |

Local capacity is per GPU server; each UVM holds 2.67 servers' worth, so
`--local-cap-gib` × 2.67 must fit its NVMe. Value of the shared tier at one rate:
`./venv/bin/python analyze.py compare --runs runs/nvme-r<r> runs/nvme-s3r-r<r>`.

## 6. Results

| File | Contents |
|---|---|
| `curves/<name>-bg<W>/curve.md` | storage curve, knee, resume probe, prediction |
| `runs/<prefix>-sweep.md` (+ `.svg`) | the answer: sessions and GPUs supported, resume p95 vs sessions |
| `runs/<prefix>-r<rate>/report.md`, `result.json` | full scorecard per rate: turn gates, per-tier gates, validity |
| `runs/<a>-compare.md` | side-by-side runs; value of the shared tier |
| `runs/mounts/<target>/` | how each filesystem target was mounted on each host |

## If something goes wrong

| Symptom | Fix |
|---|---|
| `deploy_*.log` shows apt or pip errors | rerun `./deploy.sh`; it is safe to repeat |
| Objects rejects the cuObject token | RC config: `cuobj_ext.json` in `targets/s3-rdma.env`; ask the Objects team about the header limit |
| `mount.sh` fails for nfs-rdma | `modprobe rpcrdma`; check port 20049 and that the export allows RDMA |
| First rate INVALID | clients busy: `EXTRA="--duration 3600 --no-log-objects"`, or fewer `--get-inflight` |
| "late ... storage backlog" warning | that rate is over the storage limit (scored FAIL on M2) |
| M1 UNSCORED at low rates | fewer than 100 long resumes: run longer or raise the rate |
| Bucket or NVMe fills | lower `--shared-cap-gib` / `--local-cap-gib`; `CLEANUP=1` (default) deletes each step |
