#!/usr/bin/env python3
"""MLCommons hardening (bucket 1): audit hashes, cross-rank checks, clock-skew sampling,
opt-in --store-lanes / --dir-sharding, uncached NFS targets, working-set stats, integer compute.ns."""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
KV = HERE.parent
sys.path.insert(0, str(KV))

import headroom  # noqa: E402
import plan  # noqa: E402
import report  # noqa: E402
import schedule  # noqa: E402
import score  # noqa: E402
import targets  # noqa: E402

MINI = HERE / "mini_trace.jsonl.gz"
AEIOU = KV.parent / "bin" / "aeiou"
SCHED_ARGS = ["--model", "tiny-test", "--gpu", "H100", "--tp", "2", "--prefill-tps", "200000", "--decode-tps", "2000",
              "--preset", "write-through", "--tiers", "both", "--hbm-kv-gib", "0.005", "--dram-kv-gib", "0.001",
              "--shared-cap-gib", "100", "--local-cap-gib", "100", "--seed", "42"]


def build(out: Path, *extra: str, nodes: int = 2) -> dict:
    argv = [sys.executable, str(KV / "schedule.py"), "build", "--trace", str(MINI), "--out", str(out),
            *SCHED_ARGS, "--nodes", str(nodes), "--vnodes", str(max(nodes, 2)), *extra]
    subprocess.run(argv, check=True, stdout=subprocess.DEVNULL)
    return json.loads((out / "summary.json").read_text())


def walk(o, fn):
    if isinstance(o, dict):
        fn(o)
        for v in o.values():
            walk(v, fn)
    elif isinstance(o, list):
        for v in o:
            walk(v, fn)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="kvbench_b1_"))
        cls.sched = cls.tmp / "sched"
        cls.summary = build(cls.sched)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)


class TestWorkingSetAndAudit(Base):
    def test_working_set_unique_without_cloning(self):
        ws = self.summary["working_set"]
        self.assertEqual(ws["cloned_sessions"], 0)
        self.assertEqual(ws["unique_sessions"], ws["sessions"])
        self.assertGreater(ws["unique_blocks"], 0)

    def test_working_set_counts_clones(self):
        s = build(self.tmp / "cloned", "--sessions", "40", nodes=1)
        ws = s["working_set"]
        self.assertEqual(ws["sessions"], 40)
        self.assertEqual(ws["unique_sessions"], ws["trace_sessions"])
        self.assertEqual(ws["cloned_sessions"], 40 - ws["trace_sessions"])
        self.assertGreater(ws["cloned_sessions"], 0)

    def test_audit_hashes(self):
        import hashlib
        a = self.summary["audit"]
        self.assertEqual(a["trace_sha256"], hashlib.sha256(MINI.read_bytes()).hexdigest())
        self.assertEqual(a["schedule_sha256"], schedule.schedule_sha256(self.sched))
        self.assertEqual(a["storage_io_fingerprint"], self.summary["storage_io_fingerprint"]["sha256"])

    def test_node_files_unchanged_shape(self):
        meta = json.loads((self.sched / "node0.jsonl").read_text().splitlines()[0])["meta"]
        self.assertNotIn("working_set", meta)
        self.assertNotIn("audit", meta)


class TestPlanKnobs(Base):
    def compile(self, name, **kw):
        return plan.compile_schedule(self.sched, self.tmp / name, shards=1, max_events=800, speedup=20.0, **kw)

    def ast(self, name):
        return json.loads((self.tmp / f"{name}.ast.json").read_text())

    def test_compute_ns_are_ints(self):
        self.compile("ints")
        vals = []
        walk(self.ast("ints"), lambda o: vals.append(o["compute"]["ns"]) if "compute" in o else None)
        self.assertTrue(vals)
        self.assertTrue(all(type(v) is int for v in vals), [v for v in vals if type(v) is not int])

    def test_store_lanes_default_and_override(self):
        p = self.compile("sl_def")
        self.assertEqual(p["store_lanes"], 1)
        self.assertEqual(self.ast("sl_def")["actors"]["client"]["body"][0]["timeline"]["workers"][0]["lanes"], 1)
        p = self.compile("sl_3", store_lanes=3)
        self.assertEqual(p["store_lanes"], 3)
        self.assertEqual(self.ast("sl_3")["actors"]["client"]["body"][0]["timeline"]["workers"][0]["lanes"], 3)
        # default output identical to explicit default
        self.compile("sl_1", store_lanes=1)
        self.assertEqual((self.tmp / "sl_def.ast.json").read_bytes(), (self.tmp / "sl_1.ast.json").read_bytes())

    def test_cli_flags(self):
        r = subprocess.run([sys.executable, str(KV / "plan.py"), "compile", "--schedule", str(self.sched), "--out",
                            str(self.tmp / "cli"), "--store-lanes", "2", "--dir-sharding", "hex2",
                            "--shards-per-block", "1", "--max-events", "400"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = json.loads((self.tmp / "cli.plan.json").read_text())
        self.assertEqual(p["store_lanes"], 2)
        self.assertEqual(p["dir_sharding"], "hex2")
        r = subprocess.run([sys.executable, str(KV / "runner.py"), "host", "--help"], capture_output=True, text=True)
        self.assertIn("--store-lanes", r.stdout)
        self.assertIn("--dir-sharding", r.stdout)

    def test_plan_audit(self):
        p = self.compile("aud")
        a = p["audit"]
        self.assertEqual(a["schedule_sha256"], self.summary["audit"]["schedule_sha256"])
        self.assertEqual(a["trace_sha256"], self.summary["audit"]["trace_sha256"])
        self.assertEqual(a["storage_io_fingerprint"], self.summary["storage_io_fingerprint"]["sha256"])
        self.assertTrue(a["summary_sha256"])

    def test_plan_audit_uses_summary_hash_for_single_node_slice(self):
        # lib.sh copies only node<i>.jsonl plus summary.json to each client
        d = self.tmp / "slice1"
        d.mkdir(exist_ok=True)
        shutil.copy(self.sched / "node1.jsonl", d / "node1.jsonl")
        shutil.copy(self.sched / "summary.json", d / "summary.json")
        p = plan.compile_schedule(d, self.tmp / "slice1p", node=1, shards=1, max_events=200)
        self.assertEqual(p["audit"]["schedule_sha256"], self.summary["audit"]["schedule_sha256"])

    def test_dir_sharding_default_flat(self):
        p = self.compile("flat")
        self.assertEqual(p["dir_sharding"], "none")
        a = self.ast("flat")
        self.assertEqual(a["namespaces"]["kv_shared"]["pattern"], "shared/{run_id}_{key}.{ext}")
        self.assertFalse([n for n in a["namespaces"] if n.endswith(("_d1", "_d2"))])
        mk = []
        walk(a, lambda o: mk.append(o) if "mkdir" in o else None)
        self.assertEqual(mk, [])

    def test_dir_sharding_hex2_layout(self):
        self.compile("hex2", dir_sharding="hex2")
        a = self.ast("hex2")
        self.assertEqual(a["namespaces"]["kv_shared"]["pattern"], "shared/{h0}/{h1}/{run_id}_{key}.{ext}")
        objs = []
        walk(a, lambda o: objs.append(o["let"]["value"]["object"]) if "let" in o else None)
        tier_objs = [o for o in objs if o["namespace"] in ("kv_local", "kv_shared")]
        self.assertTrue(tier_objs)
        for o in tier_objs:
            self.assertEqual((o["fields"]["h0"], o["fields"]["h1"]), plan.hex2_prefix(o["fields"]["key"]))
        # sharding does not change the storage op stream
        self.compile("flat2")
        self.assertEqual(json.loads((self.tmp / "flat2.plan.json").read_text())["ops"],
                         json.loads((self.tmp / "hex2.plan.json").read_text())["ops"])

    @unittest.skipUnless(AEIOU.is_file(), "bin/aeiou missing")
    def test_dir_sharding_hex2_runs_on_aeiou(self):
        counts = {}
        for name, kw in (("run_flat", {}), ("run_hex2", {"dir_sharding": "hex2"}),
                         ("run_hex2_staged", {"dir_sharding": "hex2", "write_style": "staged"})):
            self.compile(name, **kw)
            chk = subprocess.run([str(AEIOU), "check", str(self.tmp / f"{name}.ast.json")], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
            nv, sh, root = self.tmp / f"nv_{name}", self.tmp / f"sh_{name}", self.tmp / f"root_{name}"
            nv.mkdir()
            sh.mkdir()
            res_base = "/dev/shm" if os.path.isdir("/dev/shm") else str(self.tmp)
            r = subprocess.run([str(AEIOU), "run", str(self.tmp / f"{name}.ast.json"), "--replicas", "1", "--root",
                                str(root), "--results", f"{res_base}/kvbench_b1_{name}", "--endpoint", f"kv_local={nv}",
                                "--endpoint", f"kv_shared={sh}", "--clean-namespaces", "--no-drop-caches",
                                "--on-certain-failure", "continue"], capture_output=True, text=True, timeout=300)
            self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr[-2000:])
            files = [p for d in (nv, sh) for p in d.rglob("*") if p.is_file() and not p.name.startswith(".aeiou")]
            dirs = [p for d in (nv, sh) for p in d.rglob("*") if p.is_dir()]
            counts[name] = len(files)
            if name == "run_flat":
                self.assertEqual(dirs, [])
            else:
                self.assertTrue(dirs)
                for f in files:
                    rel = f.relative_to(nv if nv in f.parents else sh)
                    self.assertEqual(len(rel.parts), 3, rel)
                    self.assertTrue(all(len(x) == 1 and x in "0123456789abcdef" for x in rel.parts[:2]), rel)
        self.assertGreater(counts["run_flat"], 1)
        self.assertEqual(counts["run_flat"], counts["run_hex2"])
        self.assertEqual(counts["run_flat"], counts["run_hex2_staged"])


CHRONY = """Reference ID    : 0A000001 (ntp.example)
Stratum         : 3
System time     : {v} seconds {d} of NTP time
Last offset     : +0.000000001 seconds
"""
TIMESYNC = """       Server: 192.0.2.1 (ntp.example)
Poll interval: 34min 8s (max: 34min 8s)
         Offset: {v}
"""


class TestClockSkew(unittest.TestCase):
    def test_parse_chrony(self):
        self.assertAlmostEqual(headroom.parse_chrony_tracking(CHRONY.format(v="0.000012345", d="slow")), -0.012345)
        self.assertAlmostEqual(headroom.parse_chrony_tracking(CHRONY.format(v="0.070000000", d="fast")), 70.0)
        self.assertIsNone(headroom.parse_chrony_tracking("nonsense"))

    def test_parse_timesync(self):
        self.assertAlmostEqual(headroom.parse_timesync_status(TIMESYNC.format(v="+1.234ms")), 1.234)
        self.assertAlmostEqual(headroom.parse_timesync_status(TIMESYNC.format(v="-12us")), -0.012)
        self.assertIsNone(headroom.parse_timesync_status("Offset: n/a"))

    def test_mocked_chronyc(self):
        cp = subprocess.CompletedProcess([], 0, CHRONY.format(v="0.080000000", d="fast"), "")
        with mock.patch.object(headroom.shutil, "which", lambda t: "/usr/bin/chronyc" if t == "chronyc" else None), \
                mock.patch.object(headroom.subprocess, "run", lambda *a, **k: cp):
            s = headroom.sample_clock_offset()
        self.assertEqual((s["status"], s["source"]), ("ok", "chronyc"))
        self.assertAlmostEqual(s["offset_ms"], 80.0)
        self.assertTrue(s["exceeded"])

    def test_missing_tools(self):
        with mock.patch.object(headroom.shutil, "which", lambda t: None):
            s = headroom.sample_clock_offset()
        self.assertEqual(s["status"], "unavailable")
        self.assertIsNone(s["offset_ms"])
        self.assertFalse(s["exceeded"])

    def test_real_sample_never_raises(self):
        s = headroom.sample_clock_offset()
        self.assertIn(s["status"], ("ok", "unavailable"))

    def test_threshold_env(self):
        with mock.patch.dict(os.environ, {"KVBENCH_MAX_CLOCK_SKEW_MS": "5"}):
            self.assertEqual(headroom.max_clock_skew_ms(), 5.0)
        self.assertEqual(headroom.max_clock_skew_ms(7), 7.0)


def tel(fp="f" * 64, offset=None, status="unavailable", target=None):
    t = {"mode": "replay", "storage_io_fingerprint": fp, "timeline_lag": {"p99_ms": 0.1}, "elapsed_s": 10,
         "audit": {"storage_io_fingerprint": fp, "trace_sha256": "t" * 64, "schedule_sha256": "s" * 64},
         "clock_skew": {"status": status, "offset_ms": offset, "max_skew_ms": 50.0}}
    if target:
        t["audit"]["targets"] = {"shared": {"target": target[0], "sha256": target[1]}}
    return t


class TestScoreAudit(unittest.TestCase):
    def test_legacy_without_hashes_ok(self):
        r = score.score_telemetry([{"mode": "replay", "timeline_lag": {"p99_ms": 0.1}, "elapsed_s": 10}])
        self.assertEqual(r["audit"]["status"], "not recorded")
        self.assertNotEqual(r["verdict"], "INVALID")
        self.assertEqual(r["clock_skew"]["status"], "unavailable")

    def test_agreeing_ranks_ok(self):
        r = score.score_telemetry([tel(), tel()])
        self.assertEqual(r["audit"]["status"], "ok")
        self.assertNotEqual(r["verdict"], "INVALID")

    def test_fingerprint_mismatch_invalid(self):
        r = score.score_telemetry([tel(), tel(fp="e" * 64)])
        self.assertEqual(r["verdict"], "INVALID")
        self.assertTrue(any("storage_io_fingerprint" in m for m in r["audit"]["mismatches"]))

    def test_schedule_hash_mismatch_invalid(self):
        a, b = tel(), tel()
        b["audit"]["schedule_sha256"] = "x" * 64
        self.assertEqual(score.score_telemetry([a, b])["verdict"], "INVALID")

    def test_missing_on_one_rank_not_flagged(self):
        a, b = tel(), tel()
        b["audit"]["trace_sha256"] = None
        self.assertEqual(score.score_telemetry([a, b])["audit"]["status"], "ok")

    def test_target_mismatch_invalid(self):
        r = score.score_telemetry([tel(target=("nfs-tcp", "a" * 64)), tel(target=("s3-tcp", "b" * 64))])
        self.assertEqual(r["verdict"], "INVALID")

    def test_fingerprint_vs_schedule_summary(self):
        r = score.score_telemetry([tel()], {"storage_io_fingerprint": {"sha256": "d" * 64}})
        self.assertEqual(r["verdict"], "INVALID")

    def test_clock_skew_exceeded_invalid(self):
        r = score.score_telemetry([tel(offset=1.0, status="ok"), tel(offset=-80.0, status="ok")])
        self.assertEqual(r["verdict"], "INVALID")
        self.assertEqual(r["clock_skew"]["status"], "exceeded")

    def test_clock_skew_spread_invalid(self):
        r = score.score_telemetry([tel(offset=30.0, status="ok"), tel(offset=-30.0, status="ok")])
        self.assertEqual(r["verdict"], "INVALID")

    def test_clock_skew_small_ok(self):
        r = score.score_telemetry([tel(offset=3.0, status="ok"), tel(offset=-2.0, status="ok")])
        self.assertNotEqual(r["verdict"], "INVALID")
        self.assertEqual(r["clock_skew"]["status"], "ok")

    def test_report_sections(self):
        r = score.score_telemetry([tel(), tel()], {"working_set": {"sessions": 5, "unique_sessions": 3,
                                                                  "cloned_sessions": 2, "trace_sessions": 3,
                                                                  "unique_blocks": 9}})
        md = report.run_report(r, "t")
        self.assertIn("## Audit", md)
        self.assertIn("## Working set", md)
        self.assertIn("2 cloned", md)
        self.assertLess(md.index("| M5 |"), md.index("| M2 |"))
        self.assertLess(md.index("| M4 |"), md.index("| M1 |"))
        self.assertIn("curve-dependent", md)


class TestTargets(unittest.TestCase):
    def test_uncached_nfs_targets(self):
        for t in ("rdma", "tcp"):
            base = (KV / "targets" / f"nfs-{t}.env").read_text()
            new = (KV / "targets" / f"nfs-{t}-uncached.env").read_text()
            self.assertIn("lookupcache=positive,actimeo=1", base)
            self.assertIn("lookupcache=none,actimeo=0", new)
            self.assertNotIn("actimeo=1", new)
            cfg = targets.load(f"nfs-{t}-uncached")
            self.assertEqual(cfg["BACKEND"], "fs")
            strip = lambda txt: [l for l in txt.splitlines() if not l.startswith("#") and "MOUNT_OPTS" not in l]
            self.assertEqual(strip(base), strip(new))


if __name__ == "__main__":
    unittest.main()
