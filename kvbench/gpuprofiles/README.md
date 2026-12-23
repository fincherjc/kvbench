# GPU templates

One JSON (JavaScript Object Notation) file per GPU, used by `schedule.py build --gpu NAME` to size
the simulated KV (key-value) caches. TP is tensor parallel size. HBM is high-bandwidth memory.
A GCD is a graphics compute die.

## Formulas

```
HBM KV per node  = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node
DRAM KV per node = min(2 x HBM KV per node, 0.75 x host_dram_gib_per_8gpu x GPUs per node / 8)
                   (SGLang 2x KV pool default; DRAM is dynamic random-access memory; --dram-kv-gib overrides; it is the only DRAM override)
```

In virtual-node mode (`--vnodes`), GPUs per node = `--tp`, and the values are per virtual node.

## Unit convention

`hbm_per_gpu_gib` stores the vendor published memory figure. NVIDIA and AMD publish these
capacities in GB, and every profile uses that published number as the capacity value (H100 80,
H200 141, B200 180, MI300X 192, GH200 96, GB200 186). The table header says "published
figure" because these values are the vendor GB numbers, not a conversion to GiB.

Host DRAM uses the same storage rule, with one extra step for figures published in TB.
A published GB figure is stored as that number: Frontier lists 512 GB DDR4 (double data rate 4) per node, and two
nodes are stored as 1024; a GH200 superchip lists up to 480 GB LPDDR5X (low-power double data
rate 5X). A published TB figure
is stored as TB × 1024: DGX "2 TB" is stored as 2048, and AMD "2.5 TB" and "3.0 TB" are stored
as 2560 and 3072. The field names end in `_gib` because the rest of kvbench sizes caches from
these stored numbers.

NVIDIA's [GB200 NVL72 page](https://www.nvidia.com/en-us/data-center/gb200-nvl72/) lists the
Grace Blackwell Superchip at 372 GB HBM3E (high-bandwidth memory 3E) for 2 GPUs, which is 186 GB per GPU. The NVIDIA
[HGX H100/H200/B200 components page](https://docs.nvidia.com/reference-architectures/hgx-ai-factory-h100-h200-b200/components)
lists B200 SXM (the NVIDIA server GPU form factor) memory as 180 GB HBM3e, and the
[DGX B200 user guide](https://docs.nvidia.com/dgx/dgxb200-user-guide/introduction-to-dgxb200.html)
lists 1,440 GB total GPU memory across 8 GPUs.

Decimal conversion is not applied. 186 × 10^9 / 2^30 = 173.226 GiB, and 186 × 2^30 bytes is
199.716 GB. Converting only GB200 would break the convention used for the other GPUs. kvbench
uses the stored published number as the capacity input: weight footprints are computed in GiB
(bytes / 2^30), the stored HBM figure is subtracted from that footprint, and `plan.py` multiplies
the resulting capacity by 2^30 when it needs bytes. The published GB figure is not converted to
GiB before that arithmetic.

## Fields

| Field | Meaning |
|---|---|
| `name` | profile name (defaults to the file name) |
| `vendor`, `memory`, `note` | descriptive fields |
| `hbm_per_gpu_gib` | published GPU memory figure used as the runtime capacity (B200: 180; GB200: 186) |
| `runtime_reserve_per_gpu_gib` | activations, CUDA (Compute Unified Device Architecture) graphs, runtime headroom |
| `host_dram_gib_per_8gpu` | reference host DRAM of an 8-GPU server of this GPU (clips the default simulated DRAM) |
| `host_dram_reference` | where the host DRAM figure comes from |
| `aliases` | other names accepted by `--gpu` (for example `A100` selects `A100-80`) |

The default simulated DRAM follows the SGLang (an LLM serving runtime) default of 2x the GPU KV pool (the node's HBM KV),
clipped at 75% of the platform's reference host DRAM scaled by GPUs per node / 8, so the simulated
tier never exceeds the RAM the server can realistically give to KV cache. It depends on the GPU,
the model and TP, never on the RAM of the physical client hosts. The SGLang host-DRAM default is
documented at [SGLang HiCache](https://docs.sglang.io/docs/advanced_features/hicache_design).

## GPU inventory

| GPU | HBM published figure/GPU | Runtime reserve (profile value) | host DRAM stored figure / 8 GPU | host DRAM reference |
|---|---|---|---|---|
| A100-40 | 40 | 8.0 | 1024 | NVIDIA [A100 page](https://www.nvidia.com/en-us/data-center/a100/) names A100 40GB. The [DGX A100 guide](https://docs.nvidia.com/dgx/dgxa100-user-guide/introduction-to-dgxa100.html) calls the matching system DGX A100 320GB (320 GB total GPU memory, 8 GPUs) and lists 1 TB factory system memory. The stored figure 40 is 320 / 8. |
| A100-80 | 80 | 11.0 | 2048 | NVIDIA [A100 page](https://www.nvidia.com/en-us/data-center/a100/) lists A100 80GB as 80GB HBM2e. The [DGX A100 guide](https://docs.nvidia.com/dgx/dgxa100-user-guide/introduction-to-dgxa100.html) calls the matching system DGX A100 640GB (640 GB total GPU memory) and lists 2 TB factory system memory. The stored figure 80 is 640 / 8. |
| B200 | 180 | 25.2 | 2048 | DGX B200: 2 TB system memory, 32 DIMMs (dual inline memory modules), upgradable to 4 TB ([DGX B200 guide](https://docs.nvidia.com/dgx/dgxb200-user-guide/introduction-to-dgxb200.html)). HGX B200 reference architecture minimum is 1.5 TB; this profile uses the DGX B200 figure. |
| B300 | 288 | 80.0 | 2048 | DGX B300: 8 × 288 GB GPU memory, 2 TB default system memory, up to 4 TB ([DGX B300 guide](https://docs.nvidia.com/dgx/dgxb300-user-guide/introduction-to-dgxb300.html)). The [HGX B300 components page](https://docs.nvidia.com/reference-architectures/hgx-ai-factory/components) lists B300 SXM memory as 288GB HBM3e. |
| GB200 | 186 | 25.2 | 1920 | Modeled 8-GPU slice of GB200 NVL72: 4 Grace Blackwell Superchips × up to 480 GB LPDDR5X CPU memory ([GB200 NVL72](https://www.nvidia.com/en-us/data-center/gb200-nvl72/)) |
| GH200 | 96 | 13.4 | 3840 | NVIDIA [Grace Performance Tuning Guide](https://docs.nvidia.com/dccpu/grace-perf-tuning-guide/) lists GH200 GPU memory as 96 GB HBM3 or 144 GB HBM3e, and CPU memory up to 480 GB LPDDR5X. This profile uses the 96 GB GPU figure. Host DRAM 3840 is a modeling assumption: 8 × 480 GB. That guide does not define an 8-GPU GH200 server SKU. |
| H100-NVL | 94 | 13.2 | 2048 | Modeling assumption: stored figure 2048. NVIDIA documents H100 NVL as a 94 GB PCIe (Peripheral Component Interconnect Express) GPU ([H100 page](https://www.nvidia.com/en-us/data-center/h100/)). No official HGX H100 NVL platform page states 2 TB system memory. |
| H100 | 80 | 11.0 | 2048 | DGX H100/H200: 2 TB system memory ([DGX H100/H200 guide](https://docs.nvidia.com/dgx/dgxh100-user-guide/introduction-to-dgxh100.html)). HGX reference architecture minimum is 1.5 TB; this profile uses the DGX figure. |
| H200 | 141 | 19.7 | 2048 | DGX H100/H200: 2 TB system memory ([DGX H100/H200 guide](https://docs.nvidia.com/dgx/dgxh100-user-guide/introduction-to-dgxh100.html)) |
| MI250X | 128 | 17.9 | 1024 | OLCF Frontier (HPE Cray EX235a): 512 GB DDR4 per node with 4x MI250X = 8 GCDs, and 64 GB HBM per GCD ([Frontier user guide](https://docs.olcf.ornl.gov/systems/frontier_user_guide.html)). The stored figure 128 is 2 GCDs × 64 GB. Two nodes give 8 MI250X, stored as 1024. |
| MI300X | 192 | 26.9 | 2048 | AMD Instinct Customer Acceptance Guide: MI300X recommended minimum system memory 2.0 TB ([AMD prerequisites](https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/prerequisites.html)), stored as 2048. The same guide's [MI300X page](https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi300x.html) lists 192 GB HBM3 per accelerator. That MI300X health-check step passes at 1.5T or more; this profile uses the 2.0 TB prerequisites figure. |
| MI325X | 256 | 35.8 | 2560 | AMD Instinct Customer Acceptance Guide: MI325X recommended minimum system memory 2.5 TB ([MI325X acceptance](https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi325x.html)) |
| MI350X | 288 | 40.3 | 3072 | AMD Instinct Customer Acceptance Guide: MI350X minimum 3.0 TB system memory ([MI350X acceptance](https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi350x.html)) |
| MI355X | 288 | 40.3 | 3072 | AMD Instinct Customer Acceptance Guide: MI355X minimum 3.0 TB system memory ([MI355X acceptance](https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi355x.html)) |

## Default simulated DRAM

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
| GB200 | 1440.0 (cap) | 180.0 (cap) | 1440.0 (cap) |
| GH200 | 796.3 | 45.3 | 1060.8 |
| MI250X | 768.0 (cap) | 96.0 (cap) | 768.0 (cap) |
| MI300X | 1536.0 (cap) | 192.0 (cap) | 1536.0 (cap) |
| MI325X | 1920.0 (cap) | 240.0 (cap) | 1920.0 (cap) |
| MI350X | 2304.0 (cap) | 288.0 (cap) | 2304.0 (cap) |
| MI355X | 2304.0 (cap) | 288.0 (cap) | 2304.0 (cap) |

"(cap)" marks combinations where the 75% host-DRAM cap binds. gpt-oss-120b at TP1 has GPUs per
node = 1, so its host-DRAM cap is 75% of one eighth of the 8-GPU figure. "No KV headroom" means
weights plus runtime reserve leave no HBM for KV, and `schedule.py` stops with an error.

## AMD notes

Frontier (HPE Cray EX235a) nodes pair 4 MI250X (8 GCDs) with 512 GB DDR4, so 8 MI250X
correspond to the stored figure 1024. For MI300X-MI355X the host DRAM is AMD's recommended
minimum system memory for the 8-OAM (OCP Accelerator Module) platform (2.0 / 2.5 / 3.0 / 3.0 TB), stored as
TB × 1024. OEM (original equipment manufacturer) DIMM (dual inline memory module) counts are omitted because this document does not cite public OEM datasheets for those claims.

## Adding a GPU

Weights come from `models.py` (parameters x weight bytes, `--weight-bytes` to override).
Add a GPU by copying a file and filling in the published HBM size and the reference host DRAM.
