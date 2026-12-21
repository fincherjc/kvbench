#!/usr/bin/env python3
"""Prefill (recompute) curves: how long one GPU node (a TP group) takes to prefill n tokens.

This is the only GPU number in the study. Curves live in prefillprofiles/*.json:

  {"model": "...", "gpu": "H100", "tp": 8, "dtype": "BF16",
   "kind": "parametric", "overhead_s": a, "s_per_token": b, "s_per_token2": c,   # T(n)=a+b*n+c*n^2
   -- or --
   "kind": "points", "points": [{"context_tokens": n, "prefill_s": t}, ...],    # piecewise linear
   "source": "citation", "calibrated": true|false, "note": "..."}

A curve must match the schedule's model, GPU and TP exactly; there is no fallback to another TP.
`calibrated: false` keeps the storage-vs-recompute metric unscored.

  prefill.py list
  prefill.py fit measured.csv --model M --gpu G --tp N --dtype D --source "..." --out prefillprofiles/X.json
     (measured.csv columns: context_tokens,prefill_s; fits a + b*n + c*n^2)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from dataclasses import dataclass, field

from models import normalize_gpu

PROFILES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prefillprofiles")


@dataclass
class Curve:
    model: str
    gpu: str
    tp: int | None
    dtype: str | None
    kind: str
    calibrated: bool
    source: str
    note: str = ""
    path: str = ""
    a: float = 0.0
    b: float = 0.0
    c: float = 0.0
    points: list = field(default_factory=list)

    def T(self, n: float) -> float:
        """Seconds to prefill n tokens from scratch."""
        n = max(0.0, float(n))
        if self.kind == "parametric":
            return self.a + self.b * n + self.c * n * n if n > 0 else 0.0
        p = self.points
        for (x0, y0), (x1, y1) in zip(p, p[1:]):
            if n <= x1:
                return y0 + (y1 - y0) * (n - x0) / (x1 - x0)
        (x0, y0), (x1, y1) = p[-2], p[-1]
        return y1 + (y1 - y0) * (n - x1) / (x1 - x0)

    def recompute_s(self, start: float, end: float) -> float:
        """GPU time to prefill tokens [start, end) given [0, start) is already cached."""
        return max(self.T(end) - self.T(start), 0.0)

    def info(self) -> dict:
        return {"model": self.model, "gpu": self.gpu, "tp": self.tp, "dtype": self.dtype,
                "kind": self.kind, "calibrated": self.calibrated, "source": self.source,
                "note": self.note, "path": os.path.basename(self.path),
                "tok_s_at_32k": round(32768 / self.T(32768), 1) if self.T(32768) > 0 else None}


def load(path: str) -> Curve:
    with open(path) as fh:
        d = json.load(fh)
    kind = d.get("kind", "parametric")
    cv = Curve(model=d["model"], gpu=normalize_gpu(d["gpu"]), tp=d.get("tp"), dtype=d.get("dtype"),
               kind=kind, calibrated=bool(d.get("calibrated", False)), source=d.get("source", ""),
               note=d.get("note", ""), path=path)
    if kind == "parametric":
        cv.a, cv.b, cv.c = (float(d.get(k) or 0) for k in ("overhead_s", "s_per_token", "s_per_token2"))
    else:
        pts = sorted((float(p["context_tokens"]), float(p["prefill_s"])) for p in d["points"])
        if len(pts) < 2:
            raise SystemExit(f"{path}: points curve needs >= 2 points")
        cv.points = [(0.0, 0.0)] + pts
    return cv


def all_curves(directory: str = PROFILES_DIR) -> list[Curve]:
    return [load(os.path.join(directory, f)) for f in sorted(os.listdir(directory)) if f.endswith(".json")]


def resolve(model: str, gpu: str, tp: int, dtype: str | None = None, path: str | None = None) -> Curve:
    """Exact (model, gpu, tp[, dtype]) match, or a specific file via path."""
    if path:
        cv = load(path)
    else:
        g = normalize_gpu(gpu)
        hits = [c for c in all_curves() if c.model == model and c.gpu == g and (c.tp in (None, tp))
                and (dtype is None or c.dtype is None or c.dtype.upper() == dtype.upper())]
        if not hits:
            have = [f"{c.gpu}/TP{c.tp}/{c.dtype}" for c in all_curves() if c.model == model]
            raise SystemExit(f"no prefill curve for {model} on {g} TP{tp}"
                             f"{' ' + dtype if dtype else ''}; available: {have or 'none'}. "
                             f"Add prefillprofiles/{model}_{g}_tp{tp}_<dtype>.json")
        if len(hits) > 1:
            raise SystemExit(f"several prefill curves match {model}/{g}/TP{tp}: "
                             f"{[os.path.basename(c.path) for c in hits]}; pass --prefill-dtype or --prefill")
        cv = hits[0]
    if cv.model != model or (cv.tp not in (None, tp)):
        raise SystemExit(f"prefill curve {os.path.basename(cv.path)} is {cv.model}/TP{cv.tp}; "
                         f"schedule is {model}/TP{tp}")
    return cv


def fit(points):
    """Least squares T = a + b n + c n^2 (c clamped >= 0)."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    # normal equations for [1, n, n^2]
    cols = [[1.0] * len(xs), xs, [x * x for x in xs]]
    A = [[sum(ci * cj for ci, cj in zip(cols[i], cols[j])) for j in range(3)] for i in range(3)]
    y = [sum(ci * yi for ci, yi in zip(cols[i], ys)) for i in range(3)]
    try:
        sol = _solve(A, y)
    except ZeroDivisionError:
        sol = None
    if sol is None or sol[2] < 0 or len(points) < 3:
        n = len(xs)
        sx, sy = sum(xs), sum(ys)
        sxx = sum(x * x for x in xs)
        sxy = sum(x * yy for x, yy in zip(xs, ys))
        b = (n * sxy - sx * sy) / (n * sxx - sx * sx)
        sol = [(sy - b * sx) / n, b, 0.0]
    return [max(0.0, sol[0]), sol[1], sol[2]]


def _solve(A, y):
    m = [row[:] + [v] for row, v in zip(A, y)]
    for i in range(3):
        p = max(range(i, 3), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(3):
            if r != i:
                f = m[r][i] / m[i][i]
                m[r] = [a - f * b for a, b in zip(m[r], m[i])]
    return [m[i][3] / m[i][i] for i in range(3)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    f = sub.add_parser("fit")
    f.add_argument("csv")
    for k in ("--model", "--gpu", "--dtype", "--source", "--out"):
        f.add_argument(k, required=True)
    f.add_argument("--tp", type=int, required=True)
    a = ap.parse_args()
    if a.cmd == "list":
        print(f"{'file':42} {'TP':>3} {'calibrated':>10} {'tok/s@32k':>10}")
        for c in all_curves():
            i = c.info()
            print(f"{i['path']:42} {str(c.tp):>3} {str(c.calibrated):>10} {str(i['tok_s_at_32k']):>10}")
        return
    with open(a.csv) as fh:
        pts = sorted((float(r["context_tokens"]), float(r["prefill_s"])) for r in csv.DictReader(fh))
    ca, cb, cc = fit(pts)
    out = {"model": a.model, "gpu": normalize_gpu(a.gpu), "tp": a.tp, "dtype": a.dtype, "kind": "parametric",
           "overhead_s": ca, "s_per_token": cb, "s_per_token2": cc, "source": a.source, "calibrated": True,
           "note": f"fit of {len(pts)} measured points: " + ", ".join(f"{int(x)}:{y:g}s" for x, y in pts)}
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=2)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
