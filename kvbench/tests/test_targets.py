"""Target resolution: unset S3_RDMA_ENDPOINT and cuObject config selection."""
import os
import sys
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
        env["S3_HTTP_ENDPOINT"] = "http://objects.example.local"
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
        self.assertTrue(str(cfg.get("CUOBJ_ENV_PATH_JSON", "")).endswith("cuobj.json"))
        self.assertNotIn("CUFILE_ENV_PATH_JSON", targets.describe(cfg))

    def test_explicit_rdma_endpoint_wins(self):
        cfg = {"S3_RDMA_ENDPOINT": "http://objects-rdma.example.local",
               "S3_ENDPOINT": "http://objects.example.local"}
        self.assertEqual(runner._s3_endpoint(cfg, "s3rdma"), "http://objects-rdma.example.local")
        self.assertIsNone(runner._s3_endpoint({"S3_RDMA_ENDPOINT": "${S3_RDMA_ENDPOINT}",
                                               "S3_ENDPOINT": ""}, "s3rdma"))


if __name__ == "__main__":
    unittest.main()
