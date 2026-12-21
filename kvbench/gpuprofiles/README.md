# GPU templates

One JSON file per GPU, used by `schedule.py build --gpu NAME` to size the simulated KV caches:

    HBM KV per node = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node
    DRAM KV per node = default_dram_kv_gib x (GPUs per node / TP)

| Field | Meaning |
|---|---|
| `hbm_per_gpu_gib` | GPU memory |
| `runtime_reserve_per_gpu_gib` | activations, CUDA graphs, runtime headroom |
| `default_dram_kv_gib` | host DRAM KV tier per TP group |
| `aliases` | other names accepted by `--gpu` |

Weights come from `models.py` (parameters x weight bytes, `--weight-bytes` to override).
Add a GPU by copying a file and filling in the datasheet HBM size.
