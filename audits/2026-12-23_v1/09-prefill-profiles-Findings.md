# prefill-profiles Audit Findings — Prefill curves

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/kvbench/prefillprofiles/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/kvbench/prefillprofiles/README.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `3`, tables: `1`, figures: `0`

---

## Medium Severity Findings

### PREFILL-01 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Shipped curves
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified / Unverified`
- **Verbatim Quote:**
  > | `dense-320k_H100_tp8_BF16.json` | **no** | 1,990 | llm-d inference-sim estimate, about 10x too slow, which makes storage look better than it is; replace with a measured long-context curve before scoring dense-320k |
- **Why it breaks a human or AI agent:** The shipped JSON uses overhead 0.08 s and 0.0005 s/token, which matches the llm-d 70B H100 TP8 per-token profile (80 ms and 500 us). The llm-d page calls its numbers order-of-magnitude estimates and lists 0.40-0.60 ms/token for that row. The 'about 10x too slow' multiplier is not derived on either page and was not verified against a measured dense-320k curve.

### PREFILL-02 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Shipped curves
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > A schedule whose model, GPU and TP have no curve falls back to a linear recompute time at the
  > schedule's `prefill_tps` for M1.
- **Why it breaks a human or AI agent:** This fallback matches plan.py, which catches a missing curve and uses the schedule prefill_tps. RUNBOOK.md troubleshooting still tells the operator to expect a no-prefill-curve error. The two operator documents disagree about whether a missing curve stops the run.


---

## Low Severity Findings (Split by Bucket)

### PREFILL-04 — Links, Paywalls & Verification Dead Ends
- **Severity:** `Low`
- **Section / Heading:** Shipped curves
- **Bucket:** `Links, Paywalls & Verification Dead Ends`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `mixtral-8x22b_H100_tp8_BF16.json` | yes | 32,768 | parametric, linear, from a batched vLLM run (8 x 8,192 tokens in 2.00 s); no long-context attention term, so it overstates GPU speed at 64k+ (conservative for storage) |
- **Why it breaks a human or AI agent:** The markdown table does not link the vLLM comment. The JSON source URL points at a GitHub comment. The public PR page does contain the 2024-10-18 H100 TP8 Mixtral table with 8 prompts of 8192 tokens in 2.00 s, so the 32,768 tok/s arithmetic checks out, but a reader of this README cannot open the citation.

### PREFILL-03 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Shipped curves
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Secondary (Millstone AI benchmark)`
- **Verbatim Quote:**
  > | `gpt-oss-120b_H100_tp1_MXFP4.json` | yes | 12,603 | points from measured TTFT at concurrency 1 on 1 GPU: schedules must use `--tp 1` |
- **Why it breaks a human or AI agent:** TTFT, TP, and MXFP4 are not expanded. The 12,603 tok/s figure matches 32768 / 2.60 s from the cited Millstone page, which is a third-party benchmark rather than an NVIDIA or OpenAI datasheet.

---

## Appendix: Version / EOL Inventory & Link Summary

- **Link Audit Summary:** No URLs in the markdown. Calibration citations live in the JSON curve files.
