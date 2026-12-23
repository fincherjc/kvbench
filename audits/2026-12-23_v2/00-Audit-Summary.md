# External Public-Doc Audit Summary

- **Audit Date:** `2026-12-23`
- **Auth Mode:** `logged_out_public`
- **Primary Source of Truth:** `live_html`
- **Agent-Readiness Checks:** `True`
- **Allowed Official Public Sources:** `https://ubuntu.com/about/release-cycle`, `https://www.nvidia.com/en-us/data-center/gb200-nvl72/`, `https://docs.nvidia.com/dgx/dgxb200-user-guide/introduction-to-dgxb200.html`, `https://docs.nvidia.com/dgx/dgxb300-user-guide/introduction-to-dgxb300.html`, `https://docs.nvidia.com/dgx/dgxa100-user-guide/introduction-to-dgxa100.html`, `https://docs.nvidia.com/dgx/dgxh100-user-guide/introduction-to-dgxh100.html`, `https://docs.nvidia.com/reference-architectures/hgx-ai-factory-h100-h200-b200/components`, `https://docs.nvidia.com/reference-architectures/hgx-ai-factory/components`, `https://docs.nvidia.com/gpudirect-storage/cuobject/cuobject-client-release-notes/getting-started.html`, `https://networking-docs.nvidia.com/connectx5enhw/`, `https://www.nvidia.com/en-us/data-center/a100/`, `https://www.nvidia.com/en-us/data-center/h100/`, `https://docs.nvidia.com/dccpu/grace-perf-tuning-guide/`, `https://instinct.docs.amd.com/projects/system-acceptance/en/latest/common/prerequisites.html`, `https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi300x.html`, `https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi325x.html`, `https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi350x.html`, `https://instinct.docs.amd.com/projects/system-acceptance/en/latest/gpus/mi355x.html`, `https://docs.olcf.ornl.gov/systems/frontier_user_guide.html`, `https://docs.sglang.io/docs/advanced_features/hicache_design`, `https://docs.nvidia.com/dynamo/v1.4.1/knowledge-base/modular-components/kvbm/overview`, `https://static.rust-lang.org/dist/channel-rust-1.99.1.toml`, `https://static.rust-lang.org/dist/2026-10-15/channel-rust-nightly.toml`
- **Allowed Secondary Sources:** `https://www.millstoneai.com/inference-benchmark/gpt-oss-120b-mxfp4-1x-h100-sxm` (`Secondary (Millstone AI benchmark)`)

## Target Documents & Findings Rollup

| Doc ID | Title | Live HTML Date | Version History | Exposed PDF Cover | High | Med | Low | Report |
| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :--- |
| `readme` | kvbench README | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 1 | [01-readme-Findings.md](./01-readme-Findings.md) |
| `deploy` | Deploying kvbench in the lab | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 0 | [02-deploy-Findings.md](./02-deploy-Findings.md) |
| `architecture` | kvbench architecture | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 2 | [03-architecture-Findings.md](./03-architecture-Findings.md) |
| `method` | kvbench method | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 2 | 1 | [04-method-Findings.md](./04-method-Findings.md) |
| `runbook` | kvbench runbook | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 0 | [05-runbook-Findings.md](./05-runbook-Findings.md) |
| `lab-validation` | Lab Validation Runbook | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 0 | [06-lab-validation-Findings.md](./06-lab-validation-Findings.md) |
| `kit-readme` | kvbench runnable kit README | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 0 | [07-kit-readme-Findings.md](./07-kit-readme-Findings.md) |
| `gpu-profiles` | GPU templates | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 2 | 1 | [08-gpu-profiles-Findings.md](./08-gpu-profiles-Findings.md) |
| `prefill-profiles` | Prefill curves | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 1 | 1 | [09-prefill-profiles-Findings.md](./09-prefill-profiles-Findings.md) |
| `aeiou-pr-summary` | aeiou PR summary (third_party) | not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET | none published | — | 0 | 0 | 0 | [10-aeiou-pr-summary-Findings.md](./10-aeiou-pr-summary-Findings.md) |

---

## Verification Dead Ends (No Official Public Path)

1. GitHub blob HTML-to-Markdown extraction of the audited branch README returned Lines: 0 and an empty source fence. Logged-out raw Markdown for commit 09c9ce51e9bc160eff94231acf98e49df9debf48 matched the local files.
2. https://github.com/fincherjc/kvbench/llms.txt and https://raw.githubusercontent.com/fincherjc/kvbench/main/llms.txt returned HTTP 404. The branch raw llms.txt returned HTTP 200. The default branch does not publish this revision until it is merged.
3. git clone https://github.com/fincherjc/kvbench.git checks out main. Main README still says the self-test needs MinIO, and main has no llms.txt. The audited docs warn that clone checks out main, but the clone command itself still installs main.
4. H100-NVL host DRAM stored figure 2048 is labeled a modeling assumption. No official HGX H100 NVL platform page stating 2 TB system memory was found. NVIDIA documents H100 NVL as a 94GB GPU.
5. GH200 host DRAM stored figure 3840 is labeled a modeling assumption of 8 x 480 GB. The Grace Performance Tuning Guide does not define an 8-GPU GH200 server SKU.
6. The NVIDIA A100 HTML specifications table states A100 80GB as 80GB HBM2e and does not state the HBM type of A100 40GB. The A100-40 profile records that gap.
7. The scored lab walk-through needs an operator-supplied inference trace. The repository ships only kvbench/tests/mini_trace.jsonl.gz.
8. dense-320k is documented as an uncalibrated llm-d order-of-magnitude estimate. No measured dense-320k curve is published in this repository.
9. The gpt-oss-120b 12,603 tok/s figure matches 32768 / 2.6 s from the Millstone page, which is a third-party benchmark labeled Secondary.
10. third_party/aeiou-pr/0001 and 0002 patches still call an upstream test helper named minio. kvbench self-tests do not run those aeiou tests, and the audited product docs no longer require MinIO.

---

## Cross-Document Agent-Readiness & Conversion-Loss Baseline

### BASE-01 — Agent-accessibility baseline
- **Severity:** `Med`
- **Scope:** GitHub repository docs for fincherjc/kvbench
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > GET https://github.com/fincherjc/kvbench/llms.txt returned HTTP 404. GET https://raw.githubusercontent.com/fincherjc/kvbench/main/llms.txt returned HTTP 404. GET https://raw.githubusercontent.com/fincherjc/kvbench/cursor/kvbench-tier2-doc-audit-72cd/llms.txt returned HTTP 200. Accept: text/markdown on the repository URL still returned content-type text/html.
- **Why it breaks a human or AI agent:** The audited revision publishes llms.txt on the branch raw URL, but the repository default URL and the main raw URL still have no agent index. A generic crawler that starts at github.com/fincherjc/kvbench does not receive Markdown content negotiation.

### BASE-02 — HTML-to-MD conversion loss
- **Severity:** `Med`
- **Scope:** GitHub blob HTML-to-Markdown conversion
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > WebFetch of https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/README.md returned Lines: 0 and an empty markdown source fence. The same revision's raw URL returned the README body, including 'aeiou is the only workload driver'.
- **Why it breaks a human or AI agent:** An agent that converts the GitHub blob page can receive an empty document even though the logged-out raw Markdown contains the full text. The docs tell agents to fetch raw Markdown, but the blob URL remains the usual human link.

### BASE-03 — Native Markdown availability
- **Severity:** `Low`
- **Scope:** All audited markdown files on the branch
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > raw.githubusercontent.com URLs for commit 09c9ce51e9bc160eff94231acf98e49df9debf48 returned HTTP 200 text/plain for README.md, DEPLOY.md, docs/*.md, kvbench README files, third_party/aeiou-pr/PR_SUMMARY.md, and llms.txt, and each body matched the local file.
- **Why it breaks a human or AI agent:** Native Markdown is publicly available for this revision if the fetcher uses the raw URL. GitHub blob pages do not show a Last Updated date or a version-history table.

### BASE-04 — Diagram fallback and PDF drift
- **Severity:** `Low`
- **Scope:** Diagrams and PDFs
- **Status:** `Verified`
- **Observed DOM / Verbatim:**
  > Audited markdown contains ASCII pipeline and formula fences and no image links. README.md introduces its pipeline with 'The pipeline below is the kvbench data flow, from an inference trace to a scored report'. The repository exposes no PDF of these documents.
- **Why it breaks a human or AI agent:** There is no raster diagram whose labels could be lost, and no PDF cover that could drift from the live markdown. The pipeline meaning lives in fenced text that now has a preceding caption sentence.

---

## Unverified Links Inventory

- **Skipped / Unverified Links Logged:** `0` — see [99-Unverified-Links.md](./99-Unverified-Links.md)
