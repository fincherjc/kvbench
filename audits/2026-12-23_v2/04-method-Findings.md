# method Audit Findings — kvbench method

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/docs/METHOD.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/docs/METHOD.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `19`, tables: `7`, figures: `1`

---

## Medium Severity Findings

### METHOD-01 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** Virtual nodes and the DRAM default
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Unverified`
- **Verbatim Quote:**
  > H100-NVL uses a modeling assumption of 2,048, which is not an official NVIDIA HGX H100 NVL platform claim.
- **Why it breaks a human or AI agent:** The method discloses the assumption, but H100-NVL sizing still uses 2,048. No official public platform page confirmed that host-DRAM figure.

### METHOD-02 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** Virtual nodes and the DRAM default
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > The GH200 3,840 figure is a modeling assumption: 8 × the GH200 superchip's up-to-480 GB LPDDR5X capacity.
- **Why it breaks a human or AI agent:** The Grace guide supports the up-to-480 GB CPU-memory figure, but it does not define an 8-GPU GH200 server. The 3,840 stored value remains a modeling assumption that a reader cannot confirm as a shipping SKU.


---

## Low Severity Findings (Split by Bucket)

### METHOD-03 — Links, Paywalls & Verification Dead Ends
- **Severity:** `Low`
- **Section / Heading:** Prefill curves
- **Bucket:** `Links, Paywalls & Verification Dead Ends`
- **Status:** `Secondary (Millstone AI benchmark)`
- **Verbatim Quote:**
  > Calibrated from a third-party TTFT (time to first token) measurement at concurrency 1 ([Millstone AI benchmark](https://www.millstoneai.com/inference-benchmark/gpt-oss-120b-mxfp4-1x-h100-sxm), Secondary).
- **Why it breaks a human or AI agent:** The gpt-oss curve is labeled Secondary. The Millstone page shows TTFT 2.6s at 1 request, and the shipped points file uses prefill_s 2.6 at 32768 tokens. That measurement is not an NVIDIA or OpenAI datasheet.

---

## Appendix: Version / EOL Inventory & Link Summary

- **Link Audit Summary:** vLLM PR, Millstone, and llm-d latency-profile URLs returned HTTP 200. The vLLM page contains the H100 TP8 Mixtral 8 x 8192 row at 2.00 s.
