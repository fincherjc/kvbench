# lab-validation Audit Findings — Lab Validation Runbook

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/docs/LAB_VALIDATION_RUNBOOK.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/docs/LAB_VALIDATION_RUNBOOK.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `17`, tables: `0`, figures: `0`

---

## High Severity Findings

### LAB-01 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** 1. Prerequisites and building aeiou
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > export CUFILE_ENV_PATH_JSON=$PWD/kvbench/cuobj.json    # from the repository root
- **Why it breaks a human or AI agent:** NVIDIA cuObject getting-started docs say the client does not use CUFILE_ENV_PATH_JSON for configuration-file selection and that applications must use CUOBJ_ENV_PATH_JSON. The lab check can report success while the current client ignores the exported path.


---

## Medium Severity Findings

### LAB-02 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 1. Prerequisites and building aeiou
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > The script clones aeiou at base commit `fb85f5a6` into `AEIOU_DIR` (default `/workspace/aeiou`) if it is absent, applies the patches, builds `runner/target/release/aeiou` and links (or with `--copy`, copies) it to `bin/aeiou`.
- **Why it breaks a human or AI agent:** /workspace/aeiou is a machine-local default, not a path an external clone creates. The build also needs network access to github.com/FileSystemGuy/aeiou. Neither the clone URL nor a non-/workspace default is stated in this section.

### LAB-03 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 1. Prerequisites and building aeiou
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > 1. Make sure Rust (`cargo`), `cc`/`ar` and `git` are installed.
- **Why it breaks a human or AI agent:** Section 3 later requires jq to compare schedule fingerprints. jq is not listed here. setup.sh installs jq on Ubuntu clients, but these commands are written from the repository root and can run before that install.

### LAB-04 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 3. Building client-shape-invariant schedules
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > python3 kvbench/schedule.py build \
  >   --trace /data/traces/agentic_lab_2000s.jsonl \
- **Why it breaks a human or AI agent:** The schedule commands require /data/traces/agentic_lab_2000s.jsonl. The runbook never says how to obtain that file.

### LAB-05 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 6. Lab sign-off checklist
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > - [ ] `python3 -m unittest discover -s kvbench/tests -p 'test_*.py'` passes on a lab client host
  >       (or `kvbench/tests/test_e2e.sh`).
- **Why it breaks a human or AI agent:** The end-to-end suite fails if MinIO is missing at ~/.local/aeiou-tools/minio. This runbook never mentions MinIO, so a sign-off agent cannot prepare the dependency from this document.

### LAB-07 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** 3. Building client-shape-invariant schedules
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > `--nodes P` sets how many physical clients
  > execute the V virtual nodes (default 1 with `--vnodes`)
- **Why it breaks a human or AI agent:** The parenthetical is correct for virtual-node mode. The same section's examples always pass --vnodes, so the omitted default of 6 without --vnodes is less harmful here than in the runbook, but an agent copying the flag description still does not learn the per-client default.


---

## Low Severity Findings (Split by Bucket)

### LAB-06 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Opening
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > This runbook validates standalone kvbench end to end on a lab cluster of `P >= 1` client hosts
  > (UVMs; `kvbench/setup.sh` targets Ubuntu 24.04 LTS and warns on other versions).
- **Why it breaks a human or AI agent:** UVM, RDMA, and O_DIRECT-related terms are used without expansion.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu | `24.04 LTS` | standard security maintenance until 31 May 2029 (Verified) | — |
| aeiou base commit | `fb85f5a6` | n/a | GitHub commit URL HTTP 200 (Verified) |

- **Link Audit Summary:** No markdown links. Placeholder endpoints use angle-bracket hostnames.
