# readme Audit Findings — kvbench README

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/cursor/kvbench-tier2-doc-audit-72cd/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/09c9ce51e9bc160eff94231acf98e49df9debf48/README.md`
- **Live HTML Date:** `not shown on GitHub blob; branch commit 09c9ce5 at 2026-12-23 8:33 AM ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `14`, tables: `5`, figures: `2`

---

## Medium Severity Findings

### README-01 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** Quick start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > git clone https://github.com/fincherjc/kvbench.git
  > cd kvbench
  > # git clone checks out the default branch, main. These steps describe the revision
  > # you are reading. If that revision is not on main yet, check out the branch or
  > # commit that contains this file before building.
- **Why it breaks a human or AI agent:** The clone command checks out main. Main still documents a MinIO self-test and does not contain this revision. The comment warns the reader, but an agent that runs the uncommented commands still builds from main rather than from the audited text.


---

## Low Severity Findings (Split by Bucket)

### README-02 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** How it works
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > trace (AIPerf/Mooncake, Azure, ShareGPT, AgentX, prompt trace v1)
- **Why it breaks a human or AI agent:** AIPerf, Mooncake, ShareGPT, and AgentX are trace-format names used before this file says what each source is. ARCHITECTURE_V4.md describes the adapters, but this README does not expand the names.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Rust | `1.99.1` | channel-rust-1.99.1.toml lists version 1.99.1 (Verified) | — |
| Rust nightly for BPF | `nightly-2026-10-15` | dated channel file HTTP 200 (Verified) | — |
| bpf-linker | `v0.12.0` | both release archives HTTP 200 and SHA-256 matched the README (Verified) | — |
| aeiou base commit | `fb85f5a6` | n/a | GitHub commit URL HTTP 200 (Verified) |

- **Link Audit Summary:** Internal relative links resolve. External links checked HTTP 200, including aeiou, rustup, and both bpf-linker archives. bpf-linker SHA-256 values matched.
