"""Default simulated DRAM per node: min(2 x GPU KV pool, 0.5 x GPU server host DRAM)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KV = HERE.parent
sys.path.insert(0, str(KV))

import vnodes  # noqa: E402
from models import load_gpus  # noqa: E402

MINI = HERE / "mini_trace.jsonl.gz"
BASE = ["--trace", str(MINI), "--prefill-tps", "200000", "--decode-tps", "2000",
        "--tiers", "shared", "--arrival-rate", "2", "--sessions", "20"]
REMOVED_FLAGS = ["--client-ram-gib", "--dram-alpha", "--dram-hbm-mult", "--dram-round-pow2", "--no-dram-round-pow2"]


def build(tmp, name, *extra):
    out = Path(tmp) / name
    r = subprocess.run([sys.executable, "schedule.py", "build", *BASE, *extra, "--out", str(out)],
                       cwd=KV, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(r.stderr[-2000:])
    summary = json.loads((out / "summary.json").read_text())
    meta = json.loads(next(out.glob("node*.jsonl")).read_text().splitlines()[0])["meta"]
    return summary, meta, r.stderr, out


class TestProfiles(unittest.TestCase):
    def test_profile_fields(self):
        gpus = load_gpus()
        expected_host = {"H100": 2048, "H100-NVL": 2048, "H200": 2048, "B200": 2048, "GB200": 1920,
                         "B300": 2048, "A100-80": 2048, "A100-40": 1024, "GH200": 3840}
        for name, g in gpus.items():
            self.assertNotIn("default_dram_kv_gib", g, name)
            self.assertEqual(g["kv_dram_fraction"], 0.5, name)
            self.assertGreater(g["host_dram_gib_per_8gpu"], 0, name)
            if name in expected_host:
                self.assertEqual(g["host_dram_gib_per_8gpu"], expected_host[name], name)
        self.assertEqual(gpus["B200"]["hbm_per_gpu_gib"], 180.0)
        self.assertEqual(gpus["B200"]["runtime_reserve_per_gpu_gib"], 25.2)
        self.assertEqual(gpus["GB200"]["hbm_per_gpu_gib"], 180.0)


class TestDramDefault(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = self._t.name
        self.n = 0

    def tearDown(self):
        self._t.cleanup()

    def dram(self, gpu, model, *extra, tp="8", vnodes=True):
        self.n += 1
        vn = ["--vnodes", "4"] if vnodes else []
        summary, meta, err, out = build(self.tmp, f"d{self.n}", "--gpu", gpu, "--model", model, "--tp", tp,
                                        *vn, *extra)
        return summary, meta, err, out

    def test_exact_defaults(self):
        cases = [
            ("H100", "mixtral-8x22b", 578.8),
            ("H100", "dense-320k", 843.2),
            ("H100", "mistral-small-24b", 1014.6),
            ("H200", "mixtral-8x22b", 1024.0),
            ("H200", "mistral-small-24b", 1024.0),
            ("B200", "mixtral-8x22b", 1024.0),
            ("B200", "mistral-small-24b", 1024.0),
            ("GB200", "mixtral-8x22b", 960.0),
            ("GB200", "mistral-small-24b", 960.0),
        ]
        for gpu, model, want in cases:
            with self.subTest(gpu=gpu, model=model):
                s, meta, err, _ = self.dram(gpu, model)
                t = s["topology"]
                self.assertEqual(t["dram_kv_gib_per_vnode"], want)
                self.assertEqual(meta["dram_kv_gib"], round(want, 1))
                self.assertEqual(t["dram_kv_mult"], 2.0)
                self.assertEqual(t["kv_dram_fraction"], 0.5)
                self.assertNotIn("WARNING", err)
                # legacy (non virtual-node) mode uses the same default
                s2, meta2, _, _ = self.dram(gpu, model, vnodes=False)
                self.assertEqual(meta2["dram_kv_gib"], round(want, 1))

    def test_host_cap_and_pool_terms(self):
        s, _, _, _ = self.dram("H100", "mixtral-8x22b")
        t = s["topology"]
        self.assertEqual(t["dram_from_kv_pool_gib"], 578.8)
        self.assertEqual(t["dram_host_cap_gib"], 1024.0)
        s, _, _, _ = self.dram("GB200", "mixtral-8x22b")
        self.assertEqual(s["topology"]["dram_host_cap_gib"], 960.0)
        self.assertEqual(s["topology"]["host_dram_gib_per_vnode"], 1920.0)

    def test_host_dram_scales_with_gpus_per_vnode(self):
        # TP2 = 2 GPUs: host DRAM per virtual node = 2048 x 2/8 = 512, cap 256
        s, _, _, _ = self.dram("H100", "tiny-test", tp="2")
        t = s["topology"]
        self.assertEqual(t["host_dram_gib_per_vnode"], 512.0)
        self.assertEqual(t["dram_kv_gib_per_vnode"], min(t["dram_from_kv_pool_gib"], 256.0))

    def test_explicit_dram_kv_gib(self):
        s, meta, _, _ = self.dram("H100", "mixtral-8x22b", "--dram-kv-gib", "300")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 300.0)
        self.assertEqual(meta["dram_kv_gib"], 300.0)
        self.assertIn("--dram-kv-gib", s["topology"]["dram_source"])

    def test_dram_kv_mult(self):
        s, _, _, _ = self.dram("H100", "mixtral-8x22b", "--dram-kv-mult", "1")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 289.4)
        s, _, _, _ = self.dram("H100", "mixtral-8x22b", "--dram-kv-mult", "3")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], min(868.2, 1024.0))
        s, _, _, _ = self.dram("H100", "mixtral-8x22b", "--dram-kv-mult", "10")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 1024.0)   # host cap still applies
        s, _, _, _ = self.dram("GB200", "mixtral-8x22b", "--dram-kv-mult", "1.5")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 960.0)

    def test_shape_invariant_across_physical_clients(self):
        results = []
        for p in ("2", "8"):
            s, meta, err, out = self.dram("H100", "mixtral-8x22b", "--nodes", p)
            self.assertEqual(s["topology"]["physical_hosts"], int(p))
            self.assertEqual(len(list(out.glob("node*.jsonl"))), int(p))
            self.assertNotIn("client", err.lower())
            results.append(s)
        a, b = results
        self.assertEqual(a["topology"]["dram_kv_gib_per_vnode"], 578.8)
        self.assertEqual(a["topology"]["dram_kv_gib_per_vnode"], b["topology"]["dram_kv_gib_per_vnode"])
        self.assertEqual(a["storage_io_fingerprint"]["sha256"], b["storage_io_fingerprint"]["sha256"])
        for t in (a["topology"], b["topology"]):
            self.assertFalse([k for k in t if "client_ram" in k or "alpha" in k], t)

    def test_removed_flags_are_gone(self):
        for flag in REMOVED_FLAGS:
            r = subprocess.run([sys.executable, "schedule.py", "build", *BASE, "--gpu", "H100", "--model",
                                "tiny-test", "--vnodes", "4", flag, "1", "--out", str(Path(self.tmp) / "x")],
                               cwd=KV, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, flag)
            self.assertIn("unrecognized arguments", r.stderr, flag)
        for name in ("parse_client_ram", "nearest_pow2", "dram_from_hbm"):
            self.assertFalse(hasattr(vnodes, name), name)


if __name__ == "__main__":
    unittest.main()
