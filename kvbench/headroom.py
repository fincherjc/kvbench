#!/usr/bin/env python3
"""Lightweight 1 Hz per-host client headroom sampler and gate evaluator (stdlib-only).

Samples Linux /proc/stat (CPU), /proc/net/dev (NIC throughput), and /proc/vmstat (swap)
without external dependencies or per-object CSV overhead. Evaluates anti-client-bottleneck
headroom gates so client saturation is classified as INVALID rather than penalizing storage.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

DEFAULT_HEADROOM_GATES = {
    "cpu_max_frac": 0.70,             # aggregate host CPU busy fraction (< 70%)
    "nic_max_frac": 0.80,             # NIC utilization fraction of line rate (< 80%)
    "dispatch_late_max_frac": 0.01,   # fraction of scheduled ops dispatched late (<= 1%)
    "dispatch_late_budget_ms": 50.0,  # dispatch lateness p95 budget (ms)
    "swap_pages_max": 0,              # zero swap-in/out thrash during measured window
    "buffer_exhaustion_max": 0,       # zero client buffer-pool exhaustion events
}

CPU_HIST_BINS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
NIC_HIST_BINS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    k = (len(s) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def histogram(xs: list[float], edges: list[float]) -> dict:
    counts = [0] * (len(edges) + 1)
    for v in xs:
        placed = False
        for i, e in enumerate(edges):
            if v <= e:
                counts[i] += 1
                placed = True
                break
        if not placed:
            counts[-1] += 1
    labels = [f"<={e}" for e in edges] + [f">{edges[-1]}"]
    return {"bins": labels, "counts": counts}


def _read_proc_stat() -> tuple[int, int]:
    """Return (busy_jiffies, total_jiffies) from /proc/stat."""
    try:
        with open("/proc/stat", "r") as f:
            line = f.readline().split()
        if not line or line[0] != "cpu":
            return 0, 0
        vals = [int(x) for x in line[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
        total = sum(vals)
        return total - idle, total
    except OSError:
        return 0, 0


def _read_proc_net_dev(iface: str | None = None) -> tuple[int, int]:
    """Return (rx_bytes, tx_bytes) across non-loopback interfaces (or specific iface)."""
    rx_total = 0
    tx_total = 0
    try:
        with open("/proc/net/dev", "r") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                name = name.strip()
                if iface:
                    if name != iface:
                        continue
                elif name == "lo":
                    continue
                cols = rest.split()
                if len(cols) >= 9:
                    rx_total += int(cols[0])
                    tx_total += int(cols[8])
    except OSError:
        pass
    return rx_total, tx_total


def _read_proc_vmstat_swap() -> tuple[int, int]:
    """Return (pswpin, pswpout) from /proc/vmstat."""
    swin = 0
    swout = 0
    try:
        with open("/proc/vmstat", "r") as f:
            for line in f:
                if line.startswith("pswpin "):
                    swin = int(line.split()[1])
                elif line.startswith("pswpout "):
                    swout = int(line.split()[1])
    except OSError:
        pass
    return swin, swout


def detect_nic_line_rate_gbps(iface: str | None = None) -> float | None:
    """Best-effort detection of NIC line rate in Gbps from /sys/class/net/<iface>/speed."""
    net_dir = Path("/sys/class/net")
    if not net_dir.is_dir():
        return None
    candidates = [iface] if iface else [p.name for p in sorted(net_dir.iterdir()) if p.name != "lo"]
    speeds = []
    for name in candidates:
        sp = net_dir / name / "speed"
        try:
            mbps = int(sp.read_text().strip())
            if mbps > 0:
                speeds.append(mbps / 1000.0)
        except (OSError, ValueError):
            continue
    return max(speeds) if speeds else None


class HeadroomSampler:
    """1 Hz lightweight per-host headroom sampler."""

    def __init__(
        self,
        node: int = 0,
        interval_s: float = 1.0,
        nic_iface: str | None = None,
        nic_line_rate_gbps: float | None = None,
    ):
        self.node = node
        self.interval_s = max(0.05, float(interval_s))
        self.nic_iface = nic_iface
        self.nic_line_rate_gbps = (
            float(nic_line_rate_gbps)
            if nic_line_rate_gbps is not None
            else detect_nic_line_rate_gbps(nic_iface)
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self._t1 = 0.0
        self._cpu_samples: list[float] = []
        self._nic_gbps_samples: list[float] = []
        self._nic_frac_samples: list[float] = []
        self._swap_delta_pages = 0
        self._swap_start = (0, 0)
        self._dispatch_late_frac = 0.0
        self._dispatch_late_p95_ms = 0.0
        self._buffer_exhaustion_count = 0

    def start(self) -> "HeadroomSampler":
        self._t0 = time.monotonic()
        self._swap_start = _read_proc_vmstat_swap()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=f"headroom-n{self.node}", daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        prev_busy, prev_total = _read_proc_stat()
        prev_rx, prev_tx = _read_proc_net_dev(self.nic_iface)
        prev_t = time.monotonic()
        while not self._stop.wait(self.interval_s):
            now = time.monotonic()
            dt = max(now - prev_t, 1e-6)
            busy, total = _read_proc_stat()
            rx, tx = _read_proc_net_dev(self.nic_iface)
            d_total = total - prev_total
            cpu_frac = (busy - prev_busy) / d_total if d_total > 0 else 0.0
            cpu_frac = max(0.0, min(1.0, cpu_frac))
            self._cpu_samples.append(cpu_frac)

            nic_bytes_s = max(0, (rx - prev_rx) + (tx - prev_tx)) / dt
            nic_gbps = nic_bytes_s * 8.0 / 1e9
            self._nic_gbps_samples.append(nic_gbps)
            if self.nic_line_rate_gbps and self.nic_line_rate_gbps > 0:
                self._nic_frac_samples.append(min(1.0, nic_gbps / self.nic_line_rate_gbps))

            prev_busy, prev_total = busy, total
            prev_rx, prev_tx = rx, tx
            prev_t = now

    def record_client_stats(
        self,
        dispatch_late_frac: float = 0.0,
        dispatch_late_p95_ms: float = 0.0,
        buffer_exhaustion_count: int = 0,
    ) -> None:
        self._dispatch_late_frac = float(dispatch_late_frac)
        self._dispatch_late_p95_ms = float(dispatch_late_p95_ms)
        self._buffer_exhaustion_count = int(buffer_exhaustion_count)

    def stop(self) -> dict:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(2.0, self.interval_s * 3))
        self._t1 = time.monotonic()
        sw_end = _read_proc_vmstat_swap()
        self._swap_delta_pages = max(0, (sw_end[0] - self._swap_start[0]) + (sw_end[1] - self._swap_start[1]))
        return self.summary()

    def summary(self) -> dict:
        cpu = self._cpu_samples
        nic_gbps = self._nic_gbps_samples
        nic_frac = self._nic_frac_samples
        return {
            "node": self.node,
            "interval_s": self.interval_s,
            "duration_s": round(max(0.0, self._t1 - self._t0), 3),
            "samples": len(cpu),
            "cpu_busy_frac": {
                "mean": round(sum(cpu) / len(cpu), 4) if cpu else 0.0,
                "p50": round(pct(cpu, 50), 4),
                "p95": round(pct(cpu, 95), 4),
                "p99": round(pct(cpu, 99), 4),
                "max": round(max(cpu), 4) if cpu else 0.0,
                "histogram": histogram(cpu, CPU_HIST_BINS),
            },
            "nic": {
                "iface": self.nic_iface or "all-non-lo",
                "line_rate_gbps": self.nic_line_rate_gbps,
                "gbps_p50": round(pct(nic_gbps, 50), 4),
                "gbps_p95": round(pct(nic_gbps, 95), 4),
                "gbps_max": round(max(nic_gbps), 4) if nic_gbps else 0.0,
                "util_frac_p95": round(pct(nic_frac, 95), 4) if nic_frac else 0.0,
                "util_frac_max": round(max(nic_frac), 4) if nic_frac else 0.0,
                "util_histogram": histogram(nic_frac, NIC_HIST_BINS) if nic_frac else None,
            },
            "swap_pages": self._swap_delta_pages,
            "dispatch_late_frac": round(self._dispatch_late_frac, 6),
            "dispatch_late_p95_ms": round(self._dispatch_late_p95_ms, 3),
            "buffer_exhaustion_count": self._buffer_exhaustion_count,
        }

    def save(self, out_dir: str | Path) -> Path:
        out_path = Path(out_dir) / f"headroom_node{self.node}.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(self.summary(), indent=2) + "\n")
        return out_path


def evaluate_headroom(summary: dict, gates: dict | None = None) -> dict:
    """Evaluate headroom gates on a HeadroomSampler summary dict.

    Returns {"passed": bool, "tripped": list[str], "metrics": dict, "gates": dict}.
    Any tripped gate indicates a client-side bottleneck -> INVALID run verdict.
    """
    g = {**DEFAULT_HEADROOM_GATES, **(gates or {})}
    tripped: list[str] = []

    cpu_p95 = float((summary.get("cpu_busy_frac") or {}).get("p95", 0.0))
    nic_p95 = float((summary.get("nic") or {}).get("util_frac_p95", 0.0))
    swap_pages = int(summary.get("swap_pages", 0))
    late_frac = float(summary.get("dispatch_late_frac", 0.0))
    late_p95_ms = float(summary.get("dispatch_late_p95_ms", 0.0))
    buf_exhaust = int(summary.get("buffer_exhaustion_count", 0))

    if cpu_p95 > g["cpu_max_frac"]:
        tripped.append(
            f"client CPU p95 {cpu_p95 * 100:.1f}% > {g['cpu_max_frac'] * 100:.1f}% headroom gate"
        )
    if nic_p95 > g["nic_max_frac"]:
        tripped.append(
            f"client NIC p95 {nic_p95 * 100:.1f}% > {g['nic_max_frac'] * 100:.1f}% headroom gate"
        )
    if late_frac > g["dispatch_late_max_frac"]:
        tripped.append(
            f"client dispatch lateness fraction {late_frac * 100:.2f}% > {g['dispatch_late_max_frac'] * 100:.2f}%"
        )
    if late_p95_ms > g["dispatch_late_budget_ms"]:
        tripped.append(
            f"client dispatch lateness p95 {late_p95_ms:.1f} ms > {g['dispatch_late_budget_ms']:.1f} ms budget"
        )
    if swap_pages > g["swap_pages_max"]:
        tripped.append(
            f"client swap thrash {swap_pages} pages > {g['swap_pages_max']} gate"
        )
    if buf_exhaust > g["buffer_exhaustion_max"]:
        tripped.append(
            f"client buffer-pool exhaustion {buf_exhaust} > {g['buffer_exhaustion_max']} gate"
        )

    return {
        "passed": len(tripped) == 0,
        "tripped": tripped,
        "metrics": {
            "cpu_p95_frac": cpu_p95,
            "nic_p95_frac": nic_p95,
            "swap_pages": swap_pages,
            "dispatch_late_frac": late_frac,
            "dispatch_late_p95_ms": late_p95_ms,
            "buffer_exhaustion_count": buf_exhaust,
        },
        "gates": g,
    }


# ---------------------------------------------------------------- clock offset (cross-host skew)
DEFAULT_MAX_CLOCK_SKEW_MS = 50.0


def parse_chrony_tracking(text: str) -> float | None:
    """Offset of the system clock from NTP time, in ms (positive = system clock ahead), from
    `chronyc tracking` output ("System time : 0.000012345 seconds slow of NTP time")."""
    import re
    m = re.search(r"System time\s*:\s*([0-9.eE+-]+)\s+seconds\s+(slow|fast)", text)
    if not m:
        return None
    v = float(m.group(1)) * 1000.0
    return -v if m.group(2) == "slow" else v


def parse_timesync_status(text: str) -> float | None:
    """Offset in ms from `timedatectl timesync-status` ("Offset: +1.234ms", "-12us", "+0.5s")."""
    import re
    m = re.search(r"^\s*Offset\s*:\s*([+-]?[0-9.]+)\s*(ns|us|ms|s)\s*$", text, re.M)
    if not m:
        return None
    return float(m.group(1)) * {"ns": 1e-6, "us": 1e-3, "ms": 1.0, "s": 1e3}[m.group(2)]


def max_clock_skew_ms(override: float | None = None) -> float:
    if override is not None:
        return float(override)
    try:
        return float(os.environ.get("KVBENCH_MAX_CLOCK_SKEW_MS", DEFAULT_MAX_CLOCK_SKEW_MS))
    except ValueError:
        return DEFAULT_MAX_CLOCK_SKEW_MS


def sample_clock_offset(max_skew_ms: float | None = None, timeout_s: float = 5.0) -> dict:
    """Lightweight clock-offset sample for the cross-host skew check. Tries `chronyc tracking`, then
    `timedatectl timesync-status`. Never raises: when neither tool is installed or working (or the
    host is not NTP-synchronised) the result has status "unavailable" and offset_ms None."""
    limit = max_clock_skew_ms(max_skew_ms)
    out = {"status": "unavailable", "source": None, "offset_ms": None, "max_skew_ms": limit, "exceeded": False}
    tried = []
    for tool, args, parse in (("chronyc", ["chronyc", "tracking"], parse_chrony_tracking),
                              ("timedatectl", ["timedatectl", "timesync-status"], parse_timesync_status)):
        if not shutil.which(tool):
            continue
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=timeout_s)
        except (OSError, subprocess.SubprocessError) as e:
            tried.append(f"{tool}: {e.__class__.__name__}")
            continue
        off = parse(r.stdout) if r.returncode == 0 else None
        if off is None:
            tried.append(f"{tool}: no offset (rc {r.returncode})")
            continue
        out.update(status="ok", source=tool, offset_ms=round(off, 4), exceeded=abs(off) > limit)
        return out
    out["detail"] = "; ".join(tried) or "no chronyc or timedatectl"
    return out
