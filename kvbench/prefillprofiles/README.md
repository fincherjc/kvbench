# Prefill curves

How long one GPU server (a TP group) takes to prefill n tokens from scratch. Used only for
gate M1. A curve must match the schedule's model, GPU and TP; `calibrated: false` leaves M1
unscored. Format and fitting: see the docstring of `prefill.py` (`prefill.py list`, `prefill.py fit`).

| File | Calibrated | Notes |
|---|---|---|
| mixtral-8x22b_H100_tp8_BF16.json | yes | 32,768 tok/s from a batched vLLM run; linear |
| gpt-oss-120b_H100_tp1_MXFP4.json | yes | measured TTFT, 1 GPU: schedules must use `--tp 1` |
| dense-320k_H100_tp8_BF16.json | **no** | llm-d estimate, ~10x too slow; replace with a measured curve |
