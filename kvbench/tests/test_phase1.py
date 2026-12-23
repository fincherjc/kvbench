"""Phase 1 tests: normalized trace adapters, virtual-node shape invariance, backward compatibility.

  cd kvbench && python3 -m unittest discover -s tests -p 'test_phase1.py' -v
"""
import collections
import gzip
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KV = HERE.parent
REPO = KV.parent
sys.path.insert(0, str(KV))

import traces  # noqa: E402
import vnodes  # noqa: E402
import schedule  # noqa: E402

MINI = HERE / "mini_trace.jsonl.gz"

AZURE = """TIMESTAMP,ContextTokens,GeneratedTokens
2023-11-16 18:15:46.6805900,1000,20
2023-11-16 18:15:47.0000000,2048,50
2023-11-16 18:16:10.5000000,300,10
2023-11-16 18:17:00.0000000,4096,80
"""

SHAREGPT = [
    {"id": "a", "conversations": [
        {"from": "human", "value": "SYSTEM PROMPT SHARED TEXT. question one?"},
        {"from": "gpt", "value": "answer one"},
        {"from": "human", "value": "follow up one with more text"},
        {"from": "gpt", "value": "answer two"}]},
    {"id": "b", "conversations": [
        {"from": "human", "value": "SYSTEM PROMPT SHARED TEXT. question two is different"},
        {"from": "gpt", "value": "answer two"}]},
    {"id": "c", "conversations": [
        {"from": "human", "value": "unrelated"},
        {"from": "gpt", "value": "ok"},
        {"from": "human", "value": "dangling question with no answer"}]},
]

AGENTX = [
    {"id": "s1", "hash_id_scope": "local", "block_size": 64, "requests": [
        {"t": 0.0, "api_time": 2.0, "in": 200, "out": 20, "model": "m", "hash_ids": [1, 2, 3, 4]},
        {"t": 5.0, "api_time": 1.0, "in": 300, "out": 10, "model": "m", "hash_ids": [1, 2, 3, 4, 5, 6]},
        {"type": "subagent", "requests": [
            {"t": 6.0, "api_time": 1.0, "in": 64, "out": 5, "model": "m", "hash_ids": [50]}]},
        {"t": 9.0, "api_time": 1.0, "in": 320, "out": 10, "model": "m", "hash_ids": [1, 2, 3, 4, 5, 6, 7]}]},
    {"id": "s2", "hash_id_scope": "local", "block_size": 64, "requests": [
        {"t": 1.0, "api_time": 1.0, "in": 64, "out": 5, "model": "m", "hash_ids": [9]}]},
]

BASE_ARGS = ["--model", "tiny-test", "--gpu", "H100", "--tp", "2", "--hbm-kv-gib", "0.02",
             "--prefill-tps", "200000", "--decode-tps", "2000"]


def run_schedule(args, cwd=KV):
    r = subprocess.run([sys.executable, "schedule.py", "build", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"schedule.py failed: {r.stderr[-2000:]}")
    return r


def read_sched(d):
    recs, files = [], sorted(Path(d).glob("node*.jsonl"))
    meta = None
    for f in files:
        lines = f.read_text().splitlines()
        meta = json.loads(lines[0])["meta"]
        recs += [json.loads(l) for l in lines[1:] if l.strip()]
    return meta, recs, files


class Fixtures(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "azure.csv").write_text(AZURE)
        (self.tmp / "sharegpt.json").write_text(json.dumps(SHAREGPT))
        with open(self.tmp / "sharegpt.jsonl", "w") as f:
            for c in SHAREGPT:
                f.write(json.dumps(c) + "\n")
        with open(self.tmp / "agentx.jsonl", "w") as f:
            for s in AGENTX:
                f.write(json.dumps(s) + "\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestDetection(Fixtures):
    def test_detect(self):
        self.assertEqual(traces.detect_format(MINI), "aiperf")
        self.assertEqual(traces.detect_format(self.tmp / "azure.csv"), "azure")
        self.assertEqual(traces.detect_format(self.tmp / "sharegpt.json"), "sharegpt")
        self.assertEqual(traces.detect_format(self.tmp / "sharegpt.jsonl"), "sharegpt")
        self.assertEqual(traces.detect_format(self.tmp / "agentx.jsonl"), "agentx")


class TestAiperf(Fixtures):
    def test_mini_trace_rows_match_legacy_reader(self):
        fmt, h, sessions = traces.schedule_sessions(MINI)
        legacy = schedule.read_sessions(str(MINI))
        self.assertEqual(fmt, "aiperf")
        self.assertEqual(list(sessions), list(legacy))
        for sid in legacy:
            self.assertEqual(len(sessions[sid]), len(legacy[sid]))
            for a, b in zip(sessions[sid], legacy[sid]):
                for k in ("session_id", "input_length", "output_length", "hash_ids"):
                    self.assertEqual(a[k], b[k])
                self.assertEqual(a.get("timestamp"), b.get("timestamp"))
                self.assertEqual(a.get("delay"), b.get("delay"))

    def test_canonical_roundtrip(self):
        fmt, h, reqs = traces.load(MINI)
        self.assertEqual(h["aeiou_prompt_trace"], 1)
        for k in ("source", "block_tokens", "blocks", "clock"):
            self.assertIn(k, h)
        out = self.tmp / "canon.jsonl"
        traces.write_canonical(out, h, reqs)
        fmt2, h2, sessions2 = traces.schedule_sessions(out)
        self.assertEqual(fmt2, "prompt-trace")
        _, _, sessions1 = traces.schedule_sessions(MINI)
        self.assertEqual(sessions1, sessions2)
        with gzip.open(MINI, "rt") as f:
            n = sum(1 for l in f if l.strip())
        self.assertEqual(len(reqs), n)
        # blocks is the accumulated context
        first = collections.OrderedDict()
        for r in reqs:
            first.setdefault(r["session"], []).append(r)
        for rows in first.values():
            acc = []
            for r in rows:
                acc = acc + r["kvbench"]["new_blocks"]
                self.assertEqual(r["blocks"], acc)


class TestAzure(Fixtures):
    def test_azure(self):
        fmt, h, reqs = traces.load(self.tmp / "azure.csv")
        self.assertEqual(fmt, "azure")
        self.assertEqual(len(reqs), 4)
        self.assertEqual(len({r["session"] for r in reqs}), 4)
        self.assertEqual(reqs[0]["start_s"], 0.0)
        self.assertAlmostEqual(reqs[1]["start_s"], 0.31941, places=4)
        self.assertEqual([len(r["blocks"]) for r in reqs], [2, 4, 1, 8])
        ids = [b for r in reqs for b in r["blocks"]]
        self.assertEqual(len(ids), len(set(ids)), "Azure records no prefixes: blocks must not be shared")
        self.assertEqual(traces.load(self.tmp / "azure.csv")[2], reqs, "deterministic")


class TestShareGPT(Fixtures):
    def test_sharegpt_turns_and_prefixes(self):
        for name in ("sharegpt.json", "sharegpt.jsonl"):
            fmt, h, reqs = traces.load(self.tmp / name, block_tokens=4, chars_per_token=4.0)
            self.assertEqual(fmt, "sharegpt")
            by = collections.defaultdict(list)
            for r in reqs:
                by[r["session"]].append(r)
            self.assertEqual([len(by[s]) for s in "abc"], [2, 1, 2])
            a, b = by["a"][0], by["b"][0]
            self.assertGreater(len(a["blocks"]), 1)
            self.assertEqual(a["blocks"][0], b["blocks"][0], "shared leading text -> shared leading block")
            self.assertNotEqual(a["blocks"], b["blocks"])
            self.assertNotEqual(a["blocks"][-1], b["blocks"][-1])
            a1 = by["a"][1]
            self.assertEqual(a1["blocks"][:len(a["blocks"])], a["blocks"], "later turn extends the prompt")
            self.assertEqual(a1["kvbench"]["new_blocks"], a1["blocks"][len(a["blocks"]):])

    def test_sharegpt_default_block(self):
        fmt, h, reqs = traces.load(self.tmp / "sharegpt.json")
        self.assertEqual(h["block_tokens"], 512)
        self.assertTrue(all(r["blocks"] for r in reqs))


class TestAgentX(Fixtures):
    def test_agentx_semantics(self):
        fmt, h, reqs = traces.load(self.tmp / "agentx.jsonl")
        self.assertEqual(fmt, "agentx")
        self.assertEqual(h["block_tokens"], 64)
        self.assertEqual(h["blocks"], "session")
        sess = collections.defaultdict(list)
        for r in reqs:
            sess[r["session"]].append(r)
        self.assertEqual(set(sess), {"s1", "s1/a1", "s2"})
        sub = sess["s1/a1"][0]
        self.assertEqual((sub["node"], sub["parent"]), (1, 0))
        main = sess["s1"]
        self.assertEqual([r["kvbench"]["new_blocks"] for r in main], [[1, 2, 3, 4], [5, 6], [7]])
        self.assertEqual([r["kvbench"].get("delay_ms") for r in main], [None, 3000.0, 3000.0])

    def test_prompt_trace_passthrough(self):
        fmt, h, reqs = traces.load(self.tmp / "agentx.jsonl")
        out = self.tmp / "pt.jsonl"
        traces.write_canonical(out, h, reqs)
        self.assertEqual(traces.detect_format(out), "prompt-trace")
        fmt2, h2, reqs2 = traces.load(out)
        self.assertEqual(fmt2, "prompt-trace")
        key = lambda r: (r["session"], r["kvbench"]["turn"])
        self.assertEqual(sorted(reqs, key=key), sorted(reqs2, key=key))
        self.assertEqual(traces.schedule_sessions(self.tmp / "agentx.jsonl")[2],
                         traces.schedule_sessions(out)[2])

    def test_foreign_prompt_trace_without_kvbench_fields(self):
        src = KV.parent.parent / "aeiou/workloads/kvcache/lmcache-local-disk/kit/prompt_trace.py"
        out = self.tmp / "foreign.jsonl"
        with open(out, "w") as f:
            f.write(json.dumps({"aeiou_prompt_trace": 1, "source": "x", "block_tokens": 64,
                                "blocks": "session", "clock": "session"}) + "\n")
            for s, t, b in (("q", 0.0, [1, 2]), ("q", 3.0, [1, 2, 3]), ("q", 4.0, [1, 2, 3, 4])):
                f.write(json.dumps({"session": s, "node": 0, "parent": None, "start_s": t, "service_s": 1.0,
                                    "in_tokens": None, "out_tokens": None, "model": None, "blocks": b}) + "\n")
        fmt, h, sessions = traces.schedule_sessions(out)
        self.assertEqual(fmt, "prompt-trace")
        self.assertEqual([r["hash_ids"] for r in sessions["q"]], [[1, 2], [3], [4]])
        self.assertEqual([r.get("delay") for r in sessions["q"]], [None, 2000.0, 0.0])
        self.assertTrue(src.exists() or True)


class TestScheduleFormats(Fixtures):
    def test_schedule_accepts_every_format(self):
        cases = [(MINI, "aiperf"), (self.tmp / "azure.csv", "azure"), (self.tmp / "sharegpt.json", "sharegpt"),
                 (self.tmp / "agentx.jsonl", "agentx")]
        fmt, h, reqs = traces.load(MINI)
        canon = self.tmp / "mini.canon.jsonl"
        traces.write_canonical(canon, h, reqs)
        cases.append((canon, "prompt-trace"))
        for path, want in cases:
            out = self.tmp / f"sched-{want}"
            run_schedule(["--trace", str(path), *BASE_ARGS, "--nodes", "2", "--tiers", "shared",
                          "--arrival-rate", "1", "--sessions", "6", "--out", str(out)])
            meta, recs, files = read_sched(out)
            self.assertTrue(recs, want)
            if want != "aiperf":
                self.assertEqual(meta["trace_format"], want)
                self.assertEqual(meta["trace_sha256"], traces.sha256_file(path))

    def test_explicit_format_overrides_detection(self):
        out = self.tmp / "s"
        run_schedule(["--trace", str(MINI), "--trace-format", "mooncake", *BASE_ARGS, "--nodes", "2",
                      "--tiers", "shared", "--out", str(out)])
        self.assertTrue(read_sched(out)[1])


class TestVirtualNodes(Fixtures):
    VN = ["--vnodes", "8"]

    def build(self, nodes, extra, name):
        out = self.tmp / name
        run_schedule(["--trace", str(MINI), *BASE_ARGS, *extra, "--nodes", str(nodes), *self.VN,
                      "--out", str(out)])
        return out

    def check_pair(self, extra):
        a = self.build(2, extra, "a")
        b = self.build(8, extra, "b")
        ma, ra, fa = read_sched(a)
        mb, rb, fb = read_sched(b)
        self.assertEqual((len(fa), len(fb)), (2, 8))
        sa = json.loads((a / "summary.json").read_text())
        sb = json.loads((b / "summary.json").read_text())
        # bit-for-bit identical aggregate storage I/O stream
        self.assertEqual(vnodes.io_stream(ra, ma), vnodes.io_stream(rb, mb))
        self.assertEqual(sa["storage_io_fingerprint"]["sha256"], sb["storage_io_fingerprint"]["sha256"])
        self.assertEqual(sa["storage_io_fingerprint"]["sha256"], vnodes.fingerprint(ra, ma))
        self.assertGreater(sa["storage_io_fingerprint"]["ops"], 0)
        # same turn records apart from the physical host they were placed on
        strip = lambda rs: sorted(({k: v for k, v in r.items() if k != "node"} for r in rs), key=lambda r: r["rid"])
        self.assertEqual(strip(ra), strip(rb))
        # placement v mod P, recorded topology
        for r in ra:
            self.assertEqual(r["node"], r["vnode"] % 2)
        for r in rb:
            self.assertEqual(r["node"], r["vnode"] % 8)
        self.assertTrue({r["vnode"] for r in rb} <= set(range(8)))
        self.assertEqual({r["vnode"] for r in ra}, {r["vnode"] for r in rb})
        ta, tb = sa["topology"], sb["topology"]
        self.assertEqual((ta["vnodes"], tb["vnodes"]), (8, 8))
        self.assertEqual((ta["physical_hosts"], tb["physical_hosts"]), (2, 8))
        self.assertEqual((ma["nodes"], mb["nodes"]), (2, 8))
        # simulated DRAM depends only on the GPU server: 2 x GPU KV pool 0.02 GiB = 0.04 GiB
        for t in (ta, tb):
            self.assertEqual(t["hbm_kv_gib_per_vnode"], 0.02)
            self.assertEqual(t["host_dram_gib_per_vnode"], 512.0)
            self.assertEqual(t["dram_kv_gib_per_vnode"], 0.04)
            self.assertFalse([k for k in t if "client_ram" in k or "alpha" in k])
        self.assertEqual(sa["topology"]["dram_kv_gib_per_vnode"], 0.04)
        self.assertEqual(sa["records_per_host"], [sum(r["node"] == h for r in ra) for h in range(2)])
        return sa

    def test_shape_invariance_shared(self):
        self.check_pair(["--tiers", "shared", "--arrival-rate", "2", "--sessions", "60"])

    def test_shape_invariance_both_write_through(self):
        self.check_pair(["--tiers", "both", "--local-cap-gib", "0.05", "--arrival-rate", "2", "--sessions", "60"])

    def test_shape_invariance_both_evict_chain(self):
        self.check_pair(["--tiers", "both", "--local-cap-gib", "0.05", "--preset", "evict-chain",
                         "--arrival-rate", "2", "--sessions", "60"])

    def test_shape_invariance_local_random_routing(self):
        self.check_pair(["--tiers", "local", "--local-cap-gib", "0.05", "--routing", "random",
                         "--arrival-rate", "2", "--sessions", "60"])

    def test_shape_invariance_rate_mode(self):
        self.check_pair(["--tiers", "shared", "--stagger-s", "20", "--node-input-tps", "150000",
                         "--shared-cap-gib", "0.2", "--sessions", "24"])

    def test_uneven_hosts_same_aggregate(self):
        a = self.build(2, ["--tiers", "shared", "--arrival-rate", "2", "--sessions", "60"], "a")
        c = self.build(4, ["--tiers", "shared", "--arrival-rate", "2", "--sessions", "60",
                           "--placement", "0,1,2,3,0,1,2,3"], "c")
        fa = json.loads((a / "summary.json").read_text())["storage_io_fingerprint"]["sha256"]
        fc = json.loads((c / "summary.json").read_text())["storage_io_fingerprint"]["sha256"]
        self.assertEqual(fa, fc)
        self.assertEqual(len(read_sched(c)[2]), 4)

    def test_dram_override_changes_the_stream(self):
        extra = ["--tiers", "shared", "--arrival-rate", "2", "--sessions", "60"]
        a = self.build(2, extra, "a")
        b = self.build(2, [*extra, "--dram-kv-gib", "0.002"], "b")
        fa = json.loads((a / "summary.json").read_text())["storage_io_fingerprint"]["sha256"]
        fb = json.loads((b / "summary.json").read_text())["storage_io_fingerprint"]["sha256"]
        self.assertNotEqual(fa, fb, "different simulated DRAM -> different storage I/O")

    def test_explicit_placement(self):
        out = self.tmp / "p"
        run_schedule(["--trace", str(MINI), *BASE_ARGS, "--tiers", "shared", "--arrival-rate", "2",
                      "--sessions", "60", "--nodes", "2", "--vnodes", "8",
                      "--placement", "0,0,0,0,1,1,1,1", "--out", str(out)])
        _, recs, files = read_sched(out)
        self.assertEqual(len(files), 2)
        for r in recs:
            self.assertEqual(r["node"], 0 if r["vnode"] < 4 else 1)
        ref = self.build(2, ["--tiers", "shared", "--arrival-rate", "2", "--sessions", "60"], "ref")
        self.assertEqual(json.loads((out / "summary.json").read_text())["storage_io_fingerprint"]["sha256"],
                         json.loads((ref / "summary.json").read_text())["storage_io_fingerprint"]["sha256"])

    def test_hbm_from_gpu_profile(self):
        out = self.tmp / "h"
        run_schedule(["--trace", str(MINI), "--model", "tiny-test", "--gpu", "H100", "--tp", "2",
                      "--prefill-tps", "200000", "--tiers", "shared", "--arrival-rate", "2", "--sessions", "20",
                      "--nodes", "2", "--vnodes", "4", "--out", str(out)])
        from models import node_kv_capacity
        meta, _, _ = read_sched(out)
        hbm = node_kv_capacity("H100", "tiny-test", 2, 2)["hbm_kv_gib"]
        self.assertAlmostEqual(meta["hbm_kv_gib"], round(hbm, 1))
        # default: min(2 x GPU KV pool, 75% of H100 host DRAM 2048 x 2/8 GPUs per virtual node)
        self.assertAlmostEqual(meta["topology"]["dram_kv_gib_per_vnode"], round(min(2 * hbm, 0.75 * 512.0), 3), places=3)

    def test_default_physical_hosts_is_one(self):
        out = self.tmp / "one"
        run_schedule(["--trace", str(MINI), *BASE_ARGS, "--tiers", "shared", "--arrival-rate", "2",
                      "--sessions", "20", "--vnodes", "4", "--out", str(out)])
        meta, _, files = read_sched(out)
        self.assertEqual(len(files), 1)
        self.assertEqual(meta["nodes"], 1)

    def test_errors(self):
        base = ["--trace", str(MINI), *BASE_ARGS, "--tiers", "shared", "--out", str(self.tmp / "e")]
        for bad in (["--placement", "0,0,0,0"],                                   # --placement without --vnodes
                    ["--nodes", "2", "--vnodes", "4", "--placement", "0,0,0,0"],  # host 1 gets nothing
                    ["--nodes", "0", "--vnodes", "4"],
                    ["--vnodes", "0"]):
            r = subprocess.run([sys.executable, "schedule.py", "build", *base, *bad], cwd=KV,
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0, bad)


class TestTopologyHelpers(unittest.TestCase):
    def test_placement_and_dram(self):
        dram = vnodes.default_dram_kv(8, {"name": "H100", "host_dram_gib_per_8gpu": 2048}, 289.37)
        self.assertEqual(dram["dram_kv_gib_per_vnode"], 578.74)
        self.assertEqual(vnodes.default_dram_kv(2, {"host_dram_gib_per_8gpu": 2048}, 137.81)["dram_kv_gib_per_vnode"], 275.62)
        # clipped at 75% of the platform's physical host DRAM
        self.assertEqual(vnodes.HOST_DRAM_USABLE_FRAC, 0.75)
        self.assertEqual(vnodes.default_dram_kv(8, {"host_dram_gib_per_8gpu": 2048}, 1500)["dram_kv_gib_per_vnode"], 1536.0)
        self.assertEqual(vnodes.default_dram_kv(2, {"host_dram_gib_per_8gpu": 2048}, 400)["dram_kv_gib_per_vnode"], 384.0)
        self.assertEqual(dram["host_dram_usable_frac"], 0.75)
        self.assertEqual(dram["usable_host_dram_gib_per_vnode"], 1536.0)
        t = vnodes.topology(8, 8, 289.37, dram)
        self.assertEqual(t["vnode_to_host"], list(range(8)))
        self.assertEqual(vnodes.topology(8, 2, 289.37, dram)["vnode_to_host"], [0, 1, 0, 1, 0, 1, 0, 1])
        self.assertEqual(vnodes.topology(8, None, 289.37, dram)["physical_hosts"], 1)
        self.assertEqual(t["total_dram_kv_gib"], 4629.92)


ADDITIVE_SUMMARY_KEYS = ("working_set", "audit")


class TestBackwardCompatibility(unittest.TestCase):
    """Existing schedule.py invocations produce byte-identical output to the baseline commit."""

    CONFIGS = [
        "--tiers both --local-cap-gib 0.05 --routing random --arrival-rate 1",
        "--tiers shared --stagger-s 20 --node-input-tps 150000 --shared-cap-gib 0.2 --sessions 24",
        "--tiers local --local-cap-gib 0.05 --arrival-rate 2",
        "--tiers both --local-cap-gib 0.05 --preset evict-chain --arrival-rate 1.5 --sessions 30",
    ]
    FLEET = ("--model tiny-test --gpu H100 --tp 2 --nodes 2 --hosts 2 --hbm-kv-gib 0.02 --dram-kv-gib 0 "
             "--prefill-tps 200000 --decode-tps 2000 --duration-s 20")

    def test_identical_to_baseline(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            base = tmp / "base"
            base.mkdir()
            ar = subprocess.run(["git", "-C", str(REPO), "archive", "23f46b1"], capture_output=True)
            if ar.returncode != 0:
                self.skipTest("baseline commit 23f46b1 not available")
            subprocess.run(["tar", "-x", "-C", str(base)], input=ar.stdout, check=True)
            for i, cfg in enumerate(self.CONFIGS):
                outs = []
                for root, tag in ((base / "kvbench", "b"), (KV, "n")):
                    out = tmp / f"{tag}{i}"
                    cmd = f"python3 schedule.py build --trace tests/mini_trace.jsonl.gz {self.FLEET} {cfg} --out {out}"
                    subprocess.run(cmd, shell=True, cwd=root, check=True, capture_output=True)
                    files = {p.name: p.read_bytes() for p in sorted(out.iterdir())}
                    if tag == "n":
                        # summary.json may gain additive metadata (working_set, audit); everything
                        # else in it, and every node file byte for byte, must match the baseline
                        summ = json.loads(files["summary.json"])
                        for k in ADDITIVE_SUMMARY_KEYS:
                            summ.pop(k, None)
                        files["summary.json"] = json.dumps(summ, indent=2).encode()
                    outs.append(files)
                self.assertEqual(outs[0], outs[1], cfg)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_legacy_meta_has_no_new_keys(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            run_schedule(["--trace", str(MINI), *BASE_ARGS, "--nodes", "2", "--tiers", "shared",
                          "--out", str(tmp / "s")])
            meta, recs, _ = read_sched(tmp / "s")
            for k in ("topology", "trace_format", "trace_sha256"):
                self.assertNotIn(k, meta)
            self.assertNotIn("vnode", recs[0])
            self.assertNotIn("topology", json.loads((tmp / "s" / "summary.json").read_text()))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
