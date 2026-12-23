# kit-readme Audit Findings — kvbench runnable kit README

- **Canonical URL:** `https://github.com/fincherjc/kvbench/blob/main/kvbench/README.md`
- **Full-Page HTML URL:** `https://raw.githubusercontent.com/fincherjc/kvbench/main/kvbench/README.md`
- **Live HTML Date:** `not shown on GitHub blob; main HEAD commit 2026-12-22 22:19 ET`
- **Version History Latest:** `none published`
- **DOM Stats:** headings: `8`, tables: `4`, figures: `1`

---

## High Severity Findings

### KIT-01 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** Quick start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > cp cluster.env.example cluster.env && vi cluster.env
  > ./deploy.sh && ./deploy.sh --rdma          # --rdma only for S3-over-RDMA lab hosts
  > ./curves.sh s3-rdma s3r                    # storage curve (aeiou ceiling probes)
- **Why it breaks a human or AI agent:** This quick start assumes the reader is already inside kvbench/ with cluster.env.example, a built aeiou, and an RDMA-capable lab. It does not mention cloning, building aeiou, or that the example cluster.env defaults SHARED_TARGET to s3-rdma. curves.sh s3-rdma will not run on a plain checkout.

### KIT-02 — Prerequisites & Missing Steps
- **Severity:** `High`
- **Section / Heading:** Quick start
- **Bucket:** `Prerequisites & Missing Steps`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Self-test on one machine: `./tests/test_e2e.sh`
- **Why it breaks a human or AI agent:** test_e2e.sh requires bin/aeiou and MinIO at ~/.local/aeiou-tools/minio. This README's self-test line mentions neither, so the one-machine path fails for an external reader.


---

## Medium Severity Findings

### KIT-03 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Environment variables
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Verified`
- **Verbatim Quote:**
  > | `AEIOU_BIN` | `../bin/aeiou` | aeiou binary |
- **Why it breaks a human or AI agent:** runner.py resolves the default binary as the parent of the kvbench directory plus bin/aeiou. That matches a repository checkout. After deploy.sh installs the kit at /opt/kvbench, the same default becomes /opt/bin/aeiou, which deploy does not create.

### KIT-04 — Accuracy & Contradictions
- **Severity:** `Med`
- **Section / Heading:** Pipeline
- **Bucket:** `Accuracy & Contradictions`
- **Status:** `Unverified`
- **Verbatim Quote:**
  > -> analyze.py / score.py / report.py (M1-M5, INVALID vs FAIL, MLPerf-compatible headline metrics)
- **Why it breaks a human or AI agent:** The MLPerf-compatible label is not defined here, and ARCHITECTURE_V4.md says the tool has no MLPerf Storage dependency. The compatibility claim is unverified.


---

## Low Severity Findings (Split by Bucket)

### KIT-06 — Copyediting & Structural Hygiene
- **Severity:** `Low`
- **Section / Heading:** Quick start
- **Bucket:** `Copyediting & Structural Hygiene`
- **Status:** `Verified`
- **Verbatim Quote:**
  > BUILD="--trace T.jsonl --model mixtral-8x22b --gpu H100 --tp 8 --vnodes 8 --nodes $P --duration-s 3600 \
- **Why it breaks a human or AI agent:** The placeholder trace name T.jsonl differs from README.md traces/trace.jsonl and DEPLOY.md traces/agentic_lab_2000s.jsonl. None of the three documents says these are the same kind of input or where any of them comes from.

### KIT-05 — Undefined Acronyms & Terminology
- **Severity:** `Low`
- **Section / Heading:** Opening
- **Bucket:** `Undefined Acronyms & Terminology`
- **Status:** `Verified`
- **Verbatim Quote:**
  > Benchmarks storage as a KV-cache tier for LLM inference, without GPUs.
- **Why it breaks a human or AI agent:** KV, LLM, RDMA, and NVMe are not expanded.

---

## Appendix: Version / EOL Inventory & Link Summary

- **Link Audit Summary:** Internal relative links resolve.
