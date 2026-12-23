# architecture Audit Findings — kvbench architecture

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/docs/ARCHITECTURE_V4.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/docs/ARCHITECTURE_V4.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `9`, tables: `1`, figures: `1`

---

## Medium Severity Findings

### ARCH-01 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** 3. GPU-server-scaled, shape-invariant virtual-node tiering
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Unverified`
- **Verbatim Quote:**
  > H100-NVL uses a modeling assumption of 2,048; NVIDIA documents H100 NVL as a 94 GB PCIe GPU, and no official HGX H100 NVL platform page states 2 TB system memory.
- **Why it breaks a human or AI agent:** The document discloses that 2,048 is not an official platform figure, but the architecture still lists that stored host-DRAM value for H100-NVL sizing. A logged-out reader cannot confirm the number from a public NVIDIA platform page.


---

## Low Severity Findings (Split by Bucket)

### ARCH-02 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** 5. Execution
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > aeiou's answers file (`order/*.answers`: path XXH3-64, issued/done time, op kind, present flag)
- **Why it breaks a human or AI agent:** XXH3-64 is used without expansion. A reader cannot tell from this file that it names a 64-bit hash of the object path.

### ARCH-03 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** 2. Normalized trace schema and adapters
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > think time after the previous answer, matching AIPerf's `delay` field.
- **Why it breaks a human or AI agent:** AIPerf, and later Mooncake, ShareGPT, and AgentX, are used as format names without a one-line expansion of what each source is.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| aeiou base commit | `fb85f5a6` | n/a | GitHub commit URL HTTP 200 (Verified) |

- **Link Audit Summary:** Relative GPU-profile link resolves. aeiou commit URL returned HTTP 200.
