# External Public-Doc Audit Summary

- **Audit Date:** `2026-12-23`
- **Auth Mode:** `logged_out_public`
- **Primary Source of Truth:** `live_html`
- **Agent-Readiness Checks:** `True`
- **Allowed Official Public Sources:** `https://ubuntu.com/about/release-cycle`, `https://documentation.ubuntu.com/release-notes/24.04/`, `https://www.nvidia.com/en-us/data-center/gb200-nvl72/`, `https://docs.nvidia.com/dgx/dgxb200-user-guide/introduction-to-dgxb200.html`, `https://docs.nvidia.com/dgx/dgxb300-user-guide/introduction-to-dgxb300.html`, `https://docs.nvidia.com/dgx/dgxa100-user-guide/introduction-to-dgxa100.html`, `https://docs.nvidia.com/dgx/dgxh100-user-guide/introduction-to-dgxh100.html`, `https://docs.nvidia.com/reference-architectures/hgx-ai-factory-h100-h200-b200/components`, `https://docs.nvidia.com/gpudirect-storage/cuobject/cuobject-client-release-notes/getting-started.html`, `https://networking-docs.nvidia.com/connectx5enhw/`, `https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/prerequisites.html`, `https://docs.olcf.ornl.gov/systems/frontier_user_guide.html`, `https://docs.sglang.io/docs/advanced_features/hicache_design`, `https://www.amd.com/content/dam/amd/en/documents/instinct-tech-docs/data-sheets/amd-instinct-mi300x-data-sheet.pdf`
- **Allowed Secondary Sources:** `https://www.millstoneai.com/inference-benchmark/gpt-oss-120b-mxfp4-1x-h100-sxm` (`Secondary (Millstone AI benchmark)`), `https://www.tomshardware.com/pc-components/gpus/nvidias-next-gen-ai-gpu-revealed-blackwell-b200-gpu-delivers-up-to-20-petaflops-of-compute-and-massive-improvements-over-hopper-h100` (`Secondary (Tom's Hardware Blackwell announcement coverage)`)

## Target Documents & Findings Rollup

| Doc ID | Title | Live HTML Date | Version History | Exposed PDF Cover | High | Med | Low | Report |
| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| `readme` | kvbench README | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 3 | 2 | 2 | [01-readme-Findings.md](./01-readme-Findings.md) |
| `deploy` | Deploying kvbench in the lab | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 4 | 2 | 2 | [02-deploy-Findings.md](./02-deploy-Findings.md) |
| `architecture` | kvbench architecture | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 1 | 2 | 2 | [03-architecture-Findings.md](./03-architecture-Findings.md) |
| `method` | kvbench method | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 0 | 3 | 2 | [04-method-Findings.md](./04-method-Findings.md) |
| `runbook` | kvbench runbook | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 3 | 4 | 1 | [05-runbook-Findings.md](./05-runbook-Findings.md) |
| `lab-validation` | Lab Validation Runbook | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 1 | 5 | 1 | [06-lab-validation-Findings.md](./06-lab-validation-Findings.md) |
| `kit-readme` | kvbench runnable kit README | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 2 | 2 | 2 | [07-kit-readme-Findings.md](./07-kit-readme-Findings.md) |
| `gpu-profiles` | GPU templates | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 1 | 5 | 2 | [08-gpu-profiles-Findings.md](./08-gpu-profiles-Findings.md) |
| `prefill-profiles` | Prefill curves | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 0 | 2 | 2 | [09-prefill-profiles-Findings.md](./09-prefill-profiles-Findings.md) |
| `aeiou-pr-summary` | aeiou PR summary (third_party) | not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET | none published | — | 0 | 4 | 2 | [10-aeiou-pr-summary-Findings.md](./10-aeiou-pr-summary-Findings.md) |

---

## Verification Dead Ends (No Official Public Path)

1. MinIO downloads required by the self-test are a dead end for a logged-out reader: https://dl.min.io/server/minio/release/linux-amd64/archive/minio.RELEASE.2025-09-07T16-13-09Z and https://dl.min.io/server/minio/release/linux-amd64/minio both returned HTTP 410, and the docs give no alternate install source.
2. The H100-NVL host-DRAM claim 'HGX H100 NVL: 2 TB system memory' has no official NVIDIA HGX H100 NVL platform page. H100 NVL is documented as a 94 GB PCIe GPU; the 2 TB server figure could not be confirmed publicly.
3. OEM host-memory claims in kvbench/gpuprofiles/README.md (Dell XE9680, Lenovo SR685a V3, Supermicro AS-8125GS-TNMR2, Supermicro AS-8126GS-TNMR, HPE ProLiant Compute XD685) are not linked to public datasheets and were not verified.
4. The 'MLPerf-compatible headline metrics' claim is not tied to a cited MLPerf Storage rules version, so a logged-out reader cannot confirm compatibility from the kvbench docs.
5. third_party/aeiou-pr/PR_SUMMARY.md test pass counts cannot be reproduced from the public MinIO archive, which returned HTTP 410.
6. GitHub blob HTML-to-Markdown extraction returned an empty README body even though logged-out HTML and raw markdown contained the document. Agents that only convert blob HTML have no reliable body.
7. AMD MI300X product page https://www.amd.com/en/products/accelerators/instinct/mi300/mi300x.html failed to connect from this audit host (curl status 000). The MI300X 192 GB HBM3 claim was instead checked against the AMD datasheet PDF.

---

## Cross-Document Agent-Readiness & Conversion-Loss Baseline

### BASE-01 — Agent-accessibility baseline
- **Severity:** `Med`
- **Scope:** GitHub repository docs for fincherjc/kvbench
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > GET https://github.com/fincherjc/kvbench/llms.txt returned HTTP 404; raw llms.txt also returned HTTP 404. Accept: text/markdown on the repository URL still returned content-type text/html.
- **Why it breaks a human or AI agent:** There is no llms.txt index and no Markdown content negotiation. Agents can still fetch raw.githubusercontent.com URLs, which returned HTTP 200 text/plain for every audited markdown file, but a generic HTML crawler is not offered a markdown export.

### BASE-02 — HTML-to-MD conversion loss
- **Severity:** `Med`
- **Scope:** GitHub blob HTML-to-Markdown conversion
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > WebFetch of https://github.com/fincherjc/kvbench/blob/main/README.md returned 'Lines: 0' and an empty markdown source fence, while a logged-out curl of the same blob returned HTML whose markdown-body contained 'aeiou is the only workload driver'.
- **Why it breaks a human or AI agent:** Some HTML-to-Markdown extractors drop the GitHub blob body even though the live logged-out HTML contains the document. An agent that trusts the converted blob can audit an empty page. The raw markdown URL remains the reliable public source.

### BASE-03 — Native Markdown availability
- **Severity:** `Low`
- **Scope:** All audited markdown files
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > raw.githubusercontent.com/fincherjc/kvbench/main/README.md returned HTTP 200 and content-type text/plain; charset=utf-8. The same was true for DEPLOY.md, docs/*.md, kvbench README files, and third_party/aeiou-pr/PR_SUMMARY.md.
- **Why it breaks a human or AI agent:** Native markdown is publicly available, so the repository is agent-readable if the fetcher uses the raw URL. GitHub blob pages do not show a Last Updated date or a version-history table.

### BASE-04 — Diagram fallback and PDF drift
- **Severity:** `Low`
- **Scope:** Diagrams and PDFs
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > Audited markdown contains ASCII pipeline fences and no image links, and the repository exposes no PDF of these documents.
- **Why it breaks a human or AI agent:** There is no raster diagram whose labels could be lost, and no PDF cover that could drift from the live markdown. Pipeline meaning still lives in unlabeled fenced blocks.

---

## Unverified Links Inventory

- **Skipped / Unverified Links Logged:** `5` — see [99-Unverified-Links.md](./99-Unverified-Links.md)
