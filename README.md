# kvbench

kvbench benchmarks a storage system as a deep KV-cache (key-value cache) tier for LLM
(large language model) inference, sitting behind GPU HBM (high-bandwidth memory) and host DRAM
(dynamic random-access memory), without needing GPUs. It turns an inference trace into the stream
of KV lookups, reads, writes and deletes that a fleet of inference servers would send to storage,
replays that stream against real storage, and scores only what the storage controls.

**aeiou is the only workload driver.** kvbench plans the timeline, `bin/aeiou` executes and
measures it, and kvbench scores the measurements. kvbench is written in Python 3 and uses only the
standard library.

## How it works

The pipeline below is the kvbench data flow, from an inference trace to a scored report:

```
trace (AIPerf/Mooncake, Azure, ShareGPT, AgentX, prompt trace v1)
  -> schedule.py   tier simulation over V virtual inference nodes
                   -> node<p>.jsonl per physical client host + summary.json
  -> plan.py       schedule -> aeiou timeline AST (abstract syntax tree; PREFIX.ast.json) + plan (PREFIX.plan.json)
  -> runner.py     bin/aeiou run, client headroom sampling, fs_separation -> telemetry.json
  -> analyze.py    score.py gates M1-M5 + validity checks -> result.json, report.md
                   sweep / compare / curve summaries
```

- **Virtual nodes.** The workload is defined over **V** virtual inference nodes (`--vnodes V`),
  one simulated GPU server each. They are placed on **P** physical client hosts (`--nodes P`,
  the `HOSTS` list in `cluster.env`). Any `P >= 1` hosts can drive any V: routing, tier
  capacities and the tier simulation all run over the V virtual nodes, so the storage I/O stream
  and its `storage_io_fingerprint` do not depend on P. Adding client hosts adds client CPU, NIC
  (network interface card) and memory without changing the workload.
- **Tiers.** GPU HBM and host DRAM are simulated. The deep tiers under test are a per-server
  **local** tier (NVMe, non-volatile memory express) and a **shared** tier for the whole fleet
  (S3, the S3-compatible object API, or NFS, the Network File System, over TCP, the
  Transmission Control Protocol, or RDMA, remote direct memory access),
  in the topologies `--tiers local`, `shared` or `both`.
- **Load.** In session mode (`--arrival-rate`), sessions arrive as a Poisson stream and keep
  their real timeline. The result is reported against the number of concurrent (live) sessions.

## Quick start

Clone the public repository, build the aeiou workload driver, then install from the controller
(`HOSTS[0]`). `scripts/build_aeiou.sh --copy` installs a real binary at `bin/aeiou`.

The aeiou build at commit [`fb85f5a6`](https://github.com/FileSystemGuy/aeiou/commit/fb85f5a6)
needs [rustup](https://rustup.rs), a C compiler (`cc`, `ar`), `git`, and `zstd`. That checkout
pins Rust 1.99.1 in `rust-toolchain.toml`. `cargo build` of `bin/aeiou` also builds the embedded
BPF (Berkeley Packet Filter) object, which needs `nightly-2026-10-15` with the `rust-src`
component and `bpf-linker` v0.12.0 on `PATH`. aeiou's `dev.sh` at that commit pins these
release assets:

- x86_64: [bpf-linker-x86_64-unknown-linux-musl.tar.zst](https://github.com/aya-rs/bpf-linker/releases/download/v0.12.0/bpf-linker-x86_64-unknown-linux-musl.tar.zst), SHA-256 (Secure Hash Algorithm 256-bit digest) `6789717c8cb6a2a5d920f3b6bfac2bd7efc00f6228ecd149108a99699a75c679`
- aarch64: [bpf-linker-aarch64-unknown-linux-musl.tar.zst](https://github.com/aya-rs/bpf-linker/releases/download/v0.12.0/bpf-linker-aarch64-unknown-linux-musl.tar.zst), SHA-256 `5e201e69dafac7af98f9788f1c68edd5ccc8fa0805093f899bf02bd2947b3935`

Install the nightly with `rustup toolchain install nightly-2026-10-15 --profile minimal --component rust-src`, unpack the matching archive with `zstd`, and put `bpf-linker` on `PATH`. The build also needs network access to clone [FileSystemGuy/aeiou](https://github.com/FileSystemGuy/aeiou).

```bash
git clone https://github.com/fincherjc/kvbench.git
cd kvbench
# git clone checks out the default branch, main. These steps describe the revision
# you are reading. If that revision is not on main yet, check out the branch or
# commit that contains this file before building.
./scripts/build_aeiou.sh --copy
cd kvbench
cp cluster.env.example cluster.env && vi cluster.env     # HOSTS, S3 endpoints and keys, NFS_EXPORT, targets
./deploy.sh                                            # kit at /opt/kvbench; bin/aeiou, scripts/ and third_party/ beside it
./deploy.sh --rdma                                     # only for s3-rdma: NVIDIA cuObject client runtime
./tests/test_e2e.sh                                    # one-machine POSIX (local-file) self-test; needs bin/aeiou

./curves.sh s3-tcp s3t                                 # storage curve; needs the S3 endpoint in cluster.env

source cluster.env; P=${#HOSTS[@]}                     # P = physical client hosts, any P >= 1
# traces/trace.jsonl is an operator-supplied inference trace in a supported format
# (see docs/ARCHITECTURE_V4.md). The self-test uses kvbench/tests/mini_trace.jsonl.gz.
BUILD="--trace traces/trace.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --vnodes 16 --nodes $P \
  --duration-s 3600 --tiers shared --shared-cap-gib 20000" \
RATES="0.1 0.2 0.3" SHARED_TARGET=s3-tcp ./sessions.sh s3t-shared
```

`--tp 8` is the tensor-parallel size (GPUs per simulated server). `deploy.sh` copies `kvbench/`
to `$REMOTE_DIR` (default `/opt/kvbench`) and copies `bin/aeiou`, `scripts/`, and
`third_party/` into the parent directory, so the default aeiou path `../bin/aeiou` resolves
after install. If `bin/aeiou` was not built on the controller, each host needs the same aeiou
build tools listed above so `setup.sh` can build it.

`sessions.sh` builds one schedule per arrival rate, replays each at real time, scores it and
writes `runs/<prefix>-sweep.md` with the highest passing load. `--nodes "$P"` must equal the
number of entries in `HOSTS`.

## Repository layout

| Path | Contents |
|---|---|
| `README.md` | this file |
| `DEPLOY.md` | lab deployment walk-through for a 128-GPU simulated fleet |
| `docs/ARCHITECTURE_V4.md` | architecture: trace schema, virtual-node tiering, plans, execution, validity |
| `docs/METHOD.md` | what kvbench measures, the M1-M5 gates, verdicts and the answer it reports |
| `docs/RUNBOOK.md` | step-by-step runbook from empty client VMs to scored results |
| `docs/LAB_VALIDATION_RUNBOOK.md` | lab validation across POSIX, NFS, S3 and S3/RDMA targets |
| `LICENSE` | Apache License 2.0 |
| `scripts/build_aeiou.sh` | builds `bin/aeiou` from upstream aeiou plus the patches in `third_party/aeiou-pr/` |
| `third_party/aeiou-pr/` | aeiou patch series and its `PR_SUMMARY.md` |
| `bin/aeiou` | the aeiou binary (built by `scripts/build_aeiou.sh`; not tracked) |
| `kvbench/` | the runnable kit: Python tools, controller scripts, targets, profiles, tests (see [kvbench/README.md](kvbench/README.md)) |

Inside `kvbench/`:

| Path | Contents |
|---|---|
| `schedule.py`, `traces.py`, `vnodes.py`, `trace_stats.py` | trace adapters, schedule builder, virtual-node topology and DRAM sizing |
| `plan.py` | schedule to aeiou timeline plan; `plan.py fleet` merges per-client plans for multi-host runs |
| `runner.py`, `headroom.py` | aeiou execution (`run`, `host`, `ceiling`, `clean`), headroom sampling, clock-offset sampling |
| `score.py`, `analyze.py`, `report.py`, `charts.py` | gates, verdicts, reports |
| `models.py`, `prefill.py`, `gpuprofiles/`, `prefillprofiles/` | KV geometry, GPU templates, GPU prefill (recompute) curves |
| `targets.py`, `targets/*.env` | storage target definitions |
| `run.sh`, `sessions.sh`, `sweep.sh`, `curves.sh`, `lib.sh` | controller scripts |
| `deploy.sh`, `setup.sh`, `setup-rdma.sh`, `mount.sh`, `mount-target.sh` | installation and mounting |
| `cluster.env.example` | template for `cluster.env` |
| `cuobj.json`, `cuobj_ext.json` | cuObject client configuration for `s3-rdma`, selected by `CUOBJ_ENV_PATH_JSON` |
| `cufile.json` | GPUDirect Storage configuration written beside the cuObject files; cuObject file selection does not use it |
| `tests/` | unit and end-to-end tests, small trace fixture |

## Storage targets

A target is a file in `kvbench/targets/` that describes how to reach one tier. `python3 targets.py`
lists them. `SHARED_TARGET` and `LOCAL_TARGET` (in `cluster.env` or on the command line) select them.

| Target | Tier | Access | Notes |
|---|---|---|---|
| `s3-tcp` | shared | aeiou S3, HTTP | `S3_HTTP_ENDPOINT` |
| `s3-tls` | shared | aeiou S3, HTTPS | `S3_HTTPS_ENDPOINT` |
| `s3-rdma` | shared | aeiou `--s3 rdma` (NVIDIA cuObject) | needs an aeiou built with `--features cuobj` and `libcuobjclient.so.1` |
| `nfs-rdma` | shared | files, O_DIRECT (open flag that bypasses the page cache) | `vers=4.2,proto=rdma,port=20049,nconnect=1,rsize=1048576,wsize=1048576,hard,lookupcache=positive,actimeo=1` |
| `nfs-rdma-pnfs` | shared | files, O_DIRECT | size-matched pNFS client mount: `vers=4.2,proto=rdma,port=20049,nconnect=1,rsize=1048576,wsize=1048576,hard` (kernel attribute cache; `/mnt/pnfs`) |
| `nfs-tcp` | shared | files, O_DIRECT | `vers=4.2,proto=tcp,nconnect=16,rsize=1048576,wsize=1048576,hard,lookupcache=positive,actimeo=1` |
| `nfs-rdma-uncached` | shared | files, O_DIRECT | as `nfs-rdma`, with `lookupcache=none,actimeo=0` |
| `nfs-tcp-uncached` | shared | files, O_DIRECT | as `nfs-tcp`, with `lookupcache=none,actimeo=0` |
| `local-nvme` | local | files, O_DIRECT | filesystem at `/mnt/nvme` on each client host |

The uncached NFS targets turn off client-side attribute and dentry caching, so every lookup
reaches the server, as an S3 HEAD does.

## Metrics and verdicts

| Gate | Measure | Default bar | Depends on prefill curve? |
|---|---|---|---|
| **M5** resume latency | p95 hydration time of warm resume turns fetching 8k-64k tokens | <= 1,000 ms | no |
| **M2** read keep-up | 1 - aeiou timeline lag p99 / elapsed time (worst client) | >= 0.95 | no |
| **M3** write absorption | aeiou staging would-be drops / (writes + drops) | <= 1% | no |
| **M4** read-after-write | planned GETs minus reads completed, / planned GETs | <= 1% | no |
| **M1** token-rate margin | p5 of GPU recompute time / hydration time, warm turns fetching >= 8,192 tokens | >= 2.0x | yes |

Reports list M5 and M2-M4 first, then M1.

| Verdict | Meaning |
|---|---|
| `PASS` | the run is valid and no gate failed (M1 may be unscored; M5 is `n/a` when no warm turn fetches 8k-64k tokens) |
| `FAIL` | the clients were healthy, but storage missed one or more gates |
| `INVALID` | the run cannot be trusted: a client headroom gate tripped, aeiou host lateness, results on the data filesystem, missing aeiou timeline lag p99, missing staging telemetry on a plan with writes, audit hash mismatch, or clock skew over the limit |
| M1 `unscored` | fewer than 100 qualifying turns for M1; this does not fail the run |

## Documentation

- [DEPLOY.md](DEPLOY.md): lab deployment and a 128-GPU sessions ladder
- [docs/ARCHITECTURE_V4.md](docs/ARCHITECTURE_V4.md): architecture and data flow
- [docs/METHOD.md](docs/METHOD.md): method, gates, verdicts, assumptions
- [docs/RUNBOOK.md](docs/RUNBOOK.md): runbook
- [docs/LAB_VALIDATION_RUNBOOK.md](docs/LAB_VALIDATION_RUNBOOK.md): lab validation procedure
- [docs/PROOF_OF_FIDELITY.md](docs/PROOF_OF_FIDELITY.md): B300 + NFSv4.2 RDMA pNFS ground truth, kvbench mapping, size-matched replay command and acceptance bars
- [kvbench/README.md](kvbench/README.md): the runnable kit
- [kvbench/gpuprofiles/README.md](kvbench/gpuprofiles/README.md): GPU templates and DRAM sizing
- [kvbench/prefillprofiles/README.md](kvbench/prefillprofiles/README.md): prefill curves for M1

## aeiou patches

kvbench needs aeiou features that the patches in [`third_party/aeiou-pr/`](third_party/aeiou-pr/PR_SUMMARY.md)
add on top of upstream aeiou:

- `0001`: timeline execution on S3 object namespaces.
- `0002`: `--object-direct-put`, so a staged S3 write (`.tmp` + rename) becomes one PUT of the
  final key instead of a CopyObject plus DELETE.
- `0003`: optional `--features cuobj` with `--s3 rdma`, an S3-over-RDMA transport through
  NVIDIA cuObject that loads `libcuobjclient.so.1` at run time and never falls back to TCP.

`scripts/build_aeiou.sh` (add `--cuobj` for S3/RDMA) clones aeiou into `.aeiou-src` if needed,
applies the patches and installs `bin/aeiou`. Use `--copy` when the binary will be deployed,
so remote hosts receive a real file rather than a symlink into the build tree. Agents reading
these docs should fetch the raw Markdown for the revision they are reading. After that revision
is on `main`, the default raw URL is
`https://raw.githubusercontent.com/fincherjc/kvbench/main/README.md`. The repository root
[`llms.txt`](llms.txt) lists the documentation files.

## License

Apache License 2.0 (see [LICENSE](LICENSE)). The optional NVIDIA cuObject client libraries used
by `s3-rdma` are proprietary, are not distributed with kvbench, and are needed only on
S3-over-RDMA hosts.
