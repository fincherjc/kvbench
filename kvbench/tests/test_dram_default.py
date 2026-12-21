"""Default simulated DRAM per virtual node: 2 x total GPU HBM, nearest power of two GiB."""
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

MINI = HERE / "mini_trace.jsonl.gz"
BASE = ["--trace", str(MINI), "--model", "tiny-test", "--prefill-tps", "200000", "--decode-tps", "2000",
        "--tiers", "shared", "--arrival-rate", "2", "--sessions", "20", "--vnodes", "4"]


def build(tmp, name, *extra):
    out = Path(tmp) / name
    r = subprocess.run([sys.executable, "schedule.py", "build", *BASE, *extra, "--out", str(out)],
                       cwd=KV, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(r.stderr[-2000:])
    meta = json.loads(next(out.glob("node*.jsonl")).read_text().splitlines()[0])["meta"]
    return meta, r.stderr


class TestNearestPow2(unittest.TestCase):
    def test_rounding(self):
        self.assertEqual(vnodes.nearest_pow2(1280), 1024)
        self.assertEqual(vnodes.nearest_pow2(3072), 4096)   # exact midpoint rounds up
        self.assertEqual(vnodes.nearest_pow2(1536), 2048)   # exact midpoint rounds up
        self.assertEqual(vnodes.nearest_pow2(1024), 1024)
        self.assertEqual(vnodes.nearest_pow2(320), 256)


class TestDramDefault(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = self._t.name

    def tearDown(self):
        self._t.cleanup()

    def dram(self, *extra, gpu="H100", tp="8"):
        meta, err = build(self.tmp, f"d{abs(hash(extra + (gpu, tp)))}", "--gpu", gpu, "--tp", tp, *extra)
        return meta["topology"], err

    def test_h100_tp8(self):
        t, _ = self.dram()
        self.assertEqual(t["hbm_total_gib_per_vnode"], 640)
        self.assertEqual(t["dram_raw_gib"], 1280)
        self.assertEqual(t["dram_kv_gib_per_vnode"], 1024)

    def test_b200_tp8(self):
        t, _ = self.dram(gpu="B200")
        self.assertEqual(t["hbm_total_gib_per_vnode"], 1536)
        self.assertEqual(t["dram_raw_gib"], 3072)
        self.assertEqual(t["dram_kv_gib_per_vnode"], 4096)

    def test_custom_mult_and_no_round(self):
        t, _ = self.dram("--dram-hbm-mult", "1.5")
        self.assertEqual(t["dram_kv_gib_per_vnode"], 1024)      # 960 -> 1024
        t, _ = self.dram("--no-dram-round-pow2")
        self.assertEqual(t["dram_kv_gib_per_vnode"], 1280)
        t, _ = self.dram("--dram-hbm-mult", "3", "--no-dram-round-pow2")
        self.assertEqual(t["dram_kv_gib_per_vnode"], 1920)

    def test_client_ram_without_alpha_is_only_a_check(self):
        a, _ = self.dram("--client-ram-gib", "2x512")
        b, err = self.dram("--client-ram-gib", "8x4096")
        c, _ = self.dram()
        self.assertEqual(a["dram_kv_gib_per_vnode"], 1024)
        self.assertEqual(b["dram_kv_gib_per_vnode"], 1024)
        self.assertEqual(c["dram_kv_gib_per_vnode"], 1024)

    def test_client_ram_small_warns(self):
        _, err = self.dram("--client-ram-gib", "2x512")
        self.assertIn("exceeds client RAM", err)

    def test_alpha_override(self):
        t, _ = self.dram("--client-ram-gib", "2x512", "--dram-alpha", "0.5")
        self.assertEqual(t["dram_kv_gib_per_vnode"], 0.5 * 1024 / 4)

    def test_shape_invariant_default(self):
        a, _ = self.dram("--client-ram-gib", "2x512")
        b, _ = self.dram("--client-ram-gib", "8x128")
        self.assertEqual(a["dram_kv_gib_per_vnode"], b["dram_kv_gib_per_vnode"])


if __name__ == "__main__":
    unittest.main()
