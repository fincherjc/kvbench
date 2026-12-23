# deploy Audit Findings — Deploying kvbench in the lab

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/DEPLOY.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/DEPLOY.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `14`, tables: `5`, figures: `6`

---

## Medium Severity Findings

### DEPLOY-01 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 1. Unpack and configure
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > git clone https://github.com/fincherjc/kvbench.git
  > cd kvbench
  > # git clone checks out the default branch, main. If the revision you are reading
  > # is not on main yet, check out that branch or commit before building.
- **Why it breaks a human or AI agent:** The documented clone installs main. Until this revision is merged, main does not contain the deploy layout, CUOBJ_ENV_PATH_JSON handling, or the POSIX-only self-test described here.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu client hosts | `24.04 LTS` | standard support through May 2029 (Verified) | — |
| CUDA Toolkit for cuObject | `13.1.1 or later` | cuObject getting-started page states CUDA Toolkit 13.1.1 or later (Verified) | — |

- **Link Audit Summary:** Internal links resolve. Ubuntu release cycle, aeiou, and cuObject getting-started URLs returned HTTP 200.
