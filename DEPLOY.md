# Deploying kvbench in the lab (128-GPU KV-cache test)

Installs kvbench at `/opt/kvbench` on every physical client host, measures each target's
storage curve, then finds how many concurrent sessions each topology supports. Run everything
on the controller, which is `HOSTS[0]` (the first client host; it is also fleet rank 0 and the
default aeiou coordinator). Scoring background: `docs/METHOD.md`. Reference: `docs/RUNBOOK.md`.

## Client hosts: any number P >= 1

kvbench does not assume a physical client count. Let:

- **V** = virtual inference nodes (`--vnodes V`), the simulated GPU fleet. The 128-GPU workload
  below is V = 16 eight-GPU servers.
- **P** = physical client hosts, the entries of `HOSTS` in `cluster.env` (`--nodes P`).

Any `P >= 1` client hosts can drive any V: virtual node v runs on host `v % P` (or on the host
given by `--placement`), and because routing, tier capacities and the tier simulation all run
over the V virtual nodes, the simulated workload and its `storage_io_fingerprint` are the same
for every P (shape invariance; see `docs/ARCHITECTURE_V4.md`, section 3). P only decides how much
client CPU, NIC and RAM is available to issue the I/O. With more than one host, the clients run
as ranks of one aeiou fleet run, coordinated from rank 0 (`HOSTS[0]`).

```bash
# Illustrative only: a four-host cluster. Use as many hosts as your lab has.
HOSTS=("client-0" "client-1" "client-2" "client-3")
P=${#HOSTS[@]}          # physical client hosts; pass --nodes "$P" when building schedules
```

## 0. Before you start

- P >= 1 Ubuntu 24.04 client hosts (UVMs), passwordless SSH from the controller (`HOSTS[0]`) to every
  host (including itself), sudo on each. `setup.sh` warns on other Ubuntu versions.
- S3: the Objects test bucket, keys, HTTP/HTTPS endpoints, and the RDMA endpoint if different.
- NFS: an export reachable over RDMA (port 20049) and TCP, for `nfs-rdma` / `nfs-tcp`.
- Local tier: an NVMe filesystem mounted at `/mnt/nvme` on each client host (or edit `targets/local-nvme.env`).

## 1. Unpack and configure

```bash
scp <kvbench archive>.zip client-0:~ && ssh client-0   # client-0 = the controller, HOSTS[0]
unzip <kvbench archive>.zip && cd <repository root>/kvbench && chmod +x *.sh *.py tests/*.sh
cp cluster.env.example cluster.env && vi cluster.env
```

`<repository root>` is the unpacked top-level directory, whatever it is named. It holds
`DEPLOY.md`, `docs/`, `kvbench/`, `scripts/` and `third_party/`; the runnable kit is its `kvbench/` subdirectory. If `bin/aeiou` is missing,
`setup.sh` builds it with `scripts/build_aeiou.sh` (Rust toolchain required).

| Variable | Value |
|---|---|
| `HOSTS`, `SSH_USER` | the P client hosts in node order (the controller first), your lab user |
| `REMOTE_DIR` | `/opt/kvbench` |
| `S3_HTTP_ENDPOINT`, `S3_HTTPS_ENDPOINT`, `S3_RDMA_ENDPOINT`, `S3_BUCKET`, `AWS_*` | Objects |
| `NFS_EXPORT` | e.g. `nfs-server:/kvcache` |
| `SHARED_TARGET`, `LOCAL_TARGET` | defaults for runs (`s3-rdma`, `local-nvme`); override per command |

Targets live in `targets/*.env` (`python3 targets.py` lists them). If Objects rejects
cuObject's DC token, set `CUFILE_ENV_PATH_JSON=${KVBENCH_DIR}/cuobj_ext.json` (RC) in
`targets/s3-rdma.env`.

## 2. Install and check

```bash
./deploy.sh && ./deploy.sh --rdma          # every host: "setup complete", "setup-rdma complete"
cd /opt/kvbench
./tests/test_e2e.sh     # unittest suite through bin/aeiou; MinIO at ~/.local/aeiou-tools/minio
./mount.sh nfs-rdma && ./mount.sh nfs-tcp && ./mount.sh local-nvme # mounts + records options per host
source cluster.env; for h in "${HOSTS[@]}"; do ssh $h "ibv_devinfo | grep -E 'hca_id|state'"; done
```

`./deploy.sh --rdma` is only needed for `s3-rdma`; it installs the NVIDIA cuObject client
libraries from NVIDIA's CUDA repository on each host (kvbench never distributes them).

## 3. Storage curves (ceiling probes)

`curves.sh TARGET NAME` runs aeiou flat out on every client host at several in-flight widths,
with KV-sized objects (default `OBJECT_BYTES=7340032`, one Mixtral TP8 object of 7 MiB):

```bash
./curves.sh s3-rdma s3r
./curves.sh s3-tcp  s3t
./curves.sh nfs-rdma nfsr
./curves.sh nfs-tcp  nfst
OBJECT_BYTES=7340032 WIDTHS=8,16,32,64,128 COUNT=256 ./curves.sh local-nvme nvme
```

| Setting | Default | Meaning |
|---|---|---|
| `OBJECT_BYTES` | 7340032 | object size of each GET/PUT |
| `WIDTHS` | `8,16,32,64,128` | in-flight widths, one probe each, per host |
| `COUNT` | 256 | objects per probe |

Each gives `curves/<name>/curve.md`: read and write GB/s per width (summed over the P hosts),
whether client headroom held, and the peak read bandwidth. If the peak stalls far below what the
storage can do while client headroom fails, the clients are the limit: add client hosts (the
workload does not change). If it stalls with healthy clients, look at the storage or network.

## 4. Size the 128-GPU fleet and pick rates

128 GPUs = 16 eight-GPU servers = `--vnodes 16`, on however many client hosts you have. Find how
session concurrency scales with arrival rate for your trace (the schedule clones trace sessions
if a rate needs more):

```bash
source cluster.env; P=${#HOSTS[@]}
mkdir -p traces && cp /path/to/agentic_lab_2000s.jsonl traces/
FLEET="--trace traces/agentic_lab_2000s.jsonl --model mixtral-8x22b --gpu H100 --tp 8 \
  --vnodes 16 --nodes $P --duration-s 3600"
python3 schedule.py build $FLEET --tiers shared --shared-cap-gib 20000 --arrival-rate 0.2 \
  --out sched/probe > /dev/null
python3 -c "import json;s=json.load(open('sched/probe/summary.json'));print(s['concurrency']);\
print('gpu',s['gpu_feasibility']);print('shared',s['tiers']['shared']);print(s['topology']['dram_kv_gib_per_vnode'], s['storage_io_fingerprint']['sha256'])"
```

Simulated DRAM per virtual node uses the default
`min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)` (578.7 GiB for
Mixtral TP8 on H100); pass `--dram-kv-gib` only to override it.

- Live sessions and per-tier GB/s scale roughly linearly with the rate. Choose a top rate whose
  GPU `peak_minute_util` stays at or below ~0.9: above 1.0 no real 16-server fleet could
  generate that load (the schedule warns).
- Compare the schedule's per-tier read GB/s with the curve's peak read bandwidth to estimate the
  session count the target should support; set `RATES` to about 0.75x, 1x and 1.25x of the rate
  that gives it.

## 5. Sessions ladders (one hour per rate)

Shared tier only, S3 over RDMA:

```bash
BUILD="$FLEET --tiers shared --shared-cap-gib 20000" RATES="<r1> <r2> <r3>" \
STORAGE_NODES=<objects nodes> STORAGE_CACHE_GIB=<objects cache GiB> SHARED_TARGET=s3-rdma \
nohup ./sessions.sh s3r-shared > s3r-shared.out 2>&1 &
tail -f runs/s3r-shared-sessions.log
```

`sessions.sh` always replays at real time (speedup 1).

Then one change at a time:

| Run | Change |
|---|---|
| S3 over TCP | `SHARED_TARGET=s3-tcp` |
| NFS over RDMA / TCP | `SHARED_TARGET=nfs-rdma` / `nfs-tcp` |
| Local NVMe only | `BUILD="$FLEET --tiers local --local-cap-gib <GiB per server>"` |
| Local + shared | `BUILD="$FLEET --tiers both --local-cap-gib <GiB> --shared-cap-gib 20000"` |
| Offload on eviction | add `--preset evict-chain` to BUILD |
| Stateless routing | add `--routing random` to BUILD |
| FP8 KV | add `--kv-bytes 1` to BUILD |

Local capacity is per virtual node (GPU server). A client host that carries k virtual nodes
(`summary.json` `topology.vnodes_per_host`) needs about k x `--local-cap-gib` of NVMe.
Value of the shared tier at one rate:
`python3 analyze.py compare --runs runs/nvme-r<r> runs/nvme-s3r-r<r>`.

## 6. Results

| File | Contents |
|---|---|
| `curves/<name>/curve.md` | ceiling curve: read/write GB/s per width, headroom, peak |
| `runs/<prefix>-sweep.md` | the answer: sessions and GPUs supported, resume p95 vs sessions |
| `runs/<prefix>-r<rate>/report.md`, `result.json` | full scorecard per rate: turn gates, per-tier gates, validity |
| `runs/<a>-compare.md` | side-by-side runs; value of the shared tier |
| `runs/mounts/<target>/` | how each filesystem target was mounted on each host |

## If something goes wrong

| Symptom | Fix |
|---|---|
| `deploy_*.log` shows apt errors | rerun `./deploy.sh`; it is safe to repeat |
| `ERROR: schedule ... has N nodes but HOSTS has P` | rebuild with `--nodes "$P"` (P = number of `HOSTS`) |
| Objects rejects the cuObject token | RC config: `cuobj_ext.json` in `targets/s3-rdma.env`; ask the Objects team about the header limit |
| `mount.sh` fails for nfs-rdma | `modprobe rpcrdma`; check port 20049 and that the export allows RDMA |
| First rate INVALID | clients busy (headroom gate or aeiou host lateness): add client hosts and rebuild with the new `--nodes P` (shape invariance keeps the workload identical), use fewer `--read-lanes`, or lower the rate |
| FAIL on M2 (read keep-up < 0.95) with healthy clients | that rate is over the storage read limit |
| M1 UNSCORED at low rates | fewer than 100 long resumes: run longer or raise the rate |
| Bucket or NVMe fills | lower `--shared-cap-gib` / `--local-cap-gib`; `CLEANUP=1` (default) deletes each step |
