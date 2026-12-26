"""Unified s3-rdma target: transport selection, precedence, and aeiou command construction."""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
KV = HERE.parent
sys.path.insert(0, str(KV))

import plan  # noqa: E402
import runner  # noqa: E402
import targets  # noqa: E402

MODES = ("rdma", "hipobj", "verbs")


class TestS3Rdma(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": os.environ.get("PATH", ""),
            "SHARED_TARGET": "s3-rdma",
            "S3_BUCKET": "bucket",
            "S3_ENDPOINT": "http://objects.example.local",
            "KVBENCH_RESULTS": str(self.tmp / "results"),
        }, clear=True))
        self.calls = []
        self.enterContext(mock.patch.object(runner, "find_aeiou_bin", return_value=Path("aeiou")))
        sampler = self.enterContext(mock.patch.object(runner.headroom_mod, "HeadroomSampler"))
        sampler.return_value.start.return_value.stop.return_value = {}
        self.enterContext(mock.patch.object(runner.headroom_mod, "evaluate_headroom",
                                            return_value={"passed": True, "tripped": []}))
        self.enterContext(mock.patch.object(runner.headroom_mod, "sample_clock_offset", return_value={}))
        self.enterContext(mock.patch.object(runner.subprocess, "run", side_effect=self.fake_run))

    def fake_run(self, cmd, **kw):
        self.calls.append((list(cmd), dict(kw.get("env") or {})))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def ceiling(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()):
            rc = runner.main(["ceiling", "--out", str(self.tmp / "ceiling"),
                              "--results-prefix", str(self.tmp / "ceil"), "--target", "s3-rdma", *extra])
        self.assertEqual(rc, 0)
        return self.calls[-1]

    def host(self, *extra):
        def compile_schedule(schedule, prefix, **kw):
            prefix = Path(prefix)
            ast = {"namespaces": {"kv_shared": {"protocol": kw["protocol"]}}}
            Path(str(prefix) + ".ast.json").write_text(json.dumps(ast))
            p = {"ast": prefix.name + ".ast.json", "mode": "synthetic", "ops": 0, "speedup": 1,
                 "prefill": None, "lanes": 1, "tiers": ["shared"]}
            Path(str(prefix) + ".plan.json").write_text(json.dumps(p))
            return p

        with mock.patch.object(plan, "compile_schedule", side_effect=compile_schedule), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = runner.main(["host", "--schedule", str(self.tmp), "--node", "0",
                              "--out", str(self.tmp / "host"), *extra])
        self.assertEqual(rc, 0)
        return self.calls[-1]

    def mode(self, cmd):
        return cmd[cmd.index("--s3") + 1]

    def test_default_and_each_environment_selection(self):
        cfg = targets.load("s3-rdma")
        self.assertEqual((cfg["BACKEND"], cfg["S3_MODE"]), ("s3rdma", "rdma"))
        for mode in MODES:
            with self.subTest(mode=mode):
                os.environ["S3_MODE"] = mode
                os.environ["CUOBJ_ENV_PATH_JSON"] = "/config/client.json"
                cfg = targets.load("s3-rdma")
                self.assertEqual(cfg["S3_MODE"], mode)
                self.assertEqual(targets.describe(cfg)["S3_MODE"], mode)
                _, env, selected = runner.host_endpoints("t")
                self.assertEqual(selected, mode)
                self.assertEqual("CUOBJ_ENV_PATH_JSON" in env, mode == "rdma")
                del os.environ["CUOBJ_ENV_PATH_JSON"]
                for call in (self.host, self.ceiling):
                    cmd, env = call()
                    self.assertEqual(self.mode(cmd), mode)
                    self.assertEqual(env["AWS_ENDPOINT_URL"], "http://objects.example.local")
                    self.assertIn("--object-direct-put", cmd)
                os.environ["S3_RDMA_ENDPOINT"] = "http://rdma.example.local"
                _, env, _ = runner.host_endpoints("t")
                self.assertEqual(env["AWS_ENDPOINT_URL"], "http://rdma.example.local")
                del os.environ["S3_RDMA_ENDPOINT"]

    def test_cli_overrides_environment_and_target(self):
        for i, mode in enumerate(MODES):
            with self.subTest(mode=mode):
                os.environ["S3_MODE"] = MODES[(i + 1) % len(MODES)]
                for call in (self.host, self.ceiling):
                    cmd, _ = call("--s3", mode)
                    self.assertEqual(self.mode(cmd), mode)

    def test_default_commands_and_plain_s3(self):
        for call in (self.host, self.ceiling):
            cmd, _ = call()
            self.assertEqual(self.mode(cmd), "rdma")
        os.environ["SHARED_TARGET"] = "s3"
        cmd, _ = self.host()
        self.assertEqual(self.mode(cmd), "async")

    def test_invalid_rdma_mode_is_rejected(self):
        for bad in ("unknown", "async"):
            os.environ["S3_MODE"] = bad
            with self.assertRaises(SystemExit):
                runner.host_endpoints("t")
            with self.assertRaises(SystemExit):
                self.ceiling()
        # An explicit CLI selection still takes precedence.
        cmd, _ = self.host("--s3", "verbs")
        self.assertEqual(self.mode(cmd), "verbs")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.host("--s3", "unknown")

    def test_controller_forwards_selection(self):
        cluster = self.tmp / "cluster.env"
        cluster.write_text("HOSTS=(client-0)\n")
        env = dict(os.environ, CLUSTER_ENV=str(cluster), LOCAL="1", S3_MODE="verbs",
                   AEIOU_RDMA_VERBS_TOKEN_TEMPLATE="{addr} {len}")
        r = REAL_RUN(["bash", "-c", 'source "$1/lib.sh"; target_env', "bash", str(KV)],
                     env=env, capture_output=True, text=True, check=True)
        forwarded = shlex.split(r.stdout)
        self.assertIn("S3_MODE=verbs", forwarded)
        self.assertIn("AEIOU_RDMA_VERBS_TOKEN_TEMPLATE={addr} {len}", forwarded)


REAL_RUN = subprocess.run

if __name__ == "__main__":
    unittest.main()
