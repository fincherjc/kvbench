# readme Audit Findings — kvbench README

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/README.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `9`, tables: `4`, figures: `1`

---

## High Severity Findings

### README-01 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** Quick start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > cd kvbench
  > cp cluster.env.example cluster.env && vi cluster.env     # HOSTS, S3 endpoints and keys, NFS_EXPORT, targets
  > ./deploy.sh                                            # install on every host in HOSTS
- **Why it breaks a human or AI agent:** A logged-out reader is dropped into cd kvbench with no clone URL, no Rust toolchain step, no trace download, and no statement that bin/aeiou, scripts/, and third_party/ must exist beside kvbench/. An agent executing the block cannot obtain the repository or the workload driver from this section.

### README-02 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** Quick start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > ./tests/test_e2e.sh                                    # self-test on one machine (needs MinIO)
- **Why it breaks a human or AI agent:** The self-test requires MinIO at ~/.local/aeiou-tools/minio, but this file never says where to install it or which release. The historical MinIO archive URL for the release named in third_party returns HTTP 410, so a reader cannot complete the documented self-test from public docs.

### README-03 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** Quick start
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > ./deploy.sh                                            # install on every host in HOSTS
- **Why it breaks a human or AI agent:** deploy.sh rsyncs only the kvbench/ directory to /tmp/kvbench and setup.sh installs that directory at /opt/kvbench. setup.sh then looks for ../bin/aeiou and ../scripts/build_aeiou.sh, which are not deployed. After this quick start, remote hosts do not receive the aeiou binary or the build script the rest of the README says the kit needs.


---

## Medium Severity Findings

### README-04 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Storage targets
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `nfs-rdma` | shared | files, O_DIRECT | NFSv4.2, `proto=rdma,port=20049`, `lookupcache=positive,actimeo=1` |
- **Why it breaks a human or AI agent:** The shipped nfs-rdma.env mount options also include rsize=1048576, wsize=1048576, and hard. A reader or agent reconstructing the mount from this table omits options that change failure behavior and transfer size.

### README-05 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Metrics and verdicts
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > `INVALID` | the run cannot be trusted: a client headroom gate tripped, aeiou host lateness, results on the data filesystem, missing telemetry, audit hash mismatch, or clock skew over the limit
- **Why it breaks a human or AI agent:** METHOD.md and ARCHITECTURE_V4.md define the telemetry condition more narrowly: missing timeline lag p99, or missing staging telemetry on a plan with writes. The broader README phrase lets an agent treat any absent telemetry field as INVALID.


---

## Low Severity Findings (Split by Bucket)

### README-06 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Opening paragraph and How it works
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > kvbench benchmarks a storage system as a deep KV-cache tier for LLM inference, sitting behind GPU HBM and host DRAM, without needing GPUs.
- **Why it breaks a human or AI agent:** KV, LLM, HBM, DRAM, and later RDMA, NVMe, TP, and NIC are used before expansion. A human new to the project and an agent building a glossary cannot resolve the terms from this file alone.

### README-08 — Accessibility & Diagram Semantics
- **Severity:** `Low`
- **Section / Heading:** How it works
- **Bucket:** `Accessibility & Diagram Semantics`
- **Status:** `Verified`
- **Verbatim Quote:**
  > trace (AIPerf/Mooncake, Azure, ShareGPT, AgentX, prompt trace v1)
  >   -> schedule.py   tier simulation over V virtual inference nodes
- **Why it breaks a human or AI agent:** The pipeline is an ASCII fence, so the text survives HTML-to-Markdown. It has no caption or surrounding sentence that names the diagram, so a screen-reader user hears an unlabeled code block before the later bullets.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu | `not pinned in this file` | n/a | — |

- **Link Audit Summary:** Internal relative links resolve. No external http links. GitHub blob HTTP 200; raw HTTP 200.
