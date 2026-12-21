#!/usr/bin/env python3
"""Phase 3 & 4 E2E validation tests for standalone kvbench-v3 + aeiou.

Run both Phase 1 and Phase 3/4 tests:
  cd kvbench && python3 -m unittest discover -s tests -p 'test_phase*.py' -v
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
KV = HERE.parent
REPO = KV.parent
sys.path.insert(0, str(KV))

import aeiou_exec  # noqa: E402
import headroom  # noqa: E402
import replay  # noqa: E402
import schedule  # noqa: E402
import score  # noqa: E402

MINI = HERE / "mini_trace.jsonl.gz"
MINIO_BIN = Path.home() / ".local" / "aeiou-tools" / "minio"
AEIOU_BIN = REPO / "bin" / "aeiou"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _sigv4_put_bucket(endpoint: str, bucket: str, access_key: str, secret_key: str, region: str = "us-east-1") -> None:
    """Create a bucket on MinIO using stdlib AWS SigV4 (zero external deps)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    host = endpoint.replace("http://", "").replace("https://", "")
    canonical_uri = f"/{bucket}"
    payload_hash = hashlib.sha256(b"").hexdigest()
    canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = f"PUT\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        + hashlib.sha256(canonical_request.encode()).hexdigest()
    )

    def _sign(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k_date = _sign(("AWS4" + secret_key).encode(), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, "s3")
    k_signing = _sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
    auth = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    req = urllib.request.Request(
        f"{endpoint}/{bucket}",
        method="PUT",
        data=b"",
        headers={
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
            "Authorization": auth,
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"create bucket failed: HTTP {resp.status}")


def _build_schedule(out_dir: Path, client_ram_gib: str, vnodes: int = 8, dram_alpha: float = 0.5, tiers: str = "shared") -> dict:
    argv = [
        "build",
        "--trace", str(MINI),
        "--out", str(out_dir),
        "--model", "tiny-test",
        "--gpu", "H100",
        "--tp", "2",
        "--prefill-tps", "200000",
        "--decode-tps", "2000",
        "--preset", "write-through",
        "--tiers", tiers,
        "--hbm-kv-gib", "0.005",
        "--client-ram-gib", client_ram_gib,
        "--dram-alpha", str(dram_alpha),
        "--vnodes", str(vnodes),
        "--shared-cap-gib", "100",
        "--seed", "42",
    ]
    subprocess.run([sys.executable, str(KV / "schedule.py"), *argv], check=True, stdout=subprocess.DEVNULL)
    return json.loads((out_dir / "summary.json").read_text())


class TestPhase3E2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="kvbench_p3_", dir="/tmp"))
        # Separate filesystem (/dev/shm is tmpfs, /tmp is ext4) so aeiou's real fs_separation gate passes
        res_base = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
        self.res_tmp = Path(tempfile.mkdtemp(prefix="kvbench_p3_res_", dir=str(res_base)))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.res_tmp, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. POSIX E2E via aeiou (+ ceiling check)
    # ------------------------------------------------------------------
    def test_01_posix_e2e_and_ceiling(self) -> None:
        self.assertTrue(AEIOU_BIN.is_file(), f"missing {AEIOU_BIN}")
        sched_dir = self.tmp / "sched_posix"
        summary = _build_schedule(sched_dir, client_ram_gib="2x0.04", vnodes=4, dram_alpha=0.05, tiers="shared")

        ast_path = self.tmp / "posix.ast.json"
        manifest = aeiou_exec.compile_schedule(
            sched_dir,
            ast_path,
            protocol="posix",
            run_id="posix_e2e",
            speedup=10000.0,
            object_bytes=65536,
            shards_per_block=1,
            max_events=1200,
        )
        self.assertGreater(manifest["ops"]["put"], 0)
        self.assertGreater(manifest["ops"]["get"], 0)

        data_dir = self.tmp / "posix_data"
        data_dir.mkdir()
        run_out = self.tmp / "posix_run_out"
        tel = aeiou_exec.run_aeiou(
            ast_path,
            run_out,
            self.res_tmp / "posix_run",
            root_dir=self.tmp / "posix_root",
            endpoints=[f"kv_shared={data_dir}"],
            aeiou_bin=str(AEIOU_BIN),
            headroom_interval_s=0.1,
        )
        self.assertEqual(tel["returncode"], 0)
        self.assertTrue(tel["fs_separation_ok"])
        self.assertGreater(tel["bytes_written"], 0)
        self.assertGreater(tel["bytes_read"], 0)
        self.assertTrue((run_out / "headroom_node0.json").is_file())
        self.assertTrue((run_out / "aeiou_telemetry.json").is_file())

        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(scored["verdict"], "PASS", f"unexpected verdict: {scored}")
        self.assertIn("mlperf_metrics", scored)
        self.assertGreater(scored["mlperf_metrics"]["aggregate_read_bw_gbps"], 0)

        # Ceiling check on POSIX
        ceil_dir = self.tmp / "posix_ceil_data"
        ceil_dir.mkdir()
        ceil = aeiou_exec.run_ceiling(
            self.tmp / "posix_ceil_out",
            self.res_tmp / "posix_ceil",
            endpoint=str(ceil_dir),
            protocol="posix",
            object_bytes=65536,
            count=8,
            width=2,
            root_dir=self.tmp / "posix_ceil_root",
            aeiou_bin=str(AEIOU_BIN),
        )
        self.assertGreater(ceil["read_gbps"], 0)
        self.assertGreater(ceil["write_gbps"], 0)
        self.assertTrue((self.tmp / "posix_ceil_out" / "ceiling.json").is_file())

    # ------------------------------------------------------------------
    # 2. MinIO S3 E2E via aeiou (--object-direct-put --s3 async)
    # ------------------------------------------------------------------
    def test_02_minio_s3_e2e_direct_put(self) -> None:
        self.assertTrue(MINIO_BIN.is_file(), f"missing MinIO binary at {MINIO_BIN}")
        self.assertTrue(AEIOU_BIN.is_file(), f"missing {AEIOU_BIN}")

        port = _free_port()
        console_port = _free_port()
        minio_data = self.tmp / "minio_data"
        minio_data.mkdir()
        user = "minioadmin"
        secret = "minioadminpass"
        endpoint_url = f"http://127.0.0.1:{port}"

        env = os.environ.copy()
        env["MINIO_ROOT_USER"] = user
        env["MINIO_ROOT_PASSWORD"] = secret
        proc = subprocess.Popen(
            [
                str(MINIO_BIN),
                "server",
                str(minio_data),
                "--address", f"127.0.0.1:{port}",
                "--console-address", f"127.0.0.1:{console_port}",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # Wait for MinIO readiness
            ready = False
            for _ in range(60):
                try:
                    with urllib.request.urlopen(f"{endpoint_url}/minio/health/live", timeout=1) as r:
                        if r.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.15)
            self.assertTrue(ready, "MinIO failed to become healthy")

            _sigv4_put_bucket(endpoint_url, "kvbench", user, secret)

            sched_dir = self.tmp / "sched_s3"
            summary = _build_schedule(sched_dir, client_ram_gib="2x0.04", vnodes=4, dram_alpha=0.05, tiers="shared")

            # Use write_style="staged" (.tmp -> .data rename) to prove --object-direct-put eliminates CopyObject!
            ast_path = self.tmp / "s3_staged.ast.json"
            manifest = aeiou_exec.compile_schedule(
                sched_dir,
                ast_path,
                protocol="s3",
                run_id="s3_e2e",
                speedup=10000.0,
                object_bytes=65536,
                shards_per_block=1,
                max_events=1200,
                write_style="staged",
            )
            self.assertGreater(manifest["ops"]["put"], 0)
            self.assertGreater(manifest["ops"]["get"], 0)

            run_out = self.tmp / "s3_run_out"
            s3_env = {
                "AWS_ENDPOINT_URL": endpoint_url,
                "AWS_ACCESS_KEY_ID": user,
                "AWS_SECRET_ACCESS_KEY": secret,
                "AWS_REGION": "us-east-1",
                "AWS_ALLOW_HTTP": "true",
            }
            tel = aeiou_exec.run_aeiou(
                ast_path,
                run_out,
                self.res_tmp / "s3_run",
                root_dir=self.tmp / "s3_root",
                endpoints=["kv_shared=s3://kvbench/s3_e2e"],
                s3_mode="async",
                object_direct_put=True,
                s3_env=s3_env,
                aeiou_bin=str(AEIOU_BIN),
                headroom_interval_s=0.1,
            )
            self.assertEqual(tel["returncode"], 0)
            self.assertIs(tel["object_direct_put"], True)
            self.assertEqual(tel["object_copy_objects"], 0)
            self.assertGreater(tel["by_kind"].get("write", 0), 0)
            self.assertGreater(tel["by_kind"].get("read", 0), 0)
            self.assertGreater(tel["bytes_written"], 0)
            self.assertGreater(tel["bytes_read"], 0)

            scored = score.score_aeiou_run(tel, schedule_summary=summary)
            self.assertEqual(scored["verdict"], "PASS", f"unexpected S3 verdict: {scored}")
            self.assertEqual(scored["object_copy_objects"], 0)
            self.assertIs(scored["object_direct_put"], True)
            print(
                f"\n[MinIO S3 E2E] verdict={scored['verdict']} direct_put={tel['object_direct_put']} "
                f"copy_objects={tel['object_copy_objects']} by_kind={tel['by_kind']} "
                f"bytes_written={tel['bytes_written']} bytes_read={tel['bytes_read']} "
                f"read_gbps={scored['mlperf_metrics']['aggregate_read_bw_gbps']}",
                flush=True,
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    # ------------------------------------------------------------------
    # 3. End-to-End Shape Invariance via aeiou (2x512 GiB vs 8x128 GiB)
    # ------------------------------------------------------------------
    def test_03_shape_invariance_e2e_via_aeiou(self) -> None:
        sched_2x512 = self.tmp / "sched_2x512"
        sched_8x128 = self.tmp / "sched_8x128"
        sum_a = _build_schedule(sched_2x512, client_ram_gib="512,512", vnodes=8, dram_alpha=0.00005, tiers="shared")
        sum_b = _build_schedule(sched_8x128, client_ram_gib="8x128", vnodes=8, dram_alpha=0.00005, tiers="shared")

        self.assertIsNotNone(sum_a.get("storage_io_fingerprint"))
        self.assertEqual(sum_a["storage_io_fingerprint"], sum_b["storage_io_fingerprint"])

        ast_a = self.tmp / "shape_2x512.ast.json"
        ast_b = self.tmp / "shape_8x128.ast.json"
        man_a = aeiou_exec.compile_schedule(
            sched_2x512, ast_a, protocol="posix", run_id="shape_a",
            speedup=10000.0, object_bytes=65536, shards_per_block=1, max_events=1200,
        )
        man_b = aeiou_exec.compile_schedule(
            sched_8x128, ast_b, protocol="posix", run_id="shape_b",
            speedup=10000.0, object_bytes=65536, shards_per_block=1, max_events=1200,
        )
        self.assertEqual(man_a["ops"], man_b["ops"])
        self.assertEqual(man_a["bytes_written"], man_b["bytes_written"])
        self.assertEqual(man_a["bytes_read"], man_b["bytes_read"])

        dir_a = self.tmp / "data_shape_a"
        dir_b = self.tmp / "data_shape_b"
        dir_a.mkdir()
        dir_b.mkdir()

        tel_a = aeiou_exec.run_aeiou(
            ast_a, self.tmp / "out_shape_a", self.res_tmp / "shape_a",
            root_dir=self.tmp / "root_a", endpoints=[f"kv_shared={dir_a}"],
            aeiou_bin=str(AEIOU_BIN), headroom_interval_s=0.1,
        )
        tel_b = aeiou_exec.run_aeiou(
            ast_b, self.tmp / "out_shape_b", self.res_tmp / "shape_b",
            root_dir=self.tmp / "root_b", endpoints=[f"kv_shared={dir_b}"],
            aeiou_bin=str(AEIOU_BIN), headroom_interval_s=0.1,
        )
        self.assertEqual(tel_a["by_kind"], tel_b["by_kind"])
        self.assertEqual(tel_a["bytes_written"], tel_b["bytes_written"])
        self.assertEqual(tel_a["bytes_read"], tel_b["bytes_read"])
        self.assertGreater(tel_a["bytes_written"], 0)
        self.assertGreater(tel_a["bytes_read"], 0)

    # ------------------------------------------------------------------
    # 4. Scoring Verdict Tests (INVALID vs FAIL)
    # ------------------------------------------------------------------
    def test_04_scoring_verdict_classification(self) -> None:
        base_tel = {
            "elapsed_s": 10.0,
            "bytes_read": 10_000_000_000,
            "bytes_written": 5_000_000_000,
            "fs_separation_ok": True,
            "by_kind": {"write": 100, "read": 200},
            "groups": {
                "load": {"count": 200, "p95_ms": 120.0},
                "store": {"count": 100, "p95_ms": 80.0},
            },
            "staging": {"total_would_be_drops": 0, "workers": {}},
        }
        healthy_hr = {
            "cpu_busy_frac": {"p95": 0.25},
            "nic": {"util_frac_p95": 0.30},
            "swap_pages": 0,
            "dispatch_late_frac": 0.0,
            "dispatch_late_p95_ms": 2.0,
            "buffer_exhaustion_count": 0,
        }

        # Case A: Clean run -> PASS
        res_pass = score.score_aeiou_run(base_tel, headroom=healthy_hr)
        self.assertEqual(res_pass["verdict"], "PASS")

        # Case B: Client CPU > 70% -> INVALID (never penalizes storage)
        hot_cpu_hr = {**healthy_hr, "cpu_busy_frac": {"p95": 0.85}}
        res_cpu = score.score_aeiou_run(base_tel, headroom=hot_cpu_hr)
        self.assertEqual(res_cpu["verdict"], "INVALID")
        self.assertTrue(any("CPU" in r for r in res_cpu["invalid_reasons"]))

        # Case C: Client dispatch lateness > 50ms -> INVALID
        late_hr = {**healthy_hr, "dispatch_late_p95_ms": 125.0}
        res_late = score.score_aeiou_run(base_tel, headroom=late_hr)
        self.assertEqual(res_late["verdict"], "INVALID")
        self.assertTrue(any("lateness" in r for r in res_late["invalid_reasons"]))

        # Case D: Storage-caused aeiou staging overflow with healthy client headroom -> FAIL (M3), NOT INVALID
        drop_tel = {**base_tel, "staging": {"total_would_be_drops": 5, "workers": {"w0": {"would_be_drops": 5}}}}
        res_drop = score.score_aeiou_run(drop_tel, headroom=healthy_hr)
        self.assertEqual(res_drop["verdict"], "FAIL")
        self.assertFalse(res_drop["gates"]["M3_write_absorption"]["passed"])
        self.assertTrue(any("M3" in r for r in res_drop["fail_reasons"]))

        # Case E: fs_separation failure -> INVALID
        res_fs = score.score_aeiou_run(base_tel, headroom=healthy_hr, fs_separation_ok=False)
        self.assertEqual(res_fs["verdict"], "INVALID")

    # ------------------------------------------------------------------
    # 5. replay.py vnode Local-Key Isolation Test
    # ------------------------------------------------------------------
    def test_05_replay_vnode_local_key_isolation(self) -> None:
        args = types.SimpleNamespace(
            run_id="run42",
            node=0,
            local_get_inflight=4,
            local_put_inflight=4,
            get_inflight=4,
            put_inflight=4,
            rdma_register=False,
        )
        meta = {
            "model": "gpt-oss-120b",
            "chunk_tokens": 256,
            "tp": 1,
            "object_bytes": 65536,
            "objects_per_block_per_rank": 1,
        }
        cfg = {"BACKEND": "fs", "FS_ROOT": str(self.tmp / "local_tier"), "FS_DIRECT": "0"}
        local_tier = replay.Tier(args, "local", meta, rank=0, cfg=cfg)
        shared_tier = replay.Tier(args, "shared", meta, rank=0, cfg=cfg)

        # Colocated vnodes 0 and 4 on physical host 0 must produce distinct local-tier keys
        k_v0 = local_tier.keys([100], vnode=0)
        k_v4 = local_tier.keys([100], vnode=4)
        self.assertNotEqual(k_v0, k_v4)
        self.assertIn("run42/v0/", k_v0[0])
        self.assertIn("run42/v4/", k_v4[0])

        # Legacy schedules without vnode preserve run_id/n<node>
        k_legacy = local_tier.keys([100], vnode=None)
        self.assertIn("run42/n0/", k_legacy[0])

        # Shared tier keys remain identical across vnodes
        self.assertEqual(shared_tier.keys([100], vnode=0), shared_tier.keys([100], vnode=4))
        self.assertEqual(shared_tier.keys([100], vnode=0), shared_tier.keys([100], vnode=None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
