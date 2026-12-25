# kvbench runbook: P client hosts (any P >= 1), Ubuntu 24.04

From empty VMs (virtual machines) to a scored answer for a KV-cache (key-value cache) storage test. What the numbers mean is in [METHOD.md](METHOD.md); the
128-GPU lab walk-through is [../DEPLOY.md](../DEPLOY.md); the architecture is in
[ARCHITECTURE_V4.md](ARCHITECTURE_V4.md).

Clone the public repository before the steps below:

```bash
git clone https://github.com/fincherjc/kvbench.git
cd kvbench
# git clone checks out the default branch, main. If the revision you are reading
# is not on main yet, check out that branch or commit before continuing.
```

kvbench does not assume a physical client count. **P** is the number of physical client hosts
(UVMs: the lab's Ubuntu virtual machines) listed in `HOSTS` in `cluster.env`, and **V** is the number of virtual inference nodes
(`--vnodes V`), the simulated GPU fleet. Any `P >= 1` hosts can drive any V without changing the
simulated workload (shape invariance): virtual node v runs on host `v % P`, and the storage I/O
stream and its `storage_io_fingerprint` are the same for every P. The controller is `HOSTS[0]`,
which is also fleet rank 0 and the default aeiou coordinator. Build schedules with
`--nodes "$P"` so the schedule has one `node<p>.jsonl` per host.

## 1. Lab

| Item | Requirement |
|---|---|
| Client UVMs | P x Ubuntu 24.04 LTS (`setup.sh` warns on other versions), each with a vNIC (virtual network interface card) on the storage data network. Ubuntu 24.04 LTS standard security maintenance runs through May 2029 ([Ubuntu release cycle](https://ubuntu.com/about/release-cycle)). Size each one so the clients are not the bottleneck (headroom gates); add hosts rather than changing the workload if they are. `HOSTS[0]` is also the controller |
| RDMA (`s3-rdma`, NFS over RDMA) | RDMA is remote direct memory access. NFS is the Network File System. A ConnectX-5 or newer function in each UVM (SR-IOV VF: single-root I/O virtualization virtual function, or passthrough), RoCEv2 (RDMA over Converged Ethernet version 2) to the storage RDMA interfaces. NVIDIA's ConnectX-5 user manual says the ConnectX-5 product line has moved to end-of-life ([ConnectX-5 manual](https://networking-docs.nvidia.com/connectx5enhw/)); ConnectX-6 or newer meets the cuObject minimum and is not that EOL (end-of-life) generation. |
| Local tier (`local-nvme`) | An NVMe (non-volatile memory express) device per UVM with an XFS (a Linux filesystem) mounted at `/mnt/nvme` |
| Shared storage | An S3 (S3-compatible object API) bucket and keys, and/or an NFS export (`NFS_EXPORT`) |
| Clocks | chrony on every UVM (installed and started by `setup.sh`); clock offsets over 50 ms (`KVBENCH_MAX_CLOCK_SKEW_MS`) make a run INVALID |
| Results | `KVBENCH_RESULTS` (default `/dev/shm/kvbench-results`) on a filesystem separate from POSIX (local-file interface) data; for multi-host runs it must be shared by every client |
| aeiou | `bin/aeiou` at the repository root, built with `scripts/build_aeiou.sh` (add `--cuobj` for `s3-rdma`). Build tools are listed in [../README.md](../README.md). |

## 2. Install and targets

Build `bin/aeiou` on the controller first (`../scripts/build_aeiou.sh --copy` from `kvbench/`,
or `scripts/build_aeiou.sh --copy` from the repository root). Then:

```bash
cd kvbench
cp cluster.env.example cluster.env && vi cluster.env   # HOSTS, endpoints, keys, NFS_EXPORT, SHARED/LOCAL_TARGET
./deploy.sh            # packages, sysctls, and bin/aeiou plus scripts/ and third_party/ beside /opt/kvbench
./deploy.sh --rdma     # cuObject client runtime for s3-rdma
python3 targets.py     # list targets
```

If `S3_RDMA_ENDPOINT` is unset, `s3-rdma` uses `S3_HTTP_ENDPOINT`.

A **target** is a file in `targets/` that says how to reach one tier: its backend (`s3`,
`s3rdma` or `fs`, all executed by aeiou) and its settings. Shipped targets:

| Target | Tier | Backend | Notes |
|---|---|---|---|
| `s3-tcp` | shared | aeiou S3 async, HTTP | `S3_HTTP_ENDPOINT` |
| `s3-tls` | shared | aeiou S3 async, HTTPS (HTTP over TLS, Transport Layer Security) | `S3_HTTPS_ENDPOINT` |
| `s3-rdma` | shared | cuObject (`aeiou --s3 rdma`) | `cuobj.json` (`rdma_transport_type` `DC_V1`), selected by `CUOBJ_ENV_PATH_JSON`; point that variable at `cuobj_ext.json` (`EXT_RC_V1`) if the endpoint rejects the `DC_V1` token |
| `nfs-rdma` | shared | files, O_DIRECT (open flag that bypasses the page cache) | `vers=4.2,proto=rdma,port=20049,nconnect=1,rsize=1048576,wsize=1048576,hard,lookupcache=positive,actimeo=1` |
| `nfs-rdma-pnfs` | shared | files, O_DIRECT | size-matched pNFS client: `vers=4.2,proto=rdma,port=20049,nconnect=1,rsize=1048576,wsize=1048576,hard`; see [PROOF_OF_FIDELITY.md](PROOF_OF_FIDELITY.md) |
| `nfs-tcp` | shared | files, O_DIRECT | `vers=4.2,proto=tcp,nconnect=16,rsize=1048576,wsize=1048576,hard,lookupcache=positive,actimeo=1` |
| `nfs-rdma-uncached` | shared | files, O_DIRECT | as `nfs-rdma`, with `lookupcache=none,actimeo=0`: every lookup reaches the server |
| `nfs-tcp-uncached` | shared | files, O_DIRECT | as `nfs-tcp`, with `lookupcache=none,actimeo=0` |
| `local-nvme` | local | files, O_DIRECT | per server; not shared; `/mnt/nvme/kvbench` |

Copy a target file to change options. Mount and record:

```bash
./mount.sh nfs-rdma        # mounts on all clients, prints findmnt/nfsstat per host -> runs/mounts/
./mount.sh nfs-rdma-pnfs   # size-matched pNFS client mount at /mnt/pnfs
./mount.sh local-nvme      # checks the mount, prints device and filesystem
./mount.sh nfs-rdma umount # unmount on all clients
```

A mount point that is already mounted is left as it is. The cached and uncached NFS targets use
the same mount points (`/mnt/kv-nfs-rdma`, `/mnt/kv-nfs-tcp`), so unmount before switching
between them. `nfs-rdma-pnfs` uses `/mnt/pnfs` so a size-matched replay can share the lab pNFS
mount; if that path is already mounted, `mount.sh` records the live options and creates
`/mnt/pnfs/kvbench`.

Checks: `./tests/test_e2e.sh` on the controller (the unittest suite, including POSIX runs
through `bin/aeiou`), and, for RDMA, `ibv_devinfo` on each client.

## 3. Storage curves (every target, before any run)

```bash
./curves.sh s3-rdma s3r
./curves.sh nfs-rdma nfsr
./curves.sh local-nvme nvme
```

| Setting | Default | Meaning |
|---|---|---|
| `OBJECT_BYTES` | 7340032 | object size of each GET/PUT (7 MiB = one Mixtral TP8 object; TP8 means tensor parallel size 8) |
| `WIDTHS` | `8,16,32,64,128` | in-flight widths, one ceiling probe each, per host |
| `COUNT` | 256 | objects per probe, per host |

Output: `curves/<name>/curve.md` (and `curve.json`) with read and write GB/s per width (summed
over the P hosts), whether client headroom held on every host at each width, and the peak read
bandwidth and its width. If the peak is limited while headroom fails, the clients are the limit:
add client hosts.

## 4. Schedules (session mode)

`traces/trace.jsonl` below is an operator-supplied inference trace. Supported formats are
`aiperf`, `mooncake`, `azure`, `sharegpt`, `agentx`, and `prompt-trace`
([ARCHITECTURE_V4.md](ARCHITECTURE_V4.md)). This repository ships only the self-test fixture
`tests/mini_trace.jsonl.gz`.

```bash
source cluster.env; P=${#HOSTS[@]}      # physical client hosts
# --tp 8 is the tensor-parallel size
python3 schedule.py build --trace traces/trace.jsonl --model mixtral-8x22b --gpu H100 --tp 8 \
  --vnodes 16 --nodes "$P" --trace-format auto \
  --tiers both --local-cap-gib 3000 --shared-cap-gib 20000 --preset write-through \
  --arrival-rate 0.3 --duration-s 3600 --out sched/both-r0.3
```

| Flag | Default | Meaning |
|---|---|---|
| `--trace`, `--trace-format` | required, `auto` | input trace; formats `auto`, `aiperf`, `mooncake`, `azure`, `sharegpt`, `agentx`, `prompt-trace` |
| `--model`, `--gpu`, `--tp` | required unless `--replay-preset`, required unless `--replay-preset`, 8 | model (`models.py`), GPU template (`gpuprofiles/`), tensor parallel size = GPUs per server |
| `--vnodes` | off | V virtual inference nodes = GPU servers in the simulated fleet (16 x TP8 = 128 GPUs) |
| `--nodes` | 1 with `--vnodes`; 6 without `--vnodes` | P physical client hosts that execute them; must equal the number of `HOSTS` |
| `--placement` | `mod` | virtual node -> host map: `mod` (v % P) or V comma-separated host indices |
| `--dram-kv-gib` | formula | explicit simulated DRAM (dynamic random-access memory) per virtual node (default `min(2 x GPU KV pool, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)`). |
| `--hbm-kv-gib` | from GPU template | explicit HBM (high-bandwidth memory) KV per virtual node |
| `--kv-bytes`, `--weight-bytes` | 2, model default | KV element bytes (2 = BF16 bfloat16 or FP16 16-bit float, 1 = FP8 8-bit float); weight bytes per parameter |
| `--chunk-tokens`, `--layer-groups` | 256, 1 | chunk size (128, 256 or 512); N objects per chunk |
| `--tiers`, `--local-cap-gib`, `--shared-cap-gib` | `shared`, none, 0 (unlimited) | topology and per-tier capacity (local per server; required for `local`/`both`) |
| `--preset` | `write-through` | `write-through` (LMCache-like), `evict-chain` (offload on eviction) or `custom` with policy overrides |
| `--replay-preset` | off | `b300-c2` fills the size-matched B300 + pNFS schedule defaults; explicit flags override |
| `--arrival-rate`, `--duration-s`, `--sessions` | 0, 0, 0 | session mode: sessions per second, for how long (sessions = rate x duration); or a fixed session count |
| `--node-input-tps`, `--stagger-s` | 0, 0 | rate mode: input tokens/s per client; spread of session starts |
| `--routing random` | `sticky` | stateless routing: resumes land on other servers (the shared tier matters more) |
| `--store-visibility-ms` | 0 | delay before a shared write becomes readable in the simulation |
| `--prefill-tps`, `--decode-tps` | from curve, 60 | prefill and decode speeds used for the simulated timeline |
| `--seed` | 1 | random seed |

`--arrival-rate` and `--node-input-tps` cannot be combined.

Read `summary.json`: `concurrency.mean_live_sessions`, `resumes_per_s`, `token_share`, per-tier
GB/s, `gpu_feasibility.peak_minute_util` (must stay <= 100%; aim for 50-90% at the top rate),
`working_set` (trace, unique and cloned sessions, unique blocks), `audit` hashes and
`storage_io_fingerprint`.

## 5. Sessions ladder

```bash
BUILD="--trace traces/trace.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --vnodes 16 --nodes $P \
  --tiers shared --shared-cap-gib 20000 --duration-s 3600" \
RATES="0.1 0.2 0.3 0.4" STORAGE_NODES=<n> STORAGE_CACHE_GIB=<cache> SHARED_TARGET=s3-rdma \
  ./sessions.sh s3r-shared
```

| `sessions.sh` setting | Default | Meaning |
|---|---|---|
| `BUILD` | required | `schedule.py build` arguments except `--arrival-rate` and `--out` |
| `RATES` | `"0.1 0.2 0.3"` | arrival rates (sessions/s), low to high |
| `STORAGE_NODES` | 1 | storage nodes behind the shared tier, for GPUs per storage node |
| `STORAGE_CACHE_GIB` | unset | storage-side cache size, passed to `analyze.py` |
| `STOP_ON_FAIL` | 1 | stop after the first FAIL |
| `CLEANUP` | 1 | delete each step's objects after scoring |
| `ANALYZE`, `EXTRA` | empty | extra `analyze.py` arguments; extra `runner.py host` arguments (e.g. `--read-lanes`, `--store-lanes`, `--dir-sharding`, `--write-style`) |

Pick `RATES` around the rate whose scheduled read GB/s matches the curve's peak read bandwidth
(about 0.75x, 1x, 1.25x). Results: `runs/<prefix>-r<rate>/report.md` per rate and
`runs/<prefix>-sweep.md`. Each step writes fresh keys (its run id is the step name) and is cleaned
up after scoring.

Topology comparison (same BUILD otherwise):

```bash
BUILD="... --tiers local --local-cap-gib 3000"            ./sessions.sh nvme-only
BUILD="... --tiers both --local-cap-gib 3000 ..."         ./sessions.sh nvme-s3r
python3 analyze.py compare --runs runs/nvme-only-r0.3 runs/nvme-s3r-r0.3
```

Other tools:

- `./run.sh SCHED NAME SPEEDUP [runner.py host flags]`: one coordinated run on all clients.
  Flags include `--mode prepopulate|cleanup`, `--tier local|shared|both`, `--read-only`,
  `--run-id`, `--read-lanes`, `--store-lanes`, `--dir-sharding none|hex2`,
  `--write-style native|staged`, `--drop-caches` and `--no-clean`.
- `./sweep.sh SCHED PREFIX`: a trace-speed ladder of one schedule (`MULTIPLES`, default
  `"1 2 4 8"`; `PHASE=ro` for read-only after one prepopulation).
- `python3 analyze.py run|sweep|compare|curve`: score a run, summarize a ladder, compare runs,
  or build a curve report.
- `python3 traces.py convert|detect`: convert a trace to the canonical prompt-trace format.

## 6. Reading a report

`runs/<name>/report.md` gives the verdict and its reason, turns measured, the gate table in the
order M5, M2, M3, M4, M1 (value and status per gate), the headline metrics, the
audit hashes, the per-client clock offsets and the working set. `result.json` has the detail:

1. **Verdict** and `why` / `fail_reasons` / `invalid_reasons`. INVALID: fix the clients or the
   inputs. M1 `unscored`: usually too few long resumes.
2. **What a resuming user sees:** `gates_detail.M5` (resume hydration p95) and `gates_detail.M1`
   (margin p5, qualifying turns).
3. **Storage gates:** `gates_detail.M2` (keep-up, aeiou timeline lag p99), `M3` (staging
   would-be drops and drop fraction), `M4` (read-after-write miss fraction, plus per-turn misses).
4. **Validity:** `validity.headroom` per client (CPU, NIC or network interface card, swap) and the INVALID reasons
   (headroom gates, aeiou host lateness, `fs_separation`, missing lag or staging telemetry,
   audit mismatches, clock skew).
5. **Audit and clocks:** `audit` (status, per-hash agreement across clients, target env hashes)
   and `clock_skew` (status, offsets, spread, limit).
6. **Load and fingerprint:** `load` (live sessions, resumes/s, GPUs), `working_set` and
   `storage_io_fingerprint`.

## 7. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| INVALID, busy clients | client hosts or one rank's event loop saturated | add client hosts and rebuild with the new `--nodes P` (shape invariance keeps the workload identical), use fewer `--read-lanes`, or lower the rate |
| INVALID, audit mismatch | clients used different traces, schedules, summaries or target files | redeploy the kit, rebuild the schedule, rerun |
| INVALID, clock skew | a client's clock is off from NTP (Network Time Protocol) | check `chronyc tracking`; fix NTP on that client |
| FAIL on M2 (read keep-up < 0.95) | reads trail their planned times: aeiou timeline lag p99 grows | a real storage limit if the clients were healthy: lower the rate, or fix the tier |
| M3 drops at low load | write path slow, or the write-staging buffer too small | check write latency per tier and `staging_bytes` in the plan (default: the node's simulated DRAM KV tier; `plan.py --staging-bytes` overrides) |
| M4 misses without drops | writes acknowledged before readable (NFS attribute cache, S3 consistency) | report as a finding; check `lookupcache`/`actimeo` (compare with the `*-uncached` NFS targets) and consistency settings |
| local M4 misses | local capacity far below one session's context | raise `--local-cap-gib` |
| `CuObjError ... declined` / token rejected | endpoint not RDMA-enabled, or it rejects the `DC_V1` token | enable RDMA; try `cuobj_ext.json` (`EXT_RC_V1`) |
| M1 uses the schedule `prefill_tps` | model/GPU/TP (tensor parallel size) has no shipped curve | `plan.py` falls back to a linear recompute time at the schedule's `prefill_tps`. Add a curve (`prefill.py fit`) or pass `--prefill FILE` before relying on M1. `prefill.py` itself still exits with `no prefill curve` when asked to resolve a missing curve directly. |
| GPU feasibility warning | the rate needs more prefill than the fleet has | lower the rate or raise `--vnodes` (the simulated fleet) |
