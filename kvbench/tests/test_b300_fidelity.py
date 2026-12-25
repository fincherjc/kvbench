"""B300 + NFSv4.2 RDMA pNFS size-matched fidelity: geometry, staged writes, unlimited cap."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KV = HERE.parent
sys.path.insert(0, str(KV))

import plan  # noqa: E402
import vnodes  # noqa: E402
from models import kv_bytes_per_token, object_bytes  # noqa: E402

MINI = HERE / "mini_trace.jsonl.gz"
MIB = 1024 * 1024
OBJECT_20MIB = 20 * MIB
MODEL = "llama-3.1-nemotron-70b"


def run_schedule(args):
    r = subprocess.run([sys.executable, "schedule.py", "build", *args], cwd=KV,
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"schedule.py failed: {r.stderr[-2000:]}\n{r.stdout[-1000:]}")
    return r


class TestNemotronGeometry(unittest.TestCase):
    def test_tp4_256_token_rank_object_is_20_mib(self):
        self.assertEqual(kv_bytes_per_token(MODEL, 2), 320 * 1024)
        self.assertEqual(object_bytes(MODEL, 256, tp=4), OBJECT_20MIB)
        self.assertEqual(object_bytes(MODEL, 256, tp=4) % MIB, 0)

    def test_dram_400_gib_holds_20480_rank_objects(self):
        self.assertEqual((400 * 1024 ** 3) // OBJECT_20MIB, 20480)

    def test_model_is_registered(self):
        import models
        self.assertIn(MODEL, models.MODELS)


class TestDramDefaultUnchanged(unittest.TestCase):
    def test_host_dram_usable_frac_is_075(self):
        self.assertEqual(vnodes.HOST_DRAM_USABLE_FRAC, 0.75)

    def test_default_dram_formula_unchanged_without_override(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sched"
            run_schedule(["--trace", str(MINI), "--model", "mixtral-8x22b", "--gpu", "H100",
                          "--tp", "8", "--vnodes", "2", "--nodes", "1", "--out", str(out)])
            summary = json.loads((out / "summary.json").read_text())
            topo = summary["topology"]
            self.assertEqual(topo["host_dram_usable_frac"], 0.75)
            self.assertNotEqual(topo["dram_kv_gib_per_vnode"], 400.0)
            self.assertIn("75%", topo["dram_source"])
            self.assertNotIn("--dram-kv-gib", topo["dram_source"])


class TestC2WritePath(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_evict_chain_unlimited_shared_has_zero_deletes(self):
        sched = self.tmp / "sched"
        run_schedule(["--trace", str(MINI), "--model", MODEL, "--gpu", "B300",
                      "--tp", "4", "--vnodes", "2", "--nodes", "1",
                      "--hbm-kv-gib", "0.02", "--dram-kv-gib", "0.01",
                      "--shared-cap-gib", "0", "--preset", "evict-chain",
                      "--routing", "random", "--chunk-tokens", "256", "--seed", "42",
                      "--prefill-tps", "200000", "--decode-tps", "2000", "--out", str(sched)])
        summary = json.loads((sched / "summary.json").read_text())
        shared = summary["tiers"]["shared"]
        self.assertIsNone(shared["cap_GiB"])
        self.assertEqual(shared["ops_blocks"]["del"], 0)
        prefix = self.tmp / "plan"
        plan.compile_schedule(sched, prefix, protocol="posix", write_style="staged",
                              object_bytes=OBJECT_20MIB)
        man = json.loads(prefix.with_name(prefix.name + ".plan.json").read_text())
        self.assertEqual(man["ops"]["delete"], 0)

    def test_staged_plan_renames_tmp_objects(self):
        sched = self.tmp / "sched"
        run_schedule(["--trace", str(MINI), "--model", MODEL, "--gpu", "B300",
                      "--tp", "4", "--nodes", "1",
                      "--hbm-kv-gib", "0.02", "--dram-kv-gib", "0.01",
                      "--preset", "evict-chain",
                      "--prefill-tps", "200000", "--decode-tps", "2000", "--out", str(sched)])
        prefix = self.tmp / "staged"
        plan.compile_schedule(sched, prefix, protocol="posix", write_style="staged",
                              object_bytes=OBJECT_20MIB)
        ast = json.loads(prefix.with_name(prefix.name + ".ast.json").read_text())
        blob = json.dumps(ast)
        self.assertIn('"rename"', blob)
        self.assertIn('"ext": "tmp"', blob)
        man = json.loads(prefix.with_name(prefix.name + ".plan.json").read_text())
        self.assertEqual(man["write_style"], "staged")
        self.assertEqual(man["object_bytes"], OBJECT_20MIB)
        self.assertGreater(man["ops"]["put"], 0)
        self.assertEqual(man["ops"]["delete"], 0)


if __name__ == "__main__":
    unittest.main()
