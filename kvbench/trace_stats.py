#!/usr/bin/env python3
"""Compare input-length and arrival statistics of an AIPerf trace with an Azure LLM trace.

  trace_stats.py dataset.jsonl                       # AIPerf agentic-code output
  trace_stats.py AzureLLMInferenceTrace_conv.csv     # Azure public dataset (TIMESTAMP,ContextTokens,GeneratedTokens)

Use it to check that the synthetic trace's context-length mix is in the same range as
production, before trusting hit rates or object counts from tiersim.py.
"""
import csv, datetime as dt, json, sys


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p / 100))]


def main(path):
    isl, osl, ts = [], [], []
    if path.endswith(".csv"):
        for r in csv.DictReader(open(path)):
            isl.append(int(r["ContextTokens"])); osl.append(int(r["GeneratedTokens"]))
            t = r["TIMESTAMP"].strip()
            ts.append(dt.datetime.fromisoformat(t[:26]).timestamp())
    else:
        ctx = {}
        for l in open(path):
            r = json.loads(l)
            c = ctx.get(r["session_id"], 0) + r["input_length"]  # full context, not just the new turn
            ctx[r["session_id"]] = c + r["output_length"]
            isl.append(c); osl.append(r["output_length"])
    print(f"requests {len(isl)}")
    for name, xs in (("context tokens", isl), ("output tokens", osl)):
        print(f"{name:15} p10 {pct(xs,10):>8} p50 {pct(xs,50):>8} p90 {pct(xs,90):>8} p99 {pct(xs,99):>8} max {max(xs):>8}")
    if ts:
        span = max(ts) - min(ts)
        print(f"arrival rate    {len(ts)/span:.2f} req/s over {span/3600:.2f} h; "
              f"{sum(isl)/span:,.0f} input tokens/s")


if __name__ == "__main__":
    main(sys.argv[1])
