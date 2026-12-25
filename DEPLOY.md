# Deploying kvbench in the lab (128-GPU KV-cache test)

KV-cache means key-value cache.

This guide installs kvbench at `/opt/kvbench` on every physical client host, measures the storage
curve of each target, and then finds how many concurrent sessions each topology supports. Run
everything on the controller, which is `HOSTS[0]`, the first client host. The controller is also
fleet rank 0 and the default aeiou coordinator. For scoring background see
[docs/METHOD.md](docs/METHOD.md); for a full reference see [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Client hosts: any number P >= 1

kvbench does not assume a physical client count. Let:

- **V** = virtual inference nodes (`--vnodes V`), the simulated GPU fleet. The 128-GPU workload
  below uses V = 16 eight-GPU servers.
- **P** = physical client hosts, the entries of `HOSTS` in `cluster.env` (`--nodes P`).

Any `P >= 1` client hosts can drive any V. Virtual node v runs on host `v % P`, or on the host
named by `--placement`. Routing, tier capacities and the tier simulation all run over the V
virtual nodes, so the simulated workload and its `storage_io_fingerprint` are the same for every P
(shape invariance; see [docs/ARCHITECTURE_V4.md](docs/ARCHITECTURE_V4.md), section 3). P only
decides how much client CPU, NIC (network interface card) and memory is available to issue the I/O. With more than one
host, the clients run as ranks of one aeiou fleet run, coordinated from rank 0 (`HOSTS[0]`).

```bash
# Illustrative only: a four-host cluster. Use as many hosts as your lab has.
HOSTS=("client-0" "client-1" "client-2" "client-3")
P=${#HOSTS[@]}          # physical client hosts; pass --nodes "$P" when building schedules
```

## 0. Before you start

- `P >= 1` Ubuntu 24.04 LTS client hosts (UVMs: the lab's Ubuntu virtual machines), with
  passwordless SSH (Secure Shell) from the controller (`HOSTS[0]`) to every host, including itself, and sudo on
  each. `setup.sh` warns on other Ubuntu versions. Ubuntu 24.04 LTS standard security
  maintenance runs through May 2029 ([Ubuntu release cycle](https://ubuntu.com/about/release-cycle)).
- A built `bin/aeiou` on the controller (`./scripts/build_aeiou.sh --copy` from the repository
  root). The build prerequisites are in [README.md](README.md): rustup, Rust 1.99.1,
  `nightly-2026-10-15` with `rust-src`, `bpf-linker` v0.12.0, `zstd`, `cc`, `ar`, `git`, and
  network access to [FileSystemGuy/aeiou](https://github.com/FileSystemGuy/aeiou).
- S3 (S3-compatible object API): the Objects test bucket, access keys, and HTTP/HTTPS endpoints. `S3_RDMA_ENDPOINT` is
  optional: if it is unset, `s3-rdma` uses `S3_HTTP_ENDPOINT`. An unset variable is not used as
  a literal endpoint.
- S3 over RDMA (remote direct memory access) (`s3-rdma`): an RDMA NIC in each client, `libcuobjclient.so.1`, and an aeiou built
  with `--features cuobj` (`scripts/build_aeiou.sh --cuobj --copy`). NVIDIA's cuObject client
  getting-started notes require CUDA (Compute Unified Device Architecture) Toolkit 13.1.1 or later, an NVIDIA GPU driver compatible
  with that toolkit, ConnectX-5 or newer, and the RDMA libraries
  ([cuObject getting started](https://docs.nvidia.com/gpudirect-storage/cuobject/cuobject-client-release-notes/getting-started.html)).
  The same notes say configuration-file selection uses `CUOBJ_ENV_PATH_JSON` or `/etc/cuobj.json`.
- NFS (Network File System): an export (`NFS_EXPORT`) reachable over RDMA (remote direct memory access, port 20049) and TCP (Transmission Control Protocol), for the `nfs-*` targets.
- Local tier: an NVMe (non-volatile memory express) filesystem mounted at `/mnt/nvme` on each client host (or change
  `targets/local-nvme.env`).
- A results directory on a filesystem separate from the POSIX (local-file interface) data under test. The default is
  `/dev/shm/kvbench-results` (`KVBENCH_RESULTS`).

## 1. Unpack and configure

```bash
git clone https://github.com/fincherjc/kvbench.git
cd kvbench
# git clone checks out the default branch, main. If the revision you are reading
# is not on main yet, check out that branch or commit before building.
./scripts/build_aeiou.sh --copy          # add --cuobj for s3-rdma
cd kvbench
cp cluster.env.example cluster.env && vi cluster.env
```

The repository root holds `README.md`, `DEPLOY.md`, `docs/`, `kvbench/`, `scripts/` and
`third_party/`; the runnable kit is its `kvbench/` subdirectory. `deploy.sh` copies the kit to
`$REMOTE_DIR` and copies `bin/aeiou`, `scripts/`, and `third_party/` into the parent of
`$REMOTE_DIR` (default parent `/opt`). If `bin/aeiou` is missing, `setup.sh` builds it with
`scripts/build_aeiou.sh` (a Rust toolchain is required on that host). That script applies the
aeiou patches in `third_party/aeiou-pr/`; pass `--cuobj` to build S3/RDMA support.

| Variable | Value |
|---|---|
| `HOSTS`, `SSH_USER` | the P client hosts in node order (controller first), and your lab user |
| `REMOTE_DIR` | `/opt/kvbench` |
| `S3_HTTP_ENDPOINT`, `S3_HTTPS_ENDPOINT`, `S3_RDMA_ENDPOINT`, `S3_BUCKET`, `AWS_*` | Objects endpoint, bucket and credentials |
| `NFS_EXPORT` | e.g. `nfs-server:/kvcache` |
| `SHARED_TARGET`, `LOCAL_TARGET` | default targets for runs (`s3-rdma`, `local-nvme` in the example file); override per command |

Targets live in `targets/*.env` (`python3 targets.py` lists them): `s3-tcp`, `s3-tls`,
`s3-rdma`, `nfs-rdma`, `nfs-rdma-pnfs`, `nfs-tcp`, `nfs-rdma-uncached`, `nfs-tcp-uncached` and `local-nvme`.
The uncached NFS targets mount with `lookupcache=none,actimeo=0`, so every lookup reaches the
server. The shipped `cuobj.json` sets `rdma_transport_type` to `DC_V1`. If the Objects endpoint
rejects that token, set `CUOBJ_ENV_PATH_JSON=${KVBENCH_DIR}/cuobj_ext.json` in
`targets/s3-rdma.env`. `cuobj_ext.json` sets `rdma_transport_type` to `EXT_RC_V1`.
NVIDIA documents that the cuObject client does not select its configuration through
`CUFILE_ENV_PATH_JSON`.

## 2. Install and check

```bash
./deploy.sh && ./deploy.sh --rdma          # every host: "setup complete", "setup-rdma complete"
cd /opt/kvbench
./tests/test_e2e.sh     # one-machine POSIX unittest suite through /opt/bin/aeiou
./mount.sh nfs-rdma && ./mount.sh nfs-tcp && ./mount.sh local-nvme  # mount + record options per host
source cluster.env; for h in "${HOSTS[@]}"; do ssh $h "ibv_devinfo | grep -E 'hca_id|state'"; done
```

`./deploy.sh --rdma` is only needed for `s3-rdma`. It installs the NVIDIA cuObject client
libraries from NVIDIA's CUDA repository on each host (kvbench never distributes them) and writes
each host's RDMA interface addresses into `cuobj.json`, `cuobj_ext.json` and `cufile.json`.
`s3-rdma` selects `cuobj.json` through `CUOBJ_ENV_PATH_JSON`. `cufile.json` is the GPUDirect
Storage file written beside them; cuObject configuration-file selection does not use it.
`./mount.sh TARGET` records `findmnt`/`nfsstat` output per host in `runs/mounts/<target>/`.
An NFS target that is already mounted is not remounted, so unmount first
(`./mount.sh TARGET umount`) when switching between a cached and an uncached NFS target on the
same mount point.

## 3. Storage curves (ceiling probes)

`curves.sh TARGET NAME` runs aeiou flat out on every client host at several in-flight widths, with
KV-sized objects (default `OBJECT_BYTES=7340032`, one Mixtral TP8 object of 7 MiB; TP8 means tensor parallel size 8):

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
| `COUNT` | 256 | objects per probe, per host |

Each run writes `curves/<name>/curve.md`: read and write GB/s per width (summed over the P hosts),
whether client headroom held on every host, and the peak read bandwidth with its width. If the peak
stalls far below what the storage can do while client headroom fails, the clients are the limit:
add client hosts (the workload does not change). If it stalls while the clients are healthy, look
at the storage or the network.

## 4. Size the 128-GPU fleet and pick rates

128 GPUs = 16 eight-GPU servers = `--vnodes 16`, on however many client hosts you have. Find how
session concurrency scales with arrival rate for your trace (the schedule clones trace sessions,
with fresh block ids, when a rate needs more). `traces/trace.jsonl` is an operator-supplied
inference trace in a format `schedule.py` accepts (`aiperf`, `mooncake`, `azure`, `sharegpt`,
`agentx`, or `prompt-trace`). This repository does not ship that lab trace. The one-machine
self-test uses `tests/mini_trace.jsonl.gz`.

```bash
source cluster.env; P=${#HOSTS[@]}
mkdir -p traces && cp /path/to/your-inference-trace.jsonl traces/trace.jsonl
# --tp 8 is the tensor-parallel size (GPUs per simulated server)
FLEET="--trace traces/trace.jsonl --model mixtral-8x22b --gpu H100 --tp 8 \
  --vnodes 16 --nodes $P --duration-s 3600"
python3 schedule.py build $FLEET --tiers shared --shared-cap-gib 20000 --arrival-rate 0.2 \
  --out sched/probe > /dev/null
python3 -c "import json;s=json.load(open('sched/probe/summary.json'));print(s['concurrency']);\
print('gpu',s['gpu_feasibility']);print('shared',s['tiers']['shared']);print(s['working_set']);\
print(s['topology']['dram_kv_gib_per_vnode'], s['storage_io_fingerprint']['sha256'])"
```

Simulated DRAM (dynamic random-access memory) per virtual node uses the default
`min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)`, which is 578.7 GiB for
Mixtral TP8 on H100. The GPU KV pool is the simulated HBM (high-bandwidth memory) KV.
Pass `--dram-kv-gib` only to set it explicitly.

- Live sessions and per-tier GB/s scale roughly linearly with the arrival rate. Choose a top rate
  whose GPU `peak_minute_util` stays at or below about 0.9. Above 1.0, no real 16-server fleet
  could generate that load, and the schedule prints a warning.
- Compare the schedule's per-tier read GB/s with the curve's peak read bandwidth to estimate the
  session count the target should support. Set `RATES` to about 0.75x, 1x and 1.25x the rate that
  gives it.
- `working_set` shows how many of the scheduled sessions are clones of trace sessions. Heavy
  cloning means less cross-session reuse than a larger trace would give.

## 5. Sessions ladders (one hour per rate)

Shared tier only, S3 over RDMA:

```bash
BUILD="$FLEET --tiers shared --shared-cap-gib 20000" RATES="<r1> <r2> <r3>" \
STORAGE_NODES=<objects nodes> STORAGE_CACHE_GIB=<objects cache GiB> SHARED_TARGET=s3-rdma \
nohup ./sessions.sh s3r-shared > s3r-shared.out 2>&1 &
tail -f runs/s3r-shared-sessions.log
```

`sessions.sh` always replays at real time (speedup 1). It stops the ladder after an `INVALID`
run, and after a `FAIL` unless `STOP_ON_FAIL=0`.

Then change one thing at a time:

| Run | Change |
|---|---|
| S3 over TCP | `SHARED_TARGET=s3-tcp` |
| NFS over RDMA / TCP | `SHARED_TARGET=nfs-rdma` / `nfs-tcp` |
| NFS with uncached lookups | `SHARED_TARGET=nfs-rdma-uncached` / `nfs-tcp-uncached` |
| Local NVMe only | `BUILD="$FLEET --tiers local --local-cap-gib <GiB per server>"` |
| Local + shared | `BUILD="$FLEET --tiers both --local-cap-gib <GiB> --shared-cap-gib 20000"` |
| Offload on eviction | add `--preset evict-chain` to BUILD |
| Stateless routing | add `--routing random` to BUILD |
| FP8 (8-bit float) KV | add `--kv-bytes 1` to BUILD |
| Sensitivity checks | `EXTRA="--store-lanes N"` or `EXTRA="--dir-sharding hex2"` (defaults: 1 write lane, flat layout) |

Local capacity is per virtual node (GPU server). A client host that carries k virtual nodes
(`summary.json` `topology.vnodes_per_host`) needs about k x `--local-cap-gib` of NVMe.
To compare a local-only run with a local + shared run at one rate:
`python3 analyze.py compare --runs runs/nvme-only-r<r> runs/nvme-s3r-r<r>`.

## 6. Results

| File | Contents |
|---|---|
| `curves/<name>/curve.md`, `curve.json` | storage curve: read/write GB/s per width, headroom, peak |
| `runs/<prefix>-sweep.md` | the answer: highest passing load in live sessions and GPUs |
| `runs/<prefix>-r<rate>/report.md`, `result.json` | scorecard per rate: verdict, gates (M5, M2-M4, M1), headline metrics, audit hashes, clock offsets, working set |
| `runs/<a>-compare.md` | side-by-side runs |
| `runs/mounts/<target>/` | how each filesystem target was mounted on each host |

## If something goes wrong

| Symptom | Fix |
|---|---|
| `deploy_*.log` shows apt errors | rerun `./deploy.sh`; it is safe to repeat |
| `ERROR: schedule ... has N nodes but HOSTS has P` | rebuild with `--nodes "$P"` (P = number of `HOSTS`) |
| `--s3 rdma` fails at start | check that `bin/aeiou` was built with `--cuobj` and that `libcuobjclient.so.1` is installed |
| Objects rejects the cuObject token | Point `CUOBJ_ENV_PATH_JSON` at `cuobj_ext.json` (`EXT_RC_V1`) in `targets/s3-rdma.env`; ask the Objects team about the header limit |
| `mount.sh` fails for nfs-rdma | `modprobe rpcrdma`; check port 20049 and that the export allows RDMA |
| First rate `INVALID` | clients busy (headroom gate or aeiou host lateness): add client hosts and rebuild with the new `--nodes P` (shape invariance keeps the workload identical), use fewer `--read-lanes`, or lower the rate |
| `INVALID` with an audit mismatch | the clients did not run the same trace, schedule, summary or target file; redeploy and rebuild |
| `INVALID` with clock skew | fix NTP (Network Time Protocol; `chronyc tracking`) on the named clients; the limit is `KVBENCH_MAX_CLOCK_SKEW_MS` (default 50 ms) |
| `FAIL` on M2 (read keep-up < 0.95) with healthy clients | that rate is over the storage read limit |
| M1 `unscored` at low rates | fewer than 100 long resumes: run longer or raise the rate |
| Bucket or NVMe fills | lower `--shared-cap-gib` / `--local-cap-gib`; `CLEANUP=1` (the default) deletes each step's objects |
