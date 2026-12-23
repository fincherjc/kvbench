# prefill-profiles Audit Findings — Prefill curves

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/kvbench/prefillprofiles/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/kvbench/prefillprofiles/README.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `3`, tables: `1`, figures: `2`

---

## Medium Severity Findings

### PREFILL-02 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** Shipped curves
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `dense-320k_H100_tp8_BF16.json` | **no** | 1,990 | llm-d inference-sim order-of-magnitude estimate ([latency profiles](https://github.com/llm-d/llm-d-inference-sim/blob/main/docs/latency-profiles.md)); not a measurement. Replace with a measured long-context curve before scoring dense-320k. |
- **Why it breaks a human or AI agent:** The curve is disclosed as uncalibrated, and the llm-d page says the numbers are order-of-magnitude estimates. A reader still has no measured dense-320k curve in this repository, so M1 for that model cannot be treated as a measured GPU speed.


---

## Low Severity Findings (Split by Bucket)

### PREFILL-01 — Links, Paywalls & Verification Dead Ends
- **Severity:** `Low`
- **Section / Heading:** Shipped curves
- **Bucket:** `Links, Paywalls & Verification Dead Ends`
- **Status:** `Secondary (Millstone AI benchmark)`
- **Verbatim Quote:**
  > | `gpt-oss-120b_H100_tp1_MXFP4.json` | yes | 12,603 | points from measured TTFT (time to first token) at concurrency 1 on 1 GPU: schedules must use `--tp 1`. Source: [Millstone AI benchmark](https://www.millstoneai.com/inference-benchmark/gpt-oss-120b-mxfp4-1x-h100-sxm) (Secondary). MXFP4 is the microscaling 4-bit format named by that page. |
- **Why it breaks a human or AI agent:** 12,603 matches 32768 / 2.6 s from the Millstone TTFT of 2.6s at 1 request, and the shipped curve stores prefill_s 2.6 at 32768 tokens. The source is a third-party benchmark, which the table labels Secondary.

---

## Appendix: Version / EOL Inventory & Link Summary

- **Link Audit Summary:** vLLM PR, Millstone, and llm-d latency-profile URLs returned HTTP 200. Mixtral 32,768 tok/s matches 8 x 8192 / 2.00 s. dense-320k JSON uses overhead 0.08 s and 0.0005 s/token, matching the llm-d 70B H100 TP8 per-token profile.
