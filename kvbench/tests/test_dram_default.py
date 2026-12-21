"""Default simulated DRAM per node: the GPU profile's dram_kv_gib_per_8gpu x (GPUs per node / 8).

--dram-kv-gib is the only DRAM override; there is no multiplier or host-DRAM fraction."""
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
REMOVED_FLAGS = ["--client-ram-gib", "--dram-alpha", "--dram-hbm-mult", "--dram-round-pow2", "--no-dram-round-pow2",
                 "--dram-kv-mult"]
# platform -> (host DRAM GiB per 8 GPUs, expected DRAM KV tier GiB per 8 GPUs)
EXPECTED = {
    "A100-40": (1024, 512), "A100-80": (2048, 1024),
    "H100": (2048, 1024), "H100-NVL": (2048, 1024), "H200": (2048, 1024),
    "B200": (2048, 1024), "B300": (2048, 1024), "GB200": (1920, 960), "GH200": (3840, 1920),
    "MI250X": (1024, 512), "MI300X": (2048, 1024), "MI325X": (2560, 1280),
    "MI350X": (3072, 1536), "MI355X": (3072, 1536),
}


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
        self.assertEqual(set(gpus), set(EXPECTED))
        for name, g in gpus.items():
            self.assertNotIn("default_dram_kv_gib", g, name)
            self.assertNotIn("kv_dram_fraction", g, name)
            host, kv = EXPECTED[name]
            self.assertEqual(g["host_dram_gib_per_8gpu"], host, name)
            self.assertEqual(g["dram_kv_gib_per_8gpu"], kv, name)
            self.assertTrue(g["host_dram_reference"], name)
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
        return build(self.tmp, f"d{self.n}", "--gpu", gpu, "--model", model, "--tp", tp, *vn, *extra)

    def test_defaults_come_from_the_profile_independent_of_model(self):
        for gpu, (_, kv) in EXPECTED.items():
            for model in ("tiny-test", "mistral-small-24b"):
                with self.subTest(gpu=gpu, model=model):
                    s, meta, err, _ = self.dram(gpu, model)
                    t = s["topology"]
                    self.assertEqual(t["dram_kv_gib_per_vnode"], float(kv))
                    self.assertEqual(t["dram_kv_gib_per_8gpu"], float(kv))
                    self.assertEqual(meta["dram_kv_gib"], float(kv))
                    self.assertNotIn("dram_kv_mult", t)
                    self.assertNotIn("kv_dram_fraction", t)
                    self.assertNotIn("WARNING", err)
                    # legacy (non virtual-node) mode uses the same default
                    _, meta2, _, _ = self.dram(gpu, model, vnodes=False)
                    self.assertEqual(meta2["dram_kv_gib"], float(kv))

    def test_scales_with_gpus_per_vnode(self):
        # TP2 = 2 GPUs: DRAM KV per virtual node = 1024 x 2/8 = 256; host DRAM 2048 x 2/8 = 512
        s, _, _, _ = self.dram("H100", "tiny-test", tp="2")
        t = s["topology"]
        self.assertEqual(t["host_dram_gib_per_vnode"], 512.0)
        self.assertEqual(t["dram_kv_gib_per_vnode"], 256.0)
        s, _, _, _ = self.dram("GB200", "mixtral-8x22b", tp="4")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 480.0)

    def test_explicit_dram_kv_gib(self):
        s, meta, _, _ = self.dram("H100", "mixtral-8x22b", "--dram-kv-gib", "300")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 300.0)
        self.assertEqual(meta["dram_kv_gib"], 300.0)
        self.assertIn("--dram-kv-gib", s["topology"]["dram_source"])
        _, meta2, _, _ = self.dram("B200", "dense-320k", "--dram-kv-gib", "1500.5", vnodes=False)
        self.assertEqual(meta2["dram_kv_gib"], 1500.5)

    def test_shape_invariant_across_physical_clients(self):
        results = []
        for p in ("2", "8"):
            s, meta, err, out = self.dram("H100", "mixtral-8x22b", "--nodes", p)
            self.assertEqual(s["topology"]["physical_hosts"], int(p))
            self.assertEqual(len(list(out.glob("node*.jsonl"))), int(p))
            self.assertNotIn("client", err.lower())
            results.append(s)
        a, b = results
        self.assertEqual(a["topology"]["dram_kv_gib_per_vnode"], 1024.0)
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
        for name in ("parse_client_ram", "nearest_pow2", "dram_from_hbm", "DEFAULT_DRAM_KV_MULT",
                     "DEFAULT_KV_DRAM_FRACTION"):
            self.assertFalse(hasattr(vnodes, name), name)


if __name__ == "__main__":
    unittest.main()
