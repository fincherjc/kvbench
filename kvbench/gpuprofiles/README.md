# GPU templates

One JSON file per GPU, used by `schedule.py build --gpu NAME` to size the simulated KV caches:

    HBM KV per node  = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node
    DRAM KV per node = dram_kv_gib_per_8gpu x (GPUs per node / 8)
                       (--dram-kv-gib overrides; it is the only DRAM override)

| Field | Meaning |
|---|---|
| `hbm_per_gpu_gib` | GPU memory usable by the runtime (B200/GB200: 180 GiB of 192 GB marketed) |
| `runtime_reserve_per_gpu_gib` | activations, CUDA graphs, runtime headroom |
| `host_dram_gib_per_8gpu` | reference host DRAM of an 8-GPU server of this GPU (informational) |
| `dram_kv_gib_per_8gpu` | expected DRAM KV tier of an 8-GPU server of this platform (the default simulated DRAM) |
| `host_dram_reference` | where the host DRAM figure comes from |
| `aliases` | other names accepted by `--gpu` |

`dram_kv_gib_per_8gpu` is the expected real-world DRAM KV tier for the platform: half of the
reference host DRAM, leaving the other half for the OS, page cache, runtimes and network/RDMA
buffers. It is a per-platform constant, not computed at run time.

| GPU | HBM GiB/GPU | host DRAM GiB / 8 GPU | DRAM KV GiB / 8 GPU | host DRAM reference |
|---|---|---|---|---|
| A100-40 | 40 | 1024 | 512 | DGX A100 40GB factory config: 1 TB system memory |
| A100-80 | 80 | 2048 | 1024 | DGX A100 80GB factory config: 2 TB system memory |
| B200 | 180 | 2048 | 1024 | DGX/HGX B200: 2 TB system memory |
| B300 | 288 | 2048 | 1024 | DGX B300: 2 TB default system memory (up to 4 TB) |
| GB200 | 180 | 1920 | 960 | 8-GPU GB200 NVL: 4 Grace CPUs x 480 GB LPDDR5X |
| GH200 | 96 | 3840 | 1920 | 8x GH200 Grace Hopper superchips: 8 x 480 GB LPDDR5X CPU memory |
| H100-NVL | 94 | 2048 | 1024 | HGX H100 NVL: 2 TB system memory |
| H100 | 80 | 2048 | 1024 | DGX/HGX H100: 2 TB system memory |
| H200 | 141 | 2048 | 1024 | DGX/HGX H200: 2 TB system memory |
| MI250X | 128 | 1024 | 512 | OLCF Frontier (HPE Cray EX235a): 512 GiB DDR4 per node with 4x MI250X = 8 GCDs (https://docs.olcf.ornl.gov/systems/frontier_user_guide.html); x2 nodes = 1024 GiB per 8 MI250X |
| MI300X | 192 | 2048 | 1024 | AMD Instinct Customer Acceptance Guide: MI300X recommended minimum system memory 2.0 TB (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/prerequisites.html); Dell XE9680 32 DIMMs, Lenovo SR685a V3 / Supermicro AS-8125GS-TNMR2 24 DIMMs |
| MI325X | 256 | 2560 | 1280 | AMD Instinct Customer Acceptance Guide: MI325X recommended minimum system memory 2.5 TB (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi325x.html); Supermicro AS-8126GS-TNMR 24 DIMMs up to 6 TB |
| MI350X | 288 | 3072 | 1536 | AMD Instinct Customer Acceptance Guide: MI350X minimum 3.0 TB system memory (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi350x.html); Supermicro AS-8126GS-TNMR 24 DIMMs up to 6 TB |
| MI355X | 288 | 3072 | 1536 | AMD Instinct Customer Acceptance Guide: MI355X minimum 3.0 TB system memory (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi355x.html); HPE ProLiant Compute XD685 24 DIMMs up to 3 TB |

AMD notes: Frontier (HPE Cray EX235a) nodes pair 4 MI250X (8 GCDs) with 512 GiB DDR4, so 8 MI250X
correspond to 1024 GiB. For MI300X-MI355X the host DRAM is AMD's recommended minimum system memory
for the 8-OAM platform (2.0 / 2.5 / 3.0 / 3.0 TB); OEM servers ship 24 or 32 DIMM slots and up to
3-6 TB.

Weights come from `models.py` (parameters x weight bytes, `--weight-bytes` to override).
Add a GPU by copying a file and filling in the datasheet HBM size, the reference host DRAM and the
expected DRAM KV tier.
