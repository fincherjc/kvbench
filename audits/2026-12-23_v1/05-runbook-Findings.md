# runbook Audit Findings — kvbench runbook

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/docs/RUNBOOK.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/docs/RUNBOOK.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `8`, tables: `6`, figures: `0`

---

## High Severity Findings

### RUNBOOK-01 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** 2. Install and targets
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > cd kvbench
  > cp cluster.env.example cluster.env && vi cluster.env   # HOSTS, endpoints, keys, NFS_EXPORT, SHARED/LOCAL_TARGET
  > ./deploy.sh            # packages, aeiou (if bin/aeiou is missing), sysctls on every host in HOSTS
- **Why it breaks a human or AI agent:** The comment says deploy builds aeiou if bin/aeiou is missing. On a remote host after deploy, setup.sh looks for /opt/bin/aeiou and /opt/scripts/build_aeiou.sh because only kvbench/ was rsynced to /opt/kvbench. The documented install path does not place the binary or the build script where setup.sh searches.

### RUNBOOK-02 — Accuracy & Contradictions
- **Severity:** `High`
- **Section / Heading:** 2. Install and targets
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `s3-rdma` | shared | cuObject (`aeiou --s3 rdma`) | `cuobj.json` (DC transport); set `CUFILE_ENV_PATH_JSON` to `cuobj_ext.json` for RC |
- **Why it breaks a human or AI agent:** NVIDIA's current cuObject client documentation says JSON file selection uses CUOBJ_ENV_PATH_JSON and does not use CUFILE_ENV_PATH_JSON. Following this table can fail to select cuobj_ext.json for RC transport.

### RUNBOOK-07 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** 2. Install and targets
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Checks: `./tests/test_e2e.sh` on the controller (the unittest suite, including POSIX and MinIO S3 runs through `bin/aeiou`; MinIO is expected at `~/.local/aeiou-tools/minio`)
- **Why it breaks a human or AI agent:** The runbook expects a MinIO binary at a fixed path and gives no install command, checksum, or download URL. Public MinIO archive and current linux-amd64 download URLs checked during this audit returned HTTP 410.


---

## Medium Severity Findings

### RUNBOOK-03 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** 4. Schedules (session mode)
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `--nodes` | 1 with `--vnodes` | P physical client hosts that execute them; must equal the number of `HOSTS` |
- **Why it breaks a human or AI agent:** schedule.py defaults --nodes to 1 only in virtual-node mode. Without --vnodes the default is 6. The table omits that default, so an agent building a per-client schedule from this runbook will assume the wrong host count.

### RUNBOOK-04 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** 7. Troubleshooting
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `no prefill curve` / `Add prefillprofiles/...` | model/GPU/TP has no curve | add one (`prefill.py fit`) or pass `--prefill FILE` to `plan.py` |
- **Why it breaks a human or AI agent:** plan.py catches the missing-curve SystemExit and falls back to the schedule's linear prefill_tps for M1. The controller path therefore does not stop with this error. The troubleshooting row sends an operator to fix a failure the scored plan path swallows. prefillprofiles/README.md correctly describes the fallback.

### RUNBOOK-05 — Versions, SKUs & EOL
- **Severity:** `Med`
- **Section / Heading:** 1. Lab
- **Bucket:** `Versions, SKUs & EOL`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | RDMA (`s3-rdma`, NFS over RDMA) | A ConnectX-5+ function in each UVM (SR-IOV VF or passthrough), RoCEv2 to the storage RDMA interfaces |
- **Why it breaks a human or AI agent:** NVIDIA's ConnectX-5 user manual states that the ConnectX-5 product line has moved to end-of-life. The '+' still allows later adapters, but the named minimum is an EOL generation and the runbook does not say so.

### RUNBOOK-06 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** 2. Install and targets
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `nfs-rdma` | shared | files, O_DIRECT | `vers=4.2,proto=rdma,port=20049,rsize/wsize=1M,lookupcache=positive,actimeo=1` |
- **Why it breaks a human or AI agent:** The target file also mounts with hard. Omitting hard changes whether a stuck NFS server hangs or errors the client, which matters for a scored replay.


---

## Low Severity Findings (Split by Bucket)

### RUNBOOK-08 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** 1. Lab
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | Client UVMs | P x Ubuntu 24.04 LTS (`setup.sh` warns on other versions), each with a vNIC on the storage data network.
- **Why it breaks a human or AI agent:** UVM, vNIC, SR-IOV, VF, and RoCEv2 are not expanded.

---

## Appendix: Version / EOL Inventory & Link Summary

| Component | Pinned Version | Official Public EOL / Spec | Secondary Source |
| :--- | :--- | :--- | :--- |
| Ubuntu | `24.04 LTS` | standard security maintenance until 31 May 2029 (Verified) | — |
| ConnectX | `ConnectX-5+` | ConnectX-5 product line end-of-life (Verified) | — |

- **Link Audit Summary:** Internal relative links resolve.
