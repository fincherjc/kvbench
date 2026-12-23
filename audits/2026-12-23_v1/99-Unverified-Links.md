# Unverified Links Inventory

Links listed below were detected in the document DOM but intentionally skipped during live HTTP navigation to preserve speed and token budget.

| Doc ID | Section | Link Text | Exact `href` | Reason Skipped |
| :--- | :--- | :--- | :--- | :--- |
| `gpu-profiles` | GPU table | Dell XE9680 32 DIMMs | `Dell XE9680 (no URL in document)` | OEM server claim has no href; public Dell datasheet was not fetched in this pass. |
| `gpu-profiles` | GPU table | Lenovo SR685a V3 / Supermicro AS-8125GS-TNMR2 24 DIMMs | `Lenovo SR685a V3; Supermicro AS-8125GS-TNMR2 (no URL in document)` | OEM DIMM-count claims have no href and were not checked against vendor pages. |
| `gpu-profiles` | GPU table | Supermicro AS-8126GS-TNMR 24 DIMMs up to 6 TB | `Supermicro AS-8126GS-TNMR (no URL in document)` | OEM capacity claim has no href and was not checked against a vendor page. |
| `gpu-profiles` | GPU table | HPE ProLiant Compute XD685 24 DIMMs up to 3 TB | `HPE ProLiant Compute XD685 (no URL in document)` | OEM capacity claim has no href and was not checked against a vendor page. |
| `prefill-profiles` | Shipped curves (citations live in JSON, not this markdown) | vLLM PR 9384 comment | `https://github.com/vllm-project/vllm/pull/9384#issuecomment-2421448973` | The comment anchor was fetched via the PR page, which contained the 2.00 s table; the exact comment-id URL was not separately resolved after the GitHub API returned 404. |
