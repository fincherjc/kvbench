# aeiou-pr-summary Audit Findings — aeiou PR summary (third_party)

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/third_party/aeiou-pr/PR_SUMMARY.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/third_party/aeiou-pr/PR_SUMMARY.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `5`, tables: `0`, figures: `0`

---

## Medium Severity Findings

### PR-01 — Copyediting & Structural Hygiene
- **Severity:** `Med`
- **Section / Heading:** Header
- **Bucket:** `Copyediting & Structural Hygiene`
- **Status:** `Verified`
- **Verbatim Quote:**
  > - **Branch:** `feat/s3-timeline-cuobj` (local in `/workspace/aeiou`, nothing pushed)
- **Why it breaks a human or AI agent:** This is a public repository document, but it describes a local checkout path and an unpushed branch. An external reader cannot find /workspace/aeiou or confirm the branch state from GitHub.

### PR-02 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Verification
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Unverified`
- **Verbatim Quote:**
  > - **Default MinIO `object::` integration tests (`--test-threads=4`):** 22 passed, 0 failed
  > - **Default `options::` tests:** 7 passed, 0 failed
  > - **Default lib `object::` unit tests:** 7 passed, 0 failed
  > - **`--features cuobj` unit tests (`cuobj::tests::*`):** 5 passed, 0 failed
  > - **`--features cuobj` integration test (`object::s3_rdma_*`):** 1 passed, 0 failed
- **Why it breaks a human or AI agent:** These pass counts were not re-run in this audit, and the MinIO release named in the same section is no longer downloadable from the public archive URL (HTTP 410). An external reader cannot reproduce the verification from the published binary location.

### PR-03 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** Caveats
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Hardware RDMA data transfer against a live S3/RDMA server + ConnectX NIC requires `libcuobjclient.so.1` and `cufile.json` on a GPU/RDMA node
- **Why it breaks a human or AI agent:** The product docs configure cuObject through cuobj.json and CUFILE_ENV_PATH_JSON. This caveat names cufile.json. NVIDIA now documents /etc/cuobj.json and CUOBJ_ENV_PATH_JSON for cuObject configuration. The caveat also says a GPU/RDMA node is required, while kvbench docs say S3 over RDMA lands in host memory and do not state the NVIDIA GPU-driver prerequisite.

### PR-04 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** Verification
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified`
- **Verbatim Quote:**
  > - **Local MinIO:** `minio.linux-amd64.RELEASE.2025-09-07T16-13-09Z` installed at `~/.local/aeiou-tools/minio`, SHA-256 verified `7c5bd8512c6e966455b1d198209358b2d191c77a83ab377c4073281065fb855f`.
- **Why it breaks a human or AI agent:** The checksum cannot be checked by a new reader because the public MinIO archive URL for that release returned HTTP 410, and the current linux-amd64 MinIO download URL also returned HTTP 410 during this audit.


---

## Low Severity Findings (Split by Bucket)

### PR-06 — Links, Paywalls & Verification Dead Ends
- **Severity:** `Low`
- **Section / Heading:** Header
- **Bucket:** `Links, Paywalls & Verification Dead Ends`
- **Status:** `Verified`
- **Verbatim Quote:**
  > - **Base commit:** `fb85f5a6`
- **Why it breaks a human or AI agent:** The base commit is not linked. The commit URL https://github.com/FileSystemGuy/aeiou/commit/fb85f5a6 returned HTTP 200, so the pin is publicly reachable, but this document does not give the reader that URL.

### PR-05 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Commits
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Adds optional Cargo feature `cuobj = ["object"]` (OFF by default) with zero new external crates and zero compile-time CUDA dependency.
- **Why it breaks a human or AI agent:** RDMA, SigV4, ABI, and CUDA are not expanded. This third_party note is written as an internal patch summary rather than an external getting-started page.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| aeiou base commit | `fb85f5a6` | n/a | GitHub commit URL HTTP 200 (Verified) |
| MinIO | `RELEASE.2025-09-07T16-13-09Z` | archive download HTTP 410 (Verified) | — |

- **Link Audit Summary:** No URLs. third_party document audited separately from product docs.
