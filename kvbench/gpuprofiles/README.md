# GPU templates

One JSON file per GPU, used by `schedule.py build --gpu NAME` to size the simulated KV caches:

```
HBM KV per node  = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node
DRAM KV per node = min(2 x HBM KV per node, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)
                   (SGLang 2x KV pool default; --dram-kv-gib overrides; it is the only DRAM override)
```

In virtual-node mode (`--vnodes`), GPUs per node = `--tp`, and the values are per virtual node.

| Field | Meaning |
|---|---|
| `name` | profile name (defaults to the file name) |
| `vendor`, `memory`, `note` | descriptive fields |
| `hbm_per_gpu_gib` | GPU memory usable by the runtime (B200/GB200: 180 GiB of 192 GB marketed) |
| `runtime_reserve_per_gpu_gib` | activations, CUDA graphs, runtime headroom |
| `host_dram_gib_per_8gpu` | reference host DRAM of an 8-GPU server of this GPU (clips the default simulated DRAM) |
| `host_dram_reference` | where the host DRAM figure comes from |
| `aliases` | other names accepted by `--gpu` (for example `A100` selects `A100-80`) |

The default simulated DRAM follows the SGLang default of 2x the GPU KV pool (the node's HBM KV),
clipped at 75% of the platform's reference host DRAM scaled by GPUs per node / 8, so the simulated
tier never exceeds the RAM the server can realistically give to KV cache. It depends on the GPU,
the model and TP, never on the RAM of the physical client hosts.

| GPU | HBM GiB/GPU | Runtime reserve GiB/GPU | host DRAM GiB / 8 GPU | host DRAM reference |
|---|---|---|---|---|
| A100-40 | 40 | 8.0 | 1024 | DGX A100 40GB factory config: 1 TB system memory |
| A100-80 | 80 | 11.0 | 2048 | DGX A100 80GB factory config: 2 TB system memory |
| B200 | 180 | 25.2 | 2048 | DGX/HGX B200: 2 TB system memory |
| B300 | 288 | 80.0 | 2048 | DGX B300: 2 TB default system memory (up to 4 TB) |
| GB200 | 180 | 25.2 | 1920 | 8-GPU GB200 NVL: 4 Grace CPUs x 480 GB LPDDR5X |
| GH200 | 96 | 13.4 | 3840 | 8x GH200 Grace Hopper superchips: 8 x 480 GB LPDDR5X CPU memory |
| H100-NVL | 94 | 13.2 | 2048 | HGX H100 NVL: 2 TB system memory |
| H100 | 80 | 11.0 | 2048 | DGX/HGX H100: 2 TB system memory |
| H200 | 141 | 19.7 | 2048 | DGX/HGX H200: 2 TB system memory |
| MI250X | 128 | 17.9 | 1024 | OLCF Frontier (HPE Cray EX235a): 512 GiB DDR4 per node with 4x MI250X = 8 GCDs (https://docs.olcf.ornl.gov/systems/frontier_user_guide.html); x2 nodes = 1024 GiB per 8 MI250X |
| MI300X | 192 | 26.9 | 2048 | AMD Instinct Customer Acceptance Guide: MI300X recommended minimum system memory 2.0 TB (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/prerequisites.html); Dell XE9680 32 DIMMs, Lenovo SR685a V3 / Supermicro AS-8125GS-TNMR2 24 DIMMs |
| MI325X | 256 | 35.8 | 2560 | AMD Instinct Customer Acceptance Guide: MI325X recommended minimum system memory 2.5 TB (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi325x.html); Supermicro AS-8126GS-TNMR 24 DIMMs up to 6 TB |
| MI350X | 288 | 40.3 | 3072 | AMD Instinct Customer Acceptance Guide: MI350X minimum 3.0 TB system memory (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi350x.html); Supermicro AS-8126GS-TNMR 24 DIMMs up to 6 TB |
| MI355X | 288 | 40.3 | 3072 | AMD Instinct Customer Acceptance Guide: MI355X minimum 3.0 TB system memory (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi355x.html); HPE ProLiant Compute XD685 24 DIMMs up to 3 TB |

Default simulated DRAM per node for the shipped models at their usual TP (GiB):

| GPU | mixtral-8x22b TP8 | gpt-oss-120b TP1 | dense-320k TP8 |
|---|---|---|---|
| A100-40 | no KV headroom | no KV headroom | 251.2 |
| A100-80 | 578.7 | 18.1 | 843.2 |
| H100 | 578.7 | 18.1 | 843.2 |
| H100-NVL | 767.5 | 41.7 | 1032.0 |
| H200 | 1415.5 | 122.7 | 1536.0 (cap) |
| B200 | 1536.0 (cap) | 189.7 | 1536.0 (cap) |
| B300 | 1536.0 (cap) | 192.0 (cap) | 1536.0 (cap) |
| GB200 | 1440.0 (cap) | 180.0 | 1440.0 (cap) |
| GH200 | 796.3 | 45.3 | 1060.8 |
| MI250X | 768.0 (cap) | 96.0 (cap) | 768.0 (cap) |
| MI300X | 1536.0 (cap) | 192.0 (cap) | 1536.0 (cap) |
| MI325X | 1920.0 (cap) | 240.0 | 1920.0 (cap) |
| MI350X | 2304.0 (cap) | 288.0 | 2304.0 (cap) |
| MI355X | 2304.0 (cap) | 288.0 | 2304.0 (cap) |

"(cap)" marks combinations where the 75% host-DRAM cap binds. gpt-oss-120b at TP1 has GPUs per
node = 1, so its host-DRAM cap is 75% of one eighth of the 8-GPU figure. "No KV headroom" means
weights plus runtime reserve leave no HBM for KV, and `schedule.py` stops with an error.

AMD notes: Frontier (HPE Cray EX235a) nodes pair 4 MI250X (8 GCDs) with 512 GiB DDR4, so 8 MI250X
correspond to 1024 GiB. For MI300X-MI355X the host DRAM is AMD's recommended minimum system memory
for the 8-OAM platform (2.0 / 2.5 / 3.0 / 3.0 TB); OEM servers ship 24 or 32 DIMM slots and up to
3-6 TB.

Weights come from `models.py` (parameters x weight bytes, `--weight-bytes` to override).
Add a GPU by copying a file and filling in the datasheet HBM size and the reference host DRAM.
