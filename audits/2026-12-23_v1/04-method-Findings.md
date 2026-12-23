# method Audit Findings — kvbench method

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/docs/METHOD.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/docs/METHOD.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `19`, tables: `6`, figures: `1`

---

## Medium Severity Findings

### METHOD-01 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** The scorecard
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Unverified`
- **Verbatim Quote:**
  > The report also gives aggregate read and write bandwidth, hydration p95 and storage throughput in tokens/s (MLPerf-compatible headline metrics).
- **Why it breaks a human or AI agent:** ARCHITECTURE_V4.md says kvbench is standalone with no dependency on MLPerf Storage. This sentence claims MLPerf compatibility without naming the MLPerf Storage version, metric definitions, or rules. Public MLPerf Storage v3 pages describe KV-cache tokens/s and bandwidth, but the kvbench report fields were not shown to follow those submission rules. An agent cannot verify the compatibility claim from the docs.

### METHOD-02 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Verdicts
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | PASS | The run is valid and no gate failed |
- **Why it breaks a human or AI agent:** The PASS row does not say that M1 may be unscored. The next row and the README do. A reader using only this table can treat an unscored M1 as incompatible with PASS.

### METHOD-03 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** What a resuming user sees (all deep tiers together)
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | **M5 Resume latency** | How long does a resume wait? | p95 hydration of warm turns fetching 8k-64k tokens. Independent of the prefill curve. | <= 1,000 ms |
- **Why it breaks a human or AI agent:** score.py sets M5 to n/a when no warm turn falls in the 8k-64k window, and an n/a gate does not fail the run. The method table presents only the pass bar, so a short run with no qualifying M5 turns is not explained.


---

## Low Severity Findings (Split by Bucket)

### METHOD-05 — Copyediting & Structural Hygiene
- **Severity:** `Low`
- **Section / Heading:** Prefill curves
- **Bucket:** `Copyediting & Structural Hygiene`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | mixtral-8x22b, H100, TP8 | Calibrated: 32,768 tok/s from a batched vLLM measurement; linear, so slightly favours the GPU at long context |
- **Why it breaks a human or AI agent:** prefillprofiles/README.md describes the same curve as overstating GPU speed at 64k+ and says that is conservative for storage. The method wording 'slightly favours the GPU' is directionally consistent but does not say the long-context effect is unbounded by a measured attention term.

### METHOD-04 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Tiers and topologies
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | HBM, DRAM | GPU and host memory (simulated) | – | no |
- **Why it breaks a human or AI agent:** HBM, DRAM, LRU, RDMA, and MLPerf are used without expansion in this file.

---

## Appendix: Version / EOL Inventory & Link Summary

- **Link Audit Summary:** No external http links.
