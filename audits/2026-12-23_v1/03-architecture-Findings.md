# architecture Audit Findings — kvbench architecture

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/docs/ARCHITECTURE_V4.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/docs/ARCHITECTURE_V4.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `9`, tables: `1`, figures: `1`

---

## High Severity Findings

### ARCH-01 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** 8. aeiou patches kvbench relies on
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > It is configured through the endpoint and `CUFILE_ENV_PATH_JSON`.
- **Why it breaks a human or AI agent:** NVIDIA cuObject client release notes state that cuObject does not select its JSON configuration through CUFILE_ENV_PATH_JSON. The architecture description matches kvbench's current code and disagrees with the current public NVIDIA client contract, so an implementer following either source will configure a different variable.


---

## Medium Severity Findings

### ARCH-02 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** 3. GPU-server-scaled, shape-invariant virtual-node tiering
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > Host DRAM per 8-GPU node: 2,048 GiB on A100-80, H100, H100-NVL, H200, B200, B300 and MI300X; 1,920 GiB on GB200; 1,024 GiB on A100-40 and MI250X; 3,840 GiB on GH200; 2,560 GiB on MI325X; 3,072 GiB on MI350X and MI355X.
- **Why it breaks a human or AI agent:** H100-NVL is grouped with the 2,048 GiB platforms. NVIDIA documents H100 NVL as a PCIe card with 94 GB HBM3, and the public H100 page lists HGX H100 for SXM systems, not an HGX H100 NVL server with 2 TB. The 2,048 GiB H100-NVL host-DRAM figure could not be confirmed from an official platform page.

### ARCH-03 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** 3. GPU-server-scaled, shape-invariant virtual-node tiering
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Without `--vnodes`, `schedule.py` runs in a per-client mode where each of the `--nodes` clients simulates its own share of the fleet (`--hosts`, `--fleet-gpus` or `--gpus-per-node`).
- **Why it breaks a human or AI agent:** This is accurate, but the runbook flag table presents `--nodes` only as `1 with --vnodes` and never states the per-client default of 6. An agent that reads only the architecture still needs the code default, which the operator runbook omits.


---

## Low Severity Findings (Split by Bucket)

### ARCH-04 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** 2. Normalized trace schema and adapters
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Canonical form: aeiou's common prompt trace v1 (JSON Lines), extended with a `kvbench` object.
- **Why it breaks a human or AI agent:** JSONL/JSON Lines, SHA-256, LRU, and RDMA appear without expansion in this document.

### ARCH-05 — Accessibility & Diagram Semantics
- **Severity:** `Low`
- **Section / Heading:** 1. Pipeline
- **Bucket:** `Accessibility & Diagram Semantics`
- **Status:** `Verified`
- **Verbatim Quote:**
  > trace (any supported format)
  >   -> traces.py        canonical prompt-trace v1 JSONL (+ kvbench extension)
- **Why it breaks a human or AI agent:** The pipeline diagram is plain text and readable, but it is an unlabeled fence. No image alt text is missing because the repository docs contain no raster figures.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| aeiou base commit | `fb85f5a6` | n/a | GitHub commit URL HTTP 200 (Verified) |

- **Link Audit Summary:** No external http links. Section cross-references are prose, not anchors.
