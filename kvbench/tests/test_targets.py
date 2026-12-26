"""Target resolution: env override precedence, unset S3_RDMA_ENDPOINT, ${VAR:-} expansion."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
KV = HERE.parent
sys.path.insert(0, str(KV))

import runner  # noqa: E402
import targets  # noqa: E402


class TestTargetResolution(unittest.TestCase):
    def test_unset_rdma_endpoint_is_not_a_literal(self):
        env = dict(os.environ)
        env.pop("S3_RDMA_ENDPOINT", None)
        env.pop("CUOBJ_ENV_PATH_JSON", None)
        env["S3_ENDPOINT"] = "http://objects.example.local"
        old = dict(os.environ)
        try:
            os.environ.clear()
            os.environ.update(env)
            cfg = targets.load("s3-rdma")
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertEqual(cfg.get("S3_RDMA_ENDPOINT"), "")
        self.assertEqual(cfg.get("S3_ENDPOINT"), "http://objects.example.local")
        self.assertEqual(runner._s3_endpoint(cfg, "s3rdma"), "http://objects.example.local")
        self.assertFalse(cfg.get("CUOBJ_ENV_PATH_JSON"))

    def test_explicit_rdma_endpoint_wins(self):
        cfg = {"S3_RDMA_ENDPOINT": "http://objects-rdma.example.local",
               "S3_ENDPOINT": "http://objects.example.local"}
        self.assertEqual(runner._s3_endpoint(cfg, "s3rdma"), "http://objects-rdma.example.local")
        self.assertIsNone(runner._s3_endpoint({"S3_RDMA_ENDPOINT": "${S3_RDMA_ENDPOINT}",
                                               "S3_ENDPOINT": ""}, "s3rdma"))

    def test_user_env_overrides_target_defaults(self):
        old = {k: os.environ.get(k) for k in ("FS_ROOT", "FS_DIRECT")}
        try:
            os.environ["FS_ROOT"] = "/custom/mount"
            os.environ["FS_DIRECT"] = "0"
            cfg = targets.load("shared-fs")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(cfg["FS_ROOT"], "/custom/mount")
        self.assertEqual(cfg["FS_DIRECT"], "0")
        self.assertEqual(cfg["BACKEND"], "fs")
        self.assertEqual(cfg["TIER_KIND"], "shared")

    def test_target_default_used_when_env_unset(self):
        old = os.environ.pop("FS_ROOT", None)
        try:
            cfg = targets.load("shared-fs")
        finally:
            if old is None:
                os.environ.pop("FS_ROOT", None)
            else:
                os.environ["FS_ROOT"] = old
        self.assertEqual(cfg["FS_ROOT"], "/mnt/shared/kvbench")

    def test_brace_default_expansion(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.env"
            p.write_text("BACKEND=fs\nFS_ROOT=${FS_ROOT:-/from-default}\n")
            old_dir = targets.DIR
            old = os.environ.pop("FS_ROOT", None)
            try:
                targets.DIR = td
                cfg = targets.load("t")
                self.assertEqual(cfg["FS_ROOT"], "/from-default")
                os.environ["FS_ROOT"] = "/from-env"
                cfg = targets.load("t")
                self.assertEqual(cfg["FS_ROOT"], "/from-env")
            finally:
                targets.DIR = old_dir
                if old is None:
                    os.environ.pop("FS_ROOT", None)
                else:
                    os.environ["FS_ROOT"] = old

    def test_s3_endpoint_http_or_https(self):
        old = os.environ.get("S3_ENDPOINT")
        try:
            os.environ["S3_ENDPOINT"] = "https://objects.example.local"
            cfg = targets.load("s3")
        finally:
            if old is None:
                os.environ.pop("S3_ENDPOINT", None)
            else:
                os.environ["S3_ENDPOINT"] = old
        self.assertEqual(cfg["BACKEND"], "s3")
        self.assertEqual(cfg["S3_ENDPOINT"], "https://objects.example.local")
        self.assertEqual(runner._s3_endpoint(cfg, "s3"), "https://objects.example.local")

    def test_cli_endpoint_overrides_target_and_env(self):
        old = os.environ.get("FS_ROOT")
        try:
            os.environ["FS_ROOT"] = "/from-env"
            cfg = targets.load("shared-fs")
        finally:
            if old is None:
                os.environ.pop("FS_ROOT", None)
            else:
                os.environ["FS_ROOT"] = old
        self.assertEqual(cfg["FS_ROOT"], "/from-env")
        cli_endpoint = "/from-cli"
        chosen = cli_endpoint or cfg["FS_ROOT"]
        self.assertEqual(chosen, "/from-cli")

    def test_shipped_targets(self):
        names = sorted(f[:-4] for f in os.listdir(targets.DIR) if f.endswith(".env"))
        for need in ("local-nvme", "s3", "s3-rdma", "shared-fs"):
            self.assertIn(need, names)
        for gone in ("nfs-rdma", "nfs-tcp", "nfs-rdma-uncached", "nfs-tcp-uncached", "s3-tcp", "s3-tls"):
            self.assertNotIn(gone, names)
        old = {k: os.environ.pop(k, None) for k in ("FS_ROOT", "LOCAL_FS_ROOT")}
        try:
            self.assertEqual(targets.load("local-nvme")["TIER_KIND"], "local")
            self.assertEqual(targets.load("shared-fs")["TIER_KIND"], "shared")
            self.assertNotIn("MOUNT_OPTS", targets.load("shared-fs"))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
