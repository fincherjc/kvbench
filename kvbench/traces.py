#!/usr/bin/env python3
"""Normalized inference traces: read any supported trace format, write one canonical form.

  traces.py convert --trace T [--trace-format auto|aiperf|mooncake|azure|sharegpt|agentx|prompt-trace]
                    --out canonical.jsonl [--block-tokens 512] [--chars-per-token 4.0]
  traces.py detect  --trace T

Canonical form: aeiou's common prompt trace v1 (JSON Lines), extended for exact KV replay.

  header   {"aeiou_prompt_trace": 1, "source": {...}, "block_tokens": N, "blocks": "session"|"trace",
            "clock": "session"|"trace", "kvbench": {...}}
  request  {"session", "node", "parent", "start_s", "service_s", "in_tokens", "out_tokens", "model",
            "blocks", "kvbench": {"turn", "new_blocks", "input_length", "output_length",
                                  "delay_ms" | "timestamp_s"}}

'blocks' holds the prompt's block ids, as prompt trace v1 defines them: two prompts share their
leading blocks as far as their ids agree. 'kvbench.new_blocks' holds the block ids a turn adds to
its session's context, which is what kvbench's schedule.py replays (its 'hash_ids').

Sources without block ids (Azure CSV, ShareGPT) get synthetic ids. Azure records no prefix
identity, so every request gets its own blocks. ShareGPT block j is a hash of the conversation
text up to block j, so identical leading text gives identical leading ids. ShareGPT records no
timing: sessions start at 0 and turns are spaced by schedule.py's prefill/decode model.

schedule.py turn rows come from 'schedule_sessions': sessions grouped in file order, which is
exactly what schedule.read_sessions returns for an AIPerf/Mooncake trace.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import gzip
import hashlib
import json
import os

FORMATS = ("auto", "aiperf", "mooncake", "azure", "sharegpt", "agentx", "prompt-trace")
DEFAULT_BLOCK_TOKENS = 512
VERSION = 1


class TraceError(SystemExit):
    pass


def _open(path):
    return gzip.open(path, "rt") if str(path).endswith(".gz") else open(path, "rt")


def _lines(path):
    with _open(path) as f:
        for line in f:
            if line.strip():
                yield line


def _block_id(*parts) -> int:
    """Deterministic non-negative 60-bit block id."""
    h = hashlib.blake2b(repr(parts).encode(), digest_size=8).digest()
    return int.from_bytes(h, "little") & ((1 << 60) - 1)


def _nblocks(tokens, block_tokens) -> int:
    return -(-int(tokens) // block_tokens) if tokens else 0


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def header(source, block_tokens, blocks="session", clock="trace", kvbench=None):
    h = {"aeiou_prompt_trace": VERSION, "source": source, "block_tokens": block_tokens,
         "blocks": blocks, "clock": clock}
    if kvbench is not None:
        h["kvbench"] = kvbench
    return h


def _request(session, node, parent, start_s, service_s, in_tokens, out_tokens, model, blocks,
             turn, new_blocks, input_length, output_length, delay_ms=None, timestamp_s=None):
    kv = {"turn": turn, "new_blocks": None if new_blocks is None else list(new_blocks),
          "input_length": int(input_length or 0), "output_length": int(output_length or 0)}
    if delay_ms is not None:
        kv["delay_ms"] = delay_ms
    if timestamp_s is not None:
        kv["timestamp_s"] = timestamp_s
    return {"session": session, "node": node, "parent": parent, "start_s": start_s,
            "service_s": service_s, "in_tokens": in_tokens, "out_tokens": out_tokens,
            "model": model, "blocks": list(blocks), "kvbench": kv}


# ---------------------------------------------------------------- detection

def detect_format(path) -> str:
    if str(path).lower().removesuffix(".gz").endswith(".csv"):
        return "azure"
    with _open(path) as f:
        text = f.read(1 << 16)
    stripped = text.lstrip()
    if not stripped:
        raise TraceError(f"{path}: empty trace")
    if stripped[0] == "[":
        return "sharegpt"
    first = json.loads(stripped.splitlines()[0])
    if "aeiou_prompt_trace" in first:
        return "prompt-trace"
    if "requests" in first and ("block_size" in first or "hash_id_scope" in first):
        return "agentx"
    if "session_id" in first and "hash_ids" in first:
        return "aiperf"
    if "conversations" in first:
        return "sharegpt"
    raise TraceError(f"{path}: cannot detect the trace format; pass --trace-format")


# ---------------------------------------------------------------- adapters

def read_aiperf(path, block_tokens=DEFAULT_BLOCK_TOKENS):
    """AIPerf / Mooncake JSONL: hash_ids are the blocks a turn adds; context accumulates."""
    sessions = collections.OrderedDict()
    for line in _lines(path):
        r = json.loads(line)
        sessions.setdefault(r["session_id"], []).append(r)
    out = []
    for sid, rows in sessions.items():
        ctx = []
        for i, r in enumerate(rows):
            kv = {"timestamp_s": float(r.get("timestamp", 0.0))} if i == 0 \
                else {"delay_ms": float(r.get("delay", 0.0))}
            new = list(r["hash_ids"])
            ctx = ctx + new
            out.append(_request(sid, 0, None, kv.get("timestamp_s"), None, len(ctx) * block_tokens,
                                r["output_length"], r.get("model"), ctx, i, new, r["input_length"],
                                r["output_length"], **kv))
    h = header({"file": os.path.basename(path), "format": "aiperf", "reader": "kvbench/traces.py"},
               block_tokens, "session", "trace",
               {"turn_blocks": "new_blocks are the recorded hash_ids (deltas); blocks is the accumulated context",
                "timing": "turn 0 timestamp_s, later turns delay_ms, as recorded"})
    return h, out


def read_azure(path, block_tokens=DEFAULT_BLOCK_TOKENS):
    """Azure LLM Inference CSV: TIMESTAMP, ContextTokens, GeneratedTokens; one request per session."""
    rows = []
    with _open(path) as f:
        for i, r in enumerate(csv.DictReader(f)):
            raw = r["TIMESTAMP"].strip()
            t = dt.datetime.fromisoformat(raw[:26] if "+" not in raw and not raw.endswith("Z") else raw.replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=dt.timezone.utc)
            rows.append((t.timestamp(), i, int(float(r["ContextTokens"])), int(float(r["GeneratedTokens"]))))
    if not rows:
        raise TraceError(f"{path}: no rows")
    rows.sort()
    t0 = rows[0][0]
    out = []
    for ts, i, ctx, gen in rows:
        blocks = [_block_id("azure", i, j) for j in range(_nblocks(ctx, block_tokens))]
        out.append(_request(f"azure-{i}", 0, None, ts - t0, None, ctx, gen, None, blocks, 0, blocks,
                            ctx, gen, timestamp_s=ts - t0))
    h = header({"file": os.path.basename(path), "format": "azure", "reader": "kvbench/traces.py"},
               block_tokens, "session", "trace",
               {"turn_blocks": "synthetic: the source records no prefix identity, so no prefix is shared",
                "timing": "TIMESTAMP relative to the first request"})
    return h, out


def _sharegpt_convs(path):
    with _open(path) as f:
        text = f.read()
    data = json.loads(text) if text.lstrip().startswith("[") else \
        [json.loads(l) for l in text.splitlines() if l.strip()]
    for i, c in enumerate(data):
        yield str(c.get("id", i)), c.get("conversations", [])


HUMAN = ("human", "user")
BOT = ("gpt", "assistant", "chatgpt", "bard", "bing", "model")


def read_sharegpt(path, block_tokens=DEFAULT_BLOCK_TOKENS, chars_per_token=4.0):
    out = []
    step = max(1, round(block_tokens * chars_per_token))
    for cid, conv in _sharegpt_convs(path):
        turns, pending = [], None
        for m in conv:
            role, val = m.get("from"), m.get("value", "") or ""
            if role in HUMAN:
                if pending is not None:
                    turns.append((pending, ""))
                pending = val
            elif role in BOT and pending is not None:
                turns.append((pending, val))
                pending = None
        if pending is not None:
            turns.append((pending, ""))
        history, prev = [], []
        for i, (q, a) in enumerate(turns):
            history.append(("human", q))
            in_tok = max(1, round(sum(len(v) for _, v in history) / chars_per_token))
            out_tok = round(len(a) / chars_per_token)
            text = "\n".join(f"{r}:{v}" for r, v in history)
            # complete blocks only: a partial tail block would change its id when the next turn
            # fills it, which would break prefix identity
            n = int(in_tok) // block_tokens
            blocks = [_block_id("sharegpt", text[: (j + 1) * step], j) for j in range(n)]
            if n == 0:
                blocks = [_block_id("sharegpt", text, 0)]
            new = blocks if i == 0 else (blocks[len(prev):] if blocks[:len(prev)] == prev else blocks)
            out.append(_request(cid, 0, None, 0.0 if i == 0 else None, None, in_tok, out_tok, None,
                                blocks, i, new, in_tok, out_tok,
                                **({"timestamp_s": 0.0} if i == 0 else {"delay_ms": 0.0})))
            prev = blocks
            history.append(("gpt", a))
    h = header({"file": os.path.basename(path), "format": "sharegpt", "reader": "kvbench/traces.py"},
               block_tokens, "session", "session",
               {"turn_blocks": "synthetic from conversation text (prefix-chained ids)",
                "tokens": f"estimated as characters / {chars_per_token}",
                "timing": "none in source: sessions start at 0, turn spacing from the prefill/decode model"})
    return h, out


def _agentx_requests(items, node=0, parent=None, count=None):
    """Same walk as aeiou kit/read_agentx.py: main agent 0, each sub-agent numbered in the order met."""
    count = [0] if count is None else count
    for r in items:
        if r.get("type") == "subagent":
            count[0] += 1
            yield from _agentx_requests(r["requests"], count[0], node, count)
        else:
            yield node, parent, r


def read_agentx(path, block_tokens=None):
    out, bt, scope = [], block_tokens, None
    for i, line in enumerate(_lines(path)):
        s = json.loads(line)
        bt = bt or s.get("block_size") or DEFAULT_BLOCK_TOKENS
        sc = {"local": "session", "global": "trace"}.get(s.get("hash_id_scope"), "session")
        if scope is None:
            scope = sc
        elif sc != scope:
            raise TraceError(f"{path}: session {s.get('id', i)}: block scope differs from the first session's")
        sid = str(s.get("id", i))
        reqs = sorted(_agentx_requests(s.get("requests", [])), key=lambda x: x[2]["t"])
        prev_end, turn_of = {}, collections.Counter()
        for node, parent, r in reqs:
            blocks = list(r.get("hash_ids") or [])
            k = turn_of[node]
            turn_of[node] += 1
            start = float(r["t"])
            if k == 0:
                kv = {"timestamp_s": start}
            else:
                pe = prev_end.get(node)
                kv = {"delay_ms": max(0.0, (start - pe) * 1000) if pe is not None else 0.0}
            svc = r.get("api_time")
            prev_end[node] = start + float(svc) if svc is not None else None
            ssid = sid if node == 0 or sid.endswith(f"/a{node}") else f"{sid}/a{node}"
            out.append(_request(ssid, node, parent, start, svc, r.get("in"), r.get("out"), r.get("model"),
                                blocks, k, blocks, r.get("in") or len(blocks) * bt, r.get("out") or 0, **kv))
    h = header({"file": os.path.basename(path), "format": "agentx", "reader": "kvbench/traces.py"},
               bt or DEFAULT_BLOCK_TOKENS, scope or "session", "session",
               {"turn_blocks": "hash_ids as recorded (full prompt blocks); new_blocks derived",
                "timing": "t; delay = t - (previous t + api_time) of the same agent"})
    _delta_full_prompts(out)
    return h, out


def read_prompt_trace(path, block_tokens=None):
    lines = list(_lines(path))
    if not lines:
        raise TraceError(f"{path}: empty prompt trace")
    h = json.loads(lines[0])
    if "aeiou_prompt_trace" not in h:
        raise TraceError(f"{path}: not a common prompt trace (no aeiou_prompt_trace header)")
    bt = h.get("block_tokens") or block_tokens or DEFAULT_BLOCK_TOKENS
    groups = collections.OrderedDict()
    for line in lines[1:]:
        r = json.loads(line)
        groups.setdefault((str(r["session"]), r.get("node") or 0), []).append(r)
    out, derived = [], False
    for (sid, node), rows in groups.items():
        if all(r.get("start_s") is not None for r in rows):
            rows = sorted(rows, key=lambda r: r["start_s"])
        prev_end = None
        for k, r in enumerate(rows):
            blocks = list(r.get("blocks") or [])
            start, svc = r.get("start_s"), r.get("service_s")
            kvb = r.get("kvbench")
            if kvb is not None and "new_blocks" in kvb:
                kv = {k2: kvb[k2] for k2 in ("delay_ms", "timestamp_s") if k2 in kvb}
                new = kvb["new_blocks"]
            else:
                derived = True
                kv = {"timestamp_s": float(start or 0.0)} if k == 0 else \
                     {"delay_ms": max(0.0, (start - prev_end) * 1000)
                      if start is not None and prev_end is not None else 0.0}
                new = blocks
            prev_end = start + svc if start is not None and svc is not None else None
            ssid = sid if node == 0 or sid.endswith(f"/a{node}") else f"{sid}/a{node}"
            out.append(_request(ssid, node, r.get("parent"), start, svc, r.get("in_tokens"), r.get("out_tokens"),
                                r.get("model"), blocks, k, new,
                                (kvb or {}).get("input_length", r.get("in_tokens") or len(blocks) * bt),
                                (kvb or {}).get("output_length", r.get("out_tokens") or 0), **kv))
    if derived:
        _delta_full_prompts(out)
    return dict(h), out


def _delta_full_prompts(reqs):
    """blocks are whole prompts: new_blocks = the blocks after the leading blocks shared with the
    previous prompt of the same session. A prompt that is a prefix of the previous one adds nothing."""
    prev = {}
    for r in reqs:
        sid, b = r["session"], r["blocks"]
        if sid in prev:
            p = prev[sid]
            n = 0
            while n < min(len(p), len(b)) and p[n] == b[n]:
                n += 1
            r["kvbench"]["new_blocks"] = b[n:] if (n == len(p) or n < len(b)) else []
        else:
            r["kvbench"]["new_blocks"] = list(b)
        prev[sid] = b


READERS = {"aiperf": read_aiperf, "mooncake": read_aiperf, "azure": read_azure, "sharegpt": read_sharegpt,
           "agentx": read_agentx, "prompt-trace": read_prompt_trace}


def load(path, fmt="auto", block_tokens=None, chars_per_token=4.0):
    fmt = fmt or "auto"
    if fmt not in FORMATS:
        raise TraceError(f"unknown trace format {fmt!r}; choose from {', '.join(FORMATS)}")
    if fmt == "auto":
        fmt = detect_format(path)
    kw = {"chars_per_token": chars_per_token} if fmt == "sharegpt" else {}
    if block_tokens:
        kw["block_tokens"] = block_tokens
    h, reqs = READERS[fmt](path, **kw)
    return fmt, h, reqs


def schedule_sessions(path, fmt="auto", block_tokens=None, chars_per_token=4.0):
    """OrderedDict sid -> schedule.py turn rows. For AIPerf/Mooncake this equals schedule.read_sessions."""
    fmt, h, reqs = load(path, fmt, block_tokens, chars_per_token)
    sessions = collections.OrderedDict()
    for r in reqs:
        kv = r["kvbench"]
        row = {"session_id": r["session"], "input_length": kv["input_length"],
               "output_length": kv["output_length"], "hash_ids": list(kv["new_blocks"] or [])}
        if kv["turn"] == 0 and "timestamp_s" in kv:
            row["timestamp"] = kv["timestamp_s"]
        if "delay_ms" in kv:
            row["delay"] = kv["delay_ms"]
        sessions.setdefault(r["session"], []).append(row)
    return fmt, h, sessions


def write_canonical(path, h, reqs):
    with open(path, "w") as o:
        o.write(json.dumps(h) + "\n")
        for r in reqs:
            o.write(json.dumps(r, separators=(",", ":")) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert", help="any supported trace -> canonical prompt-trace v1 JSONL")
    d = sub.add_parser("detect", help="print the detected format")
    for p in (c, d):
        p.add_argument("--trace", required=True)
    c.add_argument("--trace-format", choices=FORMATS, default="auto")
    c.add_argument("--block-tokens", type=int, default=None)
    c.add_argument("--chars-per-token", type=float, default=4.0)
    c.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "detect":
        print(detect_format(a.trace))
        return
    fmt, h, reqs = load(a.trace, a.trace_format, a.block_tokens, a.chars_per_token)
    h = dict(h)
    h["kvbench"] = dict(h.get("kvbench") or {}, input_sha256=sha256_file(a.trace), format=fmt)
    write_canonical(a.out, h, reqs)
    print(f"{fmt}: {len({r['session'] for r in reqs})} sessions, {len(reqs)} requests -> {a.out}")


if __name__ == "__main__":
    main()
