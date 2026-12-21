# GPU templates

One JSON file per GPU, used by `schedule.py build --gpu NAME ` to size the simulated KV caches:

    HBM KV per node  = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node
    host DRAM / node = host_dram_gib_per_8gpu x (GPUs per node / 8)
    DRAM KV per node = min(dram_kv_mult x HBM KV per node, kv_dram_fraction x host DRAM per node)
                       (dram_kv_mult default 2.0; --dram-kv-gib overrides)

| Field | Meaning |
|---|---|
| `hbm_per_gpu_gib` | GPU memory usable by the runtime (B200/GB200: 180 GiB of 192 GB marketed) |
| `runtime_reserve_per_gpu_gib` | activations, CUDA graphs, runtime headroom |
| `host_dram_gib_per_8gpu` | reference host DRAM of an 8-GPU server of this GPU |
| `host_dram_reference` | where that host DRAM figure comes from |
| `kv_dram_fraction` | share of host DRAM allowed for the DRAM KV tier (default 0.5) |
| `aliases` | other names accepted by `--gpu` |

| GPU | HBM GiB/GPU | host DRAM GiB / 8 GPU | reference |
|---|---|---|---|
| A100-40 | 40 | 1024 | DGX A100 40GB factory config: 1 TB system memory |
| A100-80 | 80 | 2048 | DGX A100 80GB factory config: 2 TB system memory |
| B200 | 180 | 2048 | DGX/HGX B200: 2 TB system memory |
| B300 | 288 | 2048 | DGX B300: 2 TB default system memory (up to 4 TB) |
| GB200 | 180 | 1920 | 8-GPU GB200 NVL: 4 Grace CPUs x 480 GB LPDDR5X |
| GH200 | 96 | 3840 | 8x GH200 Grace Hopper superchips: 8 x 480 GB LPDDR5X CPU memory |
| H100 | 80 | 2048 | DGX/HGX H100: 2 TB system memory |
| H100-NVL | 94 | 2048 | HGX H100 NVL: 2 TB system memory |
| H200 | 141 | 2048 | DGX/HGX H200: 2 TB system memory |
| MI250X | 128 | 1024 | 8-GPU MI250X platform: 1 TB DDR4 host memory (typical OEM config) |
| MI300X | 192 | 1536 | 8-GPU MI300X platform: 1.5 TB DDR5 host memory (24 x 64 GB reference) |
| MI325X | 256 | 1536 | 8-GPU MI325X platform: 1.5 TB DDR5 host memory (24 x 64 GB reference) |
| MI350X | 288 | 1536 | 8-GPU MI350X platform: 1.5 TB DDR5 host memory (24 x 64 GB reference) |
| MI355X | 288 | 1536 | 8-GPU MI355X platform: 1.5 TB DDR5 host memory (24 x 64 GB reference) |

Weights come from `models.py` (parameters x weight bytes, `--weight-bytes` to override).
Add a GPU by copying a file and filling in the datasheet HBM size and the reference host DRAM.
