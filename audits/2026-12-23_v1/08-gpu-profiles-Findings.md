# gpu-profiles Audit Findings — GPU templates

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/kvbench/gpuprofiles/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/kvbench/gpuprofiles/README.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `1`, tables: `3`, figures: `0`

---

## High Severity Findings

### GPU-01 — Versions, SKUs & EOL
- **Severity:** `High`
- **Section / Heading:** Field table and GPU table
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `hbm_per_gpu_gib` | GPU memory usable by the runtime (B200/GB200: 180 GiB of 192 GB marketed) |
- **Why it breaks a human or AI agent:** NVIDIA's GB200 NVL72 page lists the Grace Blackwell Superchip at 372 GB HBM3E for two GPUs, which is 186 GB per GPU, and the Blackwell datasheet lists GB200 GPU memory as 186 GB HBM3E. The same sentence also applies '192 GB marketed' to GB200. B200 is separately listed by NVIDIA HGX/DGX docs at 180 GB, while some NVIDIA pages still say 192 GB. Using 180 for GB200 understates the official GB200 figure and changes the simulated KV pool.


---

## Medium Severity Findings

### GPU-02 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Default simulated DRAM table
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | GB200 | 1440.0 (cap) | 180.0 | 1440.0 (cap) |
  > | MI325X | 1920.0 (cap) | 240.0 | 1920.0 (cap) |
  > | MI350X | 2304.0 (cap) | 288.0 | 2304.0 (cap) |
  > | MI355X | 2304.0 (cap) | 288.0 | 2304.0 (cap) |
- **Why it breaks a human or AI agent:** The note under the table says (cap) marks combinations where the 75% host-DRAM cap binds. Recomputing from models.py and vnodes.py shows the cap also binds for gpt-oss-120b TP1 on GB200 (180.0), MI325X (240.0), MI350X (288.0), and MI355X (288.0). Those four cells omit (cap). The numeric values match the code.

### GPU-03 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** GPU table
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > | H100-NVL | 94 | 13.2 | 2048 | HGX H100 NVL: 2 TB system memory |
- **Why it breaks a human or AI agent:** The 94 GiB HBM figure matches NVIDIA's H100 NVL product brief (94 GB HBM3). No official NVIDIA page found in this audit names an HGX H100 NVL platform or states 2 TB system memory for an 8-GPU H100 NVL server. The host-DRAM reference is unverified, and the SKU string does not match the public H100 NVL PCIe product description.

### GPU-04 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** GPU table
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | B200 | 180 | 25.2 | 2048 | DGX/HGX B200: 2 TB system memory |
- **Why it breaks a human or AI agent:** DGX B200 documentation states 2 TB system memory, configurable to 4 TB, and 1,440 GB GPU memory across 8 GPUs. The HGX H100/H200/B200 reference architecture states a minimum of 1.5 TB system memory, not 2 TB. Labeling the HGX figure as 2 TB is not supported by that reference architecture.

### GPU-05 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** GPU table
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | GB200 | 180 | 25.2 | 1920 | 8-GPU GB200 NVL: 4 Grace CPUs x 480 GB LPDDR5X |
- **Why it breaks a human or AI agent:** The 480 GB LPDDR5X figure matches the GB200 superchip CPU-memory spec, and 4 x 480 = 1920. NVIDIA's public product names are GB200 NVL72 and GB200 NVL4, not '8-GPU GB200 NVL'. The platform name is not an orderable NVIDIA SKU string.

### GPU-06 — Links, Paywalls & Verification Dead Ends
- **Severity:** `Med`
- **Section / Heading:** GPU table and AMD notes
- **Bucket:** `Links, Paywalls & Verification Dead Ends`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > | MI300X | 192 | 26.9 | 2048 | AMD Instinct Customer Acceptance Guide: MI300X recommended minimum system memory 2.0 TB (https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/prerequisites.html); Dell XE9680 32 DIMMs, Lenovo SR685a V3 / Supermicro AS-8125GS-TNMR2 24 DIMMs |
- **Why it breaks a human or AI agent:** The AMD 2.0 TB minimum was verified on the linked acceptance-guide page, and MI300X 192 GB HBM3 matches the AMD datasheet. The Dell, Lenovo, and Supermicro DIMM-count claims have no linked public datasheet in this document and were not verified.


---

## Low Severity Findings (Split by Bucket)

### GPU-08 — Copyediting & Structural Hygiene
- **Severity:** `Low`
- **Section / Heading:** Document structure
- **Bucket:** `Copyediting & Structural Hygiene`
- **Status:** `Verified`
- **Verbatim Quote:**
  > # GPU templates
- **Why it breaks a human or AI agent:** The only heading is the title. Two large tables and the AMD notes sit under that one heading, so section-level citations cannot distinguish the inventory table from the DRAM results table.

### GPU-07 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Opening formulas
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > HBM KV per node  = (hbm_per_gpu_gib - weights per GPU - runtime_reserve_per_gpu_gib) x GPUs per node
- **Why it breaks a human or AI agent:** HBM, KV, TP, and GCD are used without expansion. The page has a single H1 and no later heading for the DRAM table, which makes pinpoint citation harder for an agent.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| GB200 HBM | `180 GiB` | NVIDIA GB200 superchip lists 372 GB HBM3E for 2 GPUs (Verified mismatch) | — |
| H100-NVL HBM | `94 GiB` | NVIDIA H100 NVL product brief 94 GB HBM3 (Verified) | — |
| Ubuntu | `n/a` | n/a | — |

- **Link Audit Summary:** Five external links checked HTTP 200: OLCF Frontier guide and four AMD acceptance-guide pages.
