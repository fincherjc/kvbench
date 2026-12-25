"""B300 + NFSv4.2 RDMA pNFS size-matched fidelity: geometry, preset, staged writes, unlimited cap."""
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
import schedule  # noqa: E402
import targets  # noqa: E402
import vnodes  # noqa: E402
from models import (TRACE_BLOCK_TOKENS, canonical_model, kv_bytes_per_token,  # noqa: E402
                    object_bytes)

MINI = HERE / "mini_trace.jsonl.gz"
MIB = 1024 * 1024
OBJECT_20MIB = 20 * MIB


def run_schedule(args):
    r = subprocess.run([sys.executable, "schedule.py", "build", *args], cwd=KV,
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"schedule.py failed: {r.stderr[-2000:]}\n{r.stdout[-1000:]}")
    return r


def read_meta(out):
    return json.loads(next(Path(out).glob("node*.jsonl")).read_text().splitlines()[0])["meta"]


class TestNemotronGeometry(unittest.TestCase):
    def test_alias_and_kv_bytes(self):
        self.assertEqual(canonical_model("nemotron-70b"), "llama-3.1-nemotron-70b")
        self.assertEqual(canonical_model("nvidia/Llama-3.1-Nemotron-70B-Instruct-HF"),
                         "llama-3.1-nemotron-70b")
        self.assertEqual(kv_bytes_per_token("llama-3.1-nemotron-70b"), 320 * 1024)

    def test_tp4_256_token_rank_object_is_20_mib(self):
        # 256 tokens x 320 KiB/token = 80 MiB whole chunk; TP=4 stores four 20 MiB rank objects.
        whole = kv_bytes_per_token("llama-3.1-nemotron-70b") * 256
        self.assertEqual(whole, 80 * MIB)
        obj = object_bytes("llama-3.1-nemotron-70b", 256, 4)
        self.assertEqual(obj, OBJECT_20MIB)
        self.assertEqual(obj % MIB, 0, "O_DIRECT / 1 MiB rsize-wsize alignment")
        self.assertEqual(whole // 4, obj)

    def test_dram_400_gib_holds_20480_rank_objects(self):
        self.assertEqual(int(400 * (1024 ** 3) // OBJECT_20MIB), 20480)


class TestB300C2Preset(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, name, *extra):
        out = self.tmp / name
        run_schedule(["--trace", str(MINI), "--replay-preset", "b300-c2", "--nodes", "1",
                      "--prefill-tps", "200000", "--decode-tps", "2000", "--out", str(out), *extra])
        summary = json.loads((out / "summary.json").read_text())
        return read_meta(out), summary, out

    def test_preset_matches_c2_tier_and_io_geometry(self):
        meta, summary, _ = self.build("c2")
        self.assertEqual(meta["model"], "llama-3.1-nemotron-70b")
        self.assertEqual(meta["gpu"], "B300")
        self.assertEqual(meta["tp"], 4)
        self.assertEqual(meta["hbm_kv_gib"], 800.0)
        self.assertEqual(meta["dram_kv_gib"], 400.0)
        self.assertEqual(meta["tiers"], "shared")
        self.assertEqual(meta["shared_cap_gib"], 0)
        self.assertEqual(meta["preset"], "evict-chain")
        self.assertEqual(meta["write_policy"], "writeback")
        self.assertEqual(meta["routing"], "random")
        self.assertEqual(meta["chunk_tokens"], 256)
        self.assertEqual(meta["seed"], 42)
        self.assertEqual(meta["replay_preset"], "b300-c2")
        self.assertEqual(meta["object_bytes"], OBJECT_20MIB)
        self.assertEqual(meta["objects_per_block_per_rank"], TRACE_BLOCK_TOKENS // 256)
        self.assertEqual(meta["topology"]["vnodes"], 2)
        self.assertEqual(meta["topology"]["dram_kv_gib_per_vnode"], 400.0)
        self.assertIn("--dram-kv-gib", meta["topology"]["dram_source"])
        shared = summary["tiers"]["shared"]
        self.assertIsNone(shared["cap_GiB"])
        self.assertEqual(shared["ops_blocks"]["del"], 0)
        self.assertEqual(summary["tiers"]["shared"]["evict_blocks_per_s"], 0)

    def test_explicit_flag_overrides_preset(self):
        meta, _, _ = self.build("ovr", "--tp", "8", "--dram-kv-gib", "256")
        self.assertEqual(meta["tp"], 8)
        self.assertEqual(meta["object_bytes"], object_bytes("llama-3.1-nemotron-70b", 256, 8))
        self.assertEqual(meta["dram_kv_gib"], 256.0)

    def test_default_dram_formula_unchanged_without_override(self):
        # HOST_DRAM_USABLE_FRAC stays 0.75; --dram-kv-gib is still the only unclipped override.
        self.assertEqual(vnodes.HOST_DRAM_USABLE_FRAC, 0.75)
        out = self.tmp / "formula"
        run_schedule(["--trace", str(MINI), "--model", "llama-3.1-nemotron-70b", "--gpu", "B300",
                      "--tp", "4", "--vnodes", "2", "--nodes", "1", "--hbm-kv-gib", "800",
                      "--prefill-tps", "200000", "--decode-tps", "2000", "--tiers", "shared",
                      "--out", str(out)])
        meta = read_meta(out)
        want = vnodes.default_dram_kv(4, {"host_dram_gib_per_8gpu": 2048.0, "name": "B300"}, 800)
        self.assertEqual(meta["dram_kv_gib"], want["dram_kv_gib_per_vnode"])
        self.assertNotEqual(meta["dram_kv_gib"], 400.0)


class TestC2WritePath(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_evict_chain_unlimited_shared_has_zero_deletes(self):
        out = self.tmp / "sched"
        run_schedule(["--trace", str(MINI), "--replay-preset", "b300-c2", "--nodes", "1",
                      "--hbm-kv-gib", "0.02", "--dram-kv-gib", "0.01",
                      "--prefill-tps", "200000", "--decode-tps", "2000", "--out", str(out)])
        recs = []
        for fp in Path(out).glob("node*.jsonl"):
            recs += [json.loads(l) for l in fp.read_text().splitlines()[1:] if l.strip()]
        self.assertTrue(recs)
        self.assertEqual(sum(len(r["del_shared"]) for r in recs), 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertGreater(summary["tiers"]["shared"]["ops_blocks"]["put"], 0)

    def test_write_through_puts_sooner_than_evict_chain(self):
        common = ["--trace", str(MINI), "--model", "tiny-test", "--gpu", "H100", "--tp", "2",
                  "--vnodes", "2", "--nodes", "1", "--hbm-kv-gib", "0.02", "--dram-kv-gib", "0.02",
                  "--tiers", "shared", "--shared-cap-gib", "0", "--routing", "random",
                  "--prefill-tps", "200000", "--decode-tps", "2000", "--seed", "42"]
        wt, ec = self.tmp / "wt", self.tmp / "ec"
        run_schedule([*common, "--preset", "write-through", "--out", str(wt)])
        run_schedule([*common, "--preset", "evict-chain", "--out", str(ec)])
        sw = json.loads((wt / "summary.json").read_text())["tiers"]["shared"]
        se = json.loads((ec / "summary.json").read_text())["tiers"]["shared"]
        self.assertGreater(sw["ops_blocks"]["put"], se["ops_blocks"]["put"])

    def test_staged_plan_renames_tmp_objects(self):
        sched = self.tmp / "sched"
        run_schedule(["--trace", str(MINI), "--replay-preset", "b300-c2", "--nodes", "1",
                      "--hbm-kv-gib", "0.02", "--dram-kv-gib", "0.01",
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


class TestPnfsTarget(unittest.TestCase):
    def test_c2_mount_options(self):
        cfg = targets.load("nfs-rdma-pnfs")
        opts = cfg["MOUNT_OPTS"]
        for token in ("vers=4.2", "proto=rdma", "port=20049", "nconnect=1",
                      "rsize=1048576", "wsize=1048576", "hard"):
            self.assertIn(token, opts)
        self.assertNotIn("lookupcache=", opts)
        self.assertNotIn("actimeo=", opts)
        self.assertEqual(cfg["FS_DIRECT"], "1")
        self.assertEqual(cfg["MOUNT_POINT"], "/mnt/pnfs")
        self.assertIn("nconnect=1", targets.load("nfs-rdma")["MOUNT_OPTS"])


if __name__ == "__main__":
    unittest.main()
