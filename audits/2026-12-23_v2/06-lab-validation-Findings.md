# lab-validation Audit Findings — Lab Validation Runbook

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/docs/LAB_VALIDATION_RUNBOOK.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/docs/LAB_VALIDATION_RUNBOOK.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `17`, tables: `0`, figures: `10`

---

## Medium Severity Findings

### LAB-01 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 1. Prerequisites and building aeiou
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Clone `https://github.com/fincherjc/kvbench.git` and work from that repository root.
  > `git clone` checks out the default branch, `main`. If the revision you are reading is not on
  > `main` yet, check out that branch or commit before continuing.
- **Why it breaks a human or AI agent:** Following the clone URL without the extra checkout installs main, which does not contain this lab runbook revision.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu | `24.04 LTS` | standard security maintenance until May 2029 (Verified) | — |
| aeiou base commit | `fb85f5a6` | n/a | GitHub commit URL HTTP 200 (Verified) |

- **Link Audit Summary:** Ubuntu, aeiou, and cuObject URLs returned HTTP 200. Placeholder lab endpoints use angle-bracket hostnames and are not links.
