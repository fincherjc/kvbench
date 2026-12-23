# Prefill curves

How long one GPU server (a TP group) takes to prefill n tokens from scratch. Used only for
gate M1 (the recompute / hydration margin). A curve must match the schedule's model, GPU and TP
exactly; there is no fallback to another TP.

Each curve records a `calibrated` flag, shown by `prefill.py list`. The flag is informational:
`plan.py` stores the curve in the plan and `score.py` computes M1 from it whatever the flag says.
Check the flag, and the curve's `note`, before relying on M1.

## Format

```
{"model": "...", "gpu": "H100", "tp": 8, "dtype": "BF16",
 "kind": "parametric", "overhead_s": a, "s_per_token": b, "s_per_token2": c,    # T(n) = a + b*n + c*n^2
 -- or --
 "kind": "points", "points": [{"context_tokens": n, "prefill_s": t}, ...],     # piecewise linear
 "source": "citation", "calibrated": true|false, "note": "..."}
```

For a turn that fetches storage tokens covering context positions [start, end), the recompute
time is `T(end) - T(start)`.

Format details are in the docstring of `prefill.py`. Commands:

```bash
python3 prefill.py list
python3 prefill.py fit measured.csv --model M --gpu G --tp N --dtype D --source "..." \
  --out prefillprofiles/X.json      # measured.csv columns: context_tokens,prefill_s; fits a + b*n + c*n^2
```

`plan.py --prefill FILE` (also `runner.py host --prefill FILE`) selects a curve file explicitly.

## Shipped curves

| File | Calibrated | tok/s at 32k | Notes |
|---|---|---|---|
| `mixtral-8x22b_H100_tp8_BF16.json` | yes | 32,768 | parametric, linear, from a batched vLLM run (8 x 8,192 tokens in 2.00 s); no long-context attention term, so it overstates GPU speed at 64k+ (conservative for storage) |
| `gpt-oss-120b_H100_tp1_MXFP4.json` | yes | 12,603 | points from measured TTFT at concurrency 1 on 1 GPU: schedules must use `--tp 1` |
| `dense-320k_H100_tp8_BF16.json` | **no** | 1,990 | llm-d inference-sim estimate, about 10x too slow, which makes storage look better than it is; replace with a measured long-context curve before scoring dense-320k |

A schedule whose model, GPU and TP have no curve falls back to a linear recompute time at the
schedule's `prefill_tps` for M1.
