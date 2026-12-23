# deploy Audit Findings — Deploying kvbench in the lab

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/DEPLOY.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/DEPLOY.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `11`, tables: `5`, figures: `0`

---

## High Severity Findings

### DEPLOY-01 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** 1. Unpack and configure
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > scp <kvbench archive>.zip client-0:~ && ssh client-0   # client-0 = the controller, HOSTS[0]
  > unzip <kvbench archive>.zip && cd <repository root>/kvbench && chmod +x *.sh *.py tests/*.sh
- **Why it breaks a human or AI agent:** The public repository has no release archive linked from this guide, and the placeholders are not replaced by a clone URL. An external reader cannot obtain the tree this step assumes.

### DEPLOY-02 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** 2. Install and check
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > ./deploy.sh && ./deploy.sh --rdma          # every host: "setup complete", "setup-rdma complete"
  > cd /opt/kvbench
  > ./tests/test_e2e.sh     # unittest suite through bin/aeiou; MinIO at ~/.local/aeiou-tools/minio
- **Why it breaks a human or AI agent:** After deploy, the kit lives at /opt/kvbench, but runner.py looks for the aeiou binary at the parent of that directory (/opt/bin/aeiou) unless AEIOU_BIN is set. deploy.sh does not copy bin/aeiou. The self-test line also names the MinIO path without an install step, and the documented MinIO release archive returns HTTP 410.

### DEPLOY-03 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** 1. Unpack and configure
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > If the Objects endpoint rejects cuObject's DC token, set `CUFILE_ENV_PATH_JSON=${KVBENCH_DIR}/cuobj_ext.json` (RC transport) in `targets/s3-rdma.env`.
- **Why it breaks a human or AI agent:** Current NVIDIA cuObject client docs say configuration-file selection uses CUOBJ_ENV_PATH_JSON or /etc/cuobj.json, and that the client does not use CUFILE_ENV_PATH_JSON. An operator who follows this sentence can leave the shipped cuobj.json unselected, including the RDMA addresses setup-rdma.sh writes.

### DEPLOY-04 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** 0. Before you start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > S3: the Objects test bucket, access keys, HTTP/HTTPS endpoints, and the RDMA endpoint if it differs.
- **Why it breaks a human or AI agent:** targets/s3-rdma.env always sets S3_RDMA_ENDPOINT=${S3_RDMA_ENDPOINT}. If that variable is left unset, as cluster.env.example does by commenting it out, targets.py leaves the literal string ${S3_RDMA_ENDPOINT} and runner.py uses it as AWS_ENDPOINT_URL. The guide's 'if it differs' wording does not warn that an unset variable becomes a literal endpoint.


---

## Medium Severity Findings

### DEPLOY-05 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 0. Before you start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > S3 over RDMA (`s3-rdma`): an RDMA NIC in each client, `libcuobjclient.so.1`, and an aeiou built with `--features cuobj` (`scripts/build_aeiou.sh --cuobj`).
- **Why it breaks a human or AI agent:** NVIDIA's public cuObject getting-started page requires CUDA Toolkit 13.1.1 or later, a matching GPU driver, and ConnectX-5 or newer. This section names the library and the NIC role but not the CUDA version or driver prerequisite, so an agent can attempt RDMA setup on an unsupported toolkit.

### DEPLOY-06 — Prerequisites & Missing Steps
- **Severity:** `Med`
- **Section / Heading:** 4. Size the 128-GPU fleet and pick rates
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > mkdir -p traces && cp /path/to/agentic_lab_2000s.jsonl traces/
- **Why it breaks a human or AI agent:** The 128-GPU walk-through depends on agentic_lab_2000s.jsonl, but no public location, checksum, or format note is given. A reader cannot obtain the trace from this guide.


---

## Low Severity Findings (Split by Bucket)

### DEPLOY-08 — Versions, SKUs & EOL
- **Severity:** `Low`
- **Section / Heading:** 0. Before you start
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified`
- **Verbatim Quote:**
  > `P >= 1` Ubuntu 24.04 client hosts (UVMs)
- **Why it breaks a human or AI agent:** Ubuntu 24.04 LTS standard security maintenance runs through May 2029, so the pin is currently supported. The guide does not state that support window, which an agent checking lifecycle cannot confirm from the doc alone.

### DEPLOY-07 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** 0. Before you start
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > `P >= 1` Ubuntu 24.04 client hosts (UVMs), with passwordless SSH from the controller
- **Why it breaks a human or AI agent:** UVM is not expanded on first use. Later docs also use UVM without defining it.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu client hosts | `24.04` | standard support through May 2029 (Verified) | — |

- **Link Audit Summary:** Internal links resolve. No external http links.
