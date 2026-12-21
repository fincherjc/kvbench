"""Small dependency-free SVG line charts for the markdown reports."""
from __future__ import annotations

import math

COLORS = ["#2a6fdb", "#d9822b", "#2e9e6a", "#b04a9e", "#7a7a7a"]


def _ticks(lo, hi, n=5):
    if hi <= lo:
        hi = lo + 1
    step = 10 ** math.floor(math.log10((hi - lo) / n))
    for m in (1, 2, 5, 10):
        if (hi - lo) / (step * m) <= n:
            step *= m
            break
    t = math.floor(lo / step) * step
    out = []
    while True:
        out.append(round(t, 10))
        if t >= hi - step * 1e-9:
            return out
        t += step


def _fmt(v):
    if abs(v) >= 100 or v == int(v):
        return f"{v:,.0f}"
    return f"{v:.3g}"


def line_chart(series, title, xlabel, ylabel, logx=False, hline=None, w=640, h=320):
    """series: [(name, [(x, y), ...])]; hline: (y, label) reference line."""
    pts = [(x, y) for _, s in series for x, y in s if x is not None and y is not None]
    if not pts:
        return None
    fx = (lambda v: math.log10(v)) if logx else (lambda v: v)
    xs = [fx(x) for x, _ in pts]
    ys = [y for _, y in pts] + ([hline[0]] if hline else [])
    x0, x1 = min(xs), max(xs)
    if x1 == x0:
        x1 = x0 + 1
    yt = _ticks(0, max(ys) * 1.05)
    y1 = yt[-1]
    L, R, T, B = 64, 36, 40, 48
    sx = lambda v: L + (fx(v) - x0) / (x1 - x0) * (w - L - R)
    sy = lambda v: h - B - v / y1 * (h - T - B)
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="sans-serif" font-size="11">',
         f'<rect width="{w}" height="{h}" fill="white"/>',
         f'<text x="{L}" y="18" font-size="13" font-weight="bold">{title}</text>']
    for t in yt:
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{sy(t):.1f}" y2="{sy(t):.1f}" stroke="#e5e5e5"/>')
        o.append(f'<text x="{L-6}" y="{sy(t)+4:.1f}" text-anchor="end" fill="#555">{_fmt(t)}</text>')
    xv = sorted({x for x, _ in pts})
    if len(xv) > 10:
        xv = xv[::math.ceil(len(xv) / 10)]
    for x in xv:
        o.append(f'<text x="{sx(x):.1f}" y="{h-B+16}" text-anchor="middle" fill="#555">{_fmt(x)}</text>')
    o.append(f'<line x1="{L}" x2="{w-R}" y1="{h-B}" y2="{h-B}" stroke="#999"/>')
    o.append(f'<text x="{(L+w-R)/2}" y="{h-10}" text-anchor="middle" fill="#333">{xlabel}</text>')
    o.append(f'<text x="14" y="{(T+h-B)/2}" text-anchor="middle" fill="#333" '
             f'transform="rotate(-90 14 {(T+h-B)/2})">{ylabel}</text>')
    if hline:
        o.append(f'<line x1="{L}" x2="{w-R}" y1="{sy(hline[0]):.1f}" y2="{sy(hline[0]):.1f}" '
                 f'stroke="#c0392b" stroke-dasharray="5,4"/>')
        o.append(f'<text x="{w-R-4}" y="{sy(hline[0])-5:.1f}" text-anchor="end" fill="#c0392b">{hline[1]}</text>')
    for i, (name, s) in enumerate(series):
        s = sorted((x, y) for x, y in s if x is not None and y is not None)
        if not s:
            continue
        c = COLORS[i % len(COLORS)]
        o.append(f'<polyline fill="none" stroke="{c}" stroke-width="2" points="'
                 + " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in s) + '"/>')
        o += [f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="3" fill="{c}"/>' for x, y in s]
        if len(series) > 1:
            o.append(f'<rect x="{L+10+i*150}" y="{T-16}" width="10" height="3" fill="{c}"/>'
                     f'<text x="{L+24+i*150}" y="{T-10}" fill="#333">{name}</text>')
    o.append("</svg>")
    return "\n".join(o)
