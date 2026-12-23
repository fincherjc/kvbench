"""Default simulated DRAM per node: min(2 x GPU KV pool, 75% of host DRAM x GPUs per node / 8).

--dram-kv-gib is the only DRAM override; there is no multiplier or host-DRAM fraction flag, and
the profiles carry no fixed dram_kv_gib_per_8gpu."""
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
from models import load_gpus, node_kv_capacity  # noqa: E402

MINI = HERE / "mini_trace.jsonl.gz"
BASE = ["--trace", str(MINI), "--prefill-tps", "200000", "--decode-tps", "2000",
        "--tiers", "shared", "--arrival-rate", "2", "--sessions", "20"]
REMOVED_FLAGS = ["--client-ram-gib", "--dram-alpha", "--dram-hbm-mult", "--dram-round-pow2", "--no-dram-round-pow2",
                 "--dram-kv-mult"]
# platform -> host DRAM GiB per 8 GPUs
USABLE = 0.75   # HOST_DRAM_USABLE_FRAC: simulated DRAM KV is capped at 75% of physical host DRAM
EXPECTED = {
    "A100-40": 1024, "A100-80": 2048,
    "H100": 2048, "H100-NVL": 2048, "H200": 2048,
    "B200": 2048, "B300": 2048, "GB200": 1920, "GH200": 3840,
    "MI250X": 1024, "MI300X": 2048, "MI325X": 2560,
    "MI350X": 3072, "MI355X": 3072,
}


def expect_dram(gpu, model, tp="8", gpus=None, hbm_override=None):
    gpus = float(gpus or tp)
    hbm = hbm_override if hbm_override is not None else node_kv_capacity(gpu, model, int(tp), gpus)["hbm_kv_gib"]
    return round(min(2.0 * hbm, USABLE * EXPECTED[gpu] * gpus / 8.0), 3)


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
            self.assertNotIn("dram_kv_gib_per_8gpu", g, name)
            self.assertEqual(g["host_dram_gib_per_8gpu"], EXPECTED[name], name)
            self.assertTrue(g["host_dram_reference"], name)
        self.assertEqual(gpus["B200"]["hbm_per_gpu_gib"], 180.0)
        self.assertEqual(gpus["B200"]["runtime_reserve_per_gpu_gib"], 25.2)
        self.assertEqual(gpus["GB200"]["hbm_per_gpu_gib"], 186.0)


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

    def test_default_is_2x_gpu_kv_pool_clipped_at_75pct_host_dram(self):
        clipped = unclipped = 0
        for gpu in EXPECTED:
            for model in ("tiny-test", "mistral-small-24b"):
                with self.subTest(gpu=gpu, model=model):
                    s, meta, err, _ = self.dram(gpu, model)
                    t = s["topology"]
                    want = expect_dram(gpu, model)
                    hbm = node_kv_capacity(gpu, model, 8, 8)["hbm_kv_gib"]
                    clipped += 2 * hbm > USABLE * EXPECTED[gpu]
                    unclipped += 2 * hbm <= USABLE * EXPECTED[gpu]
                    self.assertAlmostEqual(t["dram_kv_gib_per_vnode"], want, places=2)
                    self.assertLessEqual(t["dram_kv_gib_per_vnode"], t["host_dram_gib_per_vnode"])
                    self.assertEqual(t["host_dram_usable_frac"], USABLE)
                    self.assertAlmostEqual(t["usable_host_dram_gib_per_vnode"], USABLE * t["host_dram_gib_per_vnode"], places=2)
                    self.assertLessEqual(t["dram_kv_gib_per_vnode"], t["usable_host_dram_gib_per_vnode"])
                    self.assertIn("75% of host DRAM", t["dram_source"])
                    self.assertAlmostEqual(meta["dram_kv_gib"], want, places=1)
                    self.assertNotIn("dram_kv_mult", t)
                    self.assertNotIn("kv_dram_fraction", t)
                    self.assertNotIn("dram_kv_gib_per_8gpu", t)
                    self.assertNotIn("WARNING", err)
                    # legacy (non virtual-node) mode uses the same default
                    _, meta2, _, _ = self.dram(gpu, model, vnodes=False)
                    self.assertAlmostEqual(meta2["dram_kv_gib"], want, places=1)
        self.assertGreater(clipped, 0)
        self.assertGreater(unclipped, 0)

    def test_known_platform_values(self):
        # H100 mixtral-8x22b: GPU KV pool 289.37 GiB -> 578.7 GiB (below 2048 GiB host DRAM)
        s, _, _, _ = self.dram("H100", "mixtral-8x22b")
        self.assertAlmostEqual(s["topology"]["dram_kv_gib_per_vnode"], 578.7, delta=0.2)
        # B200 mixtral-8x22b: 2 x 975.77 = 1951.5 GiB exceeds 75% of 2048 GiB host DRAM -> clipped at 1536
        s, _, _, _ = self.dram("B200", "mixtral-8x22b")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 1536.0)
        # MI300X mixtral: 2 x 1058 GiB exceeds 2048 GiB host DRAM -> clipped at 75% = 1536
        s, _, _, _ = self.dram("MI300X", "mixtral-8x22b")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 1536.0)

    def test_clips_at_75pct_of_host_dram_on_large_hbm_profiles(self):
        # 8xH200 / 8xB200: 2048 GiB host DRAM -> usable cap 0.75 x 2048 = 1536 GiB (not 2048)
        for gpu, model in (("H200", "dense-320k"), ("H200", "mistral-small-24b"), ("H200", "gpt-oss-120b"),
                           ("B200", "mixtral-8x22b"), ("B200", "dense-320k")):
            with self.subTest(gpu=gpu, model=model):
                s, meta, _, _ = self.dram(gpu, model)
                t = s["topology"]
                hbm = node_kv_capacity(gpu, model, 8, 8)["hbm_kv_gib"]
                self.assertGreater(2 * hbm, 1536.0)
                self.assertEqual(t["host_dram_gib_per_vnode"], 2048.0)
                self.assertEqual(t["usable_host_dram_gib_per_vnode"], 1536.0)
                self.assertEqual(t["dram_kv_gib_per_vnode"], 1536.0)
                self.assertAlmostEqual(meta["dram_kv_gib"], 1536.0, places=1)
                self.assertIn("clipped at 75% of host DRAM", t["dram_source"])
                self.assertIn("1536.000 GiB", t["dram_source"])
        # H100 mixtral-8x22b TP8: 2 x 289.37 = 578.74 GiB stays unclipped at 2 x HBM KV
        s, _, _, _ = self.dram("H100", "mixtral-8x22b")
        t = s["topology"]
        self.assertAlmostEqual(t["dram_kv_gib_per_vnode"],
                               round(2 * node_kv_capacity("H100", "mixtral-8x22b", 8, 8)["hbm_kv_gib"], 3), places=2)
        self.assertAlmostEqual(t["dram_kv_gib_per_vnode"], 578.74, places=2)
        self.assertNotIn("clipped", t["dram_source"])
        # H200 mixtral-8x22b TP8: 2 x 707.77 = 1415.54 GiB is also below the 1536 GiB cap
        s, _, _, _ = self.dram("H200", "mixtral-8x22b")
        self.assertAlmostEqual(s["topology"]["dram_kv_gib_per_vnode"], 1415.54, delta=0.01)
        # the explicit override is not clipped
        s, _, _, _ = self.dram("B200", "mixtral-8x22b", "--dram-kv-gib", "1900")
        self.assertEqual(s["topology"]["dram_kv_gib_per_vnode"], 1900.0)

    def test_scales_with_gpus_per_vnode(self):
        # TP2 = 2 GPUs: host DRAM 2048 x 2/8 = 512; DRAM = min(2 x pool of a 2-GPU node, 75% x 512 = 384)
        s, _, _, _ = self.dram("H100", "tiny-test", tp="2")
        t = s["topology"]
        self.assertEqual(t["host_dram_gib_per_vnode"], 512.0)
        self.assertAlmostEqual(t["dram_kv_gib_per_vnode"], expect_dram("H100", "tiny-test", tp="2"), places=2)
        s, _, _, _ = self.dram("GB200", "mixtral-8x22b", tp="4")
        self.assertAlmostEqual(s["topology"]["dram_kv_gib_per_vnode"],
                               expect_dram("GB200", "mixtral-8x22b", tp="4"), places=2)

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
        self.assertAlmostEqual(a["topology"]["dram_kv_gib_per_vnode"], expect_dram("H100", "mixtral-8x22b"), places=2)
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
