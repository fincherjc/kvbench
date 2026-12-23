# gpu-profiles Audit Findings — GPU templates

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/kvbench/gpuprofiles/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/kvbench/gpuprofiles/README.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `8`, tables: `3`, figures: `1`

---

## Medium Severity Findings

### GPU-01 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** GPU inventory
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > | H100-NVL | 94 | 13.2 | 2048 | Modeling assumption: stored figure 2048. NVIDIA documents H100 NVL as a 94 GB PCIe (Peripheral Component Interconnect Express) GPU ([H100 page](https://www.nvidia.com/en-us/data-center/h100/)). No official HGX H100 NVL platform page states 2 TB system memory. |
- **Why it breaks a human or AI agent:** The HBM figure matches the public H100 page. The host-DRAM stored figure 2048 is disclosed as a modeling assumption and could not be confirmed from an official platform page.

### GPU-02 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** GPU inventory
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > Host DRAM 3840 is a modeling assumption: 8 × 480 GB. That guide does not define an 8-GPU GH200 server SKU.
- **Why it breaks a human or AI agent:** The 480 GB LPDDR5X figure is on the Grace Performance Tuning Guide. Multiplying it by 8 is disclosed as an assumption, and no official 8-GPU GH200 server SKU was found to confirm 3840.


---

## Low Severity Findings (Split by Bucket)

### GPU-03 — Accuracy & Contradictions
- **Severity:** `Low`
- **Section / Heading:** Unit convention
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Decimal conversion is not applied. 186 × 10^9 / 2^30 = 173.226 GiB, and 186 × 2^30 bytes is 199.716 GB. Converting only GB200 would break the convention used for the other GPUs.
- **Why it breaks a human or AI agent:** The field is named hbm_per_gpu_gib, but the stored values are published GB figures used as capacity inputs. The document states the convention and the exact GiB and GB conversions, so the mismatch is disclosed rather than hidden. An agent that trusts the _gib suffix alone can still treat 186 as GiB.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| GB200 HBM | `186 published GB` | GB200 NVL72 page lists the Grace Blackwell Superchip column as 1 Grace CPU \| 2 Blackwell GPU and 372 GB HBM3E; 372/2 = 186 (Verified) | — |
| B200 HBM | `180 published GB` | HGX components page lists B200 SXM memory as 180GB HBM3e; DGX B200 lists 1,440 GB across 8 GPUs (Verified) | — |
| H100-NVL HBM | `94 published GB` | NVIDIA H100 page lists GPU Memory 94GB for the second column and prose says H100 NVL bridge uses 188GB HBM3 (Verified) | — |
| H100-NVL host DRAM | `2048 stored` | no official HGX H100 NVL 2 TB platform page found (Unverified) | — |
| GH200 host DRAM | `3840 stored` | Grace guide lists CPU memory up to 480 GB LPDDR5X; 8-GPU SKU not defined (Unverified) | — |

- **Link Audit Summary:** All cited NVIDIA, AMD, OLCF, and SGLang URLs returned HTTP 200. DRAM table values and (cap) markers matched a recomputation from models.py and vnodes.py, including GB200 1440.0 (cap) / 180.0 (cap) / 1440.0 (cap).
