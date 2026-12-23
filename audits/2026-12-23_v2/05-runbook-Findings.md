# runbook Audit Findings — kvbench runbook

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/docs/RUNBOOK.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/docs/RUNBOOK.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `11`, tables: `6`, figures: `7`

---

## Medium Severity Findings

### RUNBOOK-01 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** Opening
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > git clone https://github.com/fincherjc/kvbench.git
  > cd kvbench
  > # git clone checks out the default branch, main. If the revision you are reading
  > # is not on main yet, check out that branch or commit before continuing.
- **Why it breaks a human or AI agent:** The runbook clone checks out main. Main does not yet contain this runbook's install, endpoint, or self-test instructions.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu | `24.04 LTS` | standard security maintenance until May 2029 (Verified) | — |
| ConnectX | `ConnectX-5 or newer` | ConnectX-5 product line end-of-life; the runbook states this (Verified) | — |

- **Link Audit Summary:** Internal links resolve. Ubuntu and ConnectX-5 URLs returned HTTP 200. NFS mount option strings match the shipped target files, including hard.
