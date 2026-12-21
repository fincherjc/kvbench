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

import plan  # noqa: E402
import runner  # noqa: E402
import headroom  # noqa: E402
import schedule  # noqa: E402
import score  # noqa: E402
import targets  # noqa: E402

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


def _build_schedule(out_dir: Path, nodes: int = 1, vnodes: int = 8, dram_kv_gib: float | None = None,
                    tiers: str = "shared") -> dict:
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
        "--nodes", str(nodes),
        *(["--dram-kv-gib", str(dram_kv_gib)] if dram_kv_gib is not None else []),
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
        summary = _build_schedule(sched_dir, nodes=2, vnodes=4, dram_kv_gib=0.001, tiers="shared")

        ast_path = self.tmp / "posix"
        manifest = plan.compile_schedule(
            sched_dir,
            ast_path,
            protocol="posix",
            run_id="posix_e2e",
            speedup=50.0,
            object_bytes=65536,
            shards=1,
            max_events=1200,
        )
        self.assertGreater(manifest["ops"]["put"], 0)
        self.assertGreater(manifest["ops"]["get"], 0)

        data_dir = self.tmp / "posix_data"
        data_dir.mkdir()
        run_out = self.tmp / "posix_run_out"
        tel = runner.run_plan(
            ast_path,
            run_out,
            self.res_tmp / "posix_run",
            root=self.tmp / "posix_root",
            endpoints=[f"kv_shared={data_dir}"],
            aeiou_bin=str(AEIOU_BIN),
            headroom_interval_s=0.1,
        )
        self.assertTrue(tel["fs_separation_ok"])
        self.assertGreater(tel["bytes_written"], 0)
        self.assertGreater(tel["bytes_read"], 0)
        self.assertTrue((run_out / "headroom_node0.json").is_file())
        self.assertTrue((run_out / "telemetry.json").is_file())

        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(scored["verdict"], "PASS", f"unexpected verdict: {scored}")
        self.assertIn("mlperf_metrics", scored)
        self.assertGreater(scored["mlperf_metrics"]["aggregate_read_bw_gbps"], 0)

        # Ceiling check on POSIX
        ceil_dir = self.tmp / "posix_ceil_data"
        ceil_dir.mkdir()
        ceil = runner.run_ceiling(
            self.tmp / "posix_ceil_out",
            self.res_tmp / "posix_ceil",
            endpoint=str(ceil_dir),
            protocol="posix",
            object_bytes=65536,
            count=8,
            width=2,
            root=self.tmp / "posix_ceil_root",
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
            summary = _build_schedule(sched_dir, nodes=2, vnodes=4, dram_kv_gib=0.001, tiers="shared")

            # Use write_style="staged" (.tmp -> .data rename) to prove --object-direct-put eliminates CopyObject!
            ast_path = self.tmp / "s3_staged"
            manifest = plan.compile_schedule(
                sched_dir,
                ast_path,
                protocol="s3",
                run_id="s3_e2e",
                speedup=1.0,
                object_bytes=65536,
                shards=1,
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
            os.environ.update(s3_env)
            tel = runner.run_plan(
                ast_path,
                run_out,
                self.res_tmp / "s3_run",
                root=self.tmp / "s3_root",
                endpoints=["kv_shared=s3://kvbench/s3_e2e"],
                s3_mode="async",
                object_direct_put=True,
                aeiou_bin=str(AEIOU_BIN),
                headroom_interval_s=0.1,
            )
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
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()

    # ------------------------------------------------------------------
    # 3. End-to-End Shape Invariance via aeiou (P=2 vs P=8 physical clients, V=8)
    # ------------------------------------------------------------------
    def test_03_shape_invariance_e2e_via_aeiou(self) -> None:
        sched_2x512 = self.tmp / "sched_2x512"
        sched_8x128 = self.tmp / "sched_8x128"
        sum_a = _build_schedule(sched_2x512, nodes=2, vnodes=8, dram_kv_gib=0.0064, tiers="shared")
        sum_b = _build_schedule(sched_8x128, nodes=8, vnodes=8, dram_kv_gib=0.0064, tiers="shared")

        self.assertIsNotNone(sum_a.get("storage_io_fingerprint"))
        self.assertEqual(sum_a["storage_io_fingerprint"], sum_b["storage_io_fingerprint"])

        ast_a = self.tmp / "shape_2x512"
        ast_b = self.tmp / "shape_8x128"
        man_a = plan.compile_schedule(
            sched_2x512, ast_a, protocol="posix", run_id="shape_a",
            speedup=50.0, object_bytes=65536, shards=1, max_events=1200,
        )
        man_b = plan.compile_schedule(
            sched_8x128, ast_b, protocol="posix", run_id="shape_b",
            speedup=50.0, object_bytes=65536, shards=1, max_events=1200,
        )
        self.assertEqual(man_a["ops"], man_b["ops"])
        self.assertGreater(man_a["ops"]["put"], 0)
        self.assertGreater(man_a["ops"]["get"], 0)

        dir_a = self.tmp / "data_shape_a"
        dir_b = self.tmp / "data_shape_b"
        dir_a.mkdir()
        dir_b.mkdir()

        tel_a = runner.run_plan(
            ast_a, self.tmp / "out_shape_a", self.res_tmp / "shape_a",
            root=self.tmp / "root_a", endpoints=[f"kv_shared={dir_a}"],
            aeiou_bin=str(AEIOU_BIN), headroom_interval_s=0.1,
        )
        tel_b = runner.run_plan(
            ast_b, self.tmp / "out_shape_b", self.res_tmp / "shape_b",
            root=self.tmp / "root_b", endpoints=[f"kv_shared={dir_b}"],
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
            "timeline_lag": {"p50_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0},
            "plan_ops": {"put": 100, "get": 200},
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
        self.assertEqual(res_drop["gates_detail"]["M3"]["status"], "fail")
        self.assertTrue(any("M3" in r for r in res_drop["fail_reasons"]))

        # Case E: fs_separation failure -> INVALID
        res_fs = score.score_aeiou_run(base_tel, headroom=healthy_hr, fs_separation_ok=False)
        self.assertEqual(res_fs["verdict"], "INVALID")

    # ------------------------------------------------------------------
    # 5. vnode local-key isolation in the compiled plan
    # ------------------------------------------------------------------
    def test_05_plan_vnode_local_key_isolation(self) -> None:
        self.assertNotEqual(plan.obj_key("local", {"vnode": 0, "node": 0}, 100, 0),
                            plan.obj_key("local", {"vnode": 4, "node": 0}, 100, 0))
        self.assertEqual(plan.obj_key("local", {"vnode": 0}, 100, 0), "v0_b100_s0")
        self.assertEqual(plan.obj_key("local", {"node": 3}, 100, 0), "n3_b100_s0")
        self.assertEqual(plan.obj_key("shared", {"vnode": 0}, 100, 0), plan.obj_key("shared", {"vnode": 4}, 100, 0))

    # ------------------------------------------------------------------
    # 6. Per-turn M1 / M4 / M5 scored from aeiou's own measured groups
    # ------------------------------------------------------------------
    def test_06_per_turn_m1_m4_m5_from_aeiou(self) -> None:
        sched_dir = self.tmp / "sched_turns"
        argv = [sys.executable, str(KV / "schedule.py"), "build", "--trace", str(MINI), "--out", str(sched_dir),
                "--model", "tiny-test", "--gpu", "H100", "--tp", "2", "--prefill-tps", "200000",
                "--decode-tps", "2000", "--preset", "write-through", "--tiers", "both", "--hbm-kv-gib", "0.005",
                "--nodes", "2", "--dram-kv-gib", "0.001", "--vnodes", "4", "--shared-cap-gib", "100",
                "--local-cap-gib", "100", "--seed", "42"]
        subprocess.run(argv, check=True, stdout=subprocess.DEVNULL)
        summary = json.loads((sched_dir / "summary.json").read_text())
        prefix = self.tmp / "turns"
        manifest = plan.compile_schedule(sched_dir, prefix, run_id="turns", speedup=20.0,
                                         object_bytes=65536, shards=1)
        self.assertGreaterEqual(manifest["ops"]["get"], 1000)
        ast = json.loads(prefix.with_name("turns.ast.json").read_text())
        groups = json.dumps(ast)
        self.assertIn('"measure": "h', groups)

        data = self.tmp / "turns_data"
        data.mkdir()
        out = self.tmp / "turns_out"
        tel = runner.run_plan(prefix, out, self.res_tmp / "turns", root=self.tmp / "turns_root",
                              endpoints=[f"kv_local={data}", f"kv_shared={data}"], aeiou_bin=str(AEIOU_BIN))
        measured = [t for t in tel["turns"] if t["hydration_ms"] is not None]
        self.assertEqual(len(measured), len(tel["turns"]), "every planned turn has an aeiou group result")
        for t in measured:
            if t.get("recompute_s") is not None and t["hydration_ms"] > 0:
                self.assertAlmostEqual(t["margin"], t["recompute_s"] * 1000.0 / t["hydration_ms"], places=3)

        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        g = scored["gates_detail"]
        self.assertGreaterEqual(g["M1"]["n"], 100)
        self.assertEqual(g["M1"]["status"], "pass")
        self.assertGreater(g["M1"]["margin_p5"], 2.0)
        self.assertGreater(g["M5"]["n"], 0)
        self.assertEqual(g["M5"]["status"], "pass")
        self.assertEqual(g["M4"]["planned_gets"], manifest["ops"]["get"])
        self.assertEqual(g["M4"]["get_misses"], manifest["ops"]["get"] - tel["by_kind"]["read"])
        self.assertEqual(scored["verdict"], "PASS", scored["why"])
        # per-turn M4 from aeiou's answers file
        self.assertEqual(tel["per_turn_gets"], {"unknown_open_answers": 0, "mismatched_paths": 0})
        with_gets = [t for t in tel["turns"] if t["planned_gets"] > 0]
        self.assertTrue(all(t["completed_gets"] is not None for t in with_gets))
        self.assertEqual(sum(t["planned_gets"] for t in with_gets), manifest["ops"]["get"])
        self.assertEqual(sum(t["completed_gets"] for t in with_gets), tel["by_kind"]["read"])
        self.assertEqual(sum(t["get_misses"] for t in with_gets), g["M4"]["get_misses"])
        ptm = g["M4"]["per_turn"]
        self.assertEqual(ptm["turns"], len(with_gets))
        self.assertEqual(ptm["turns_with_misses"], sum(1 for t in with_gets if t["get_misses"] > 0))
        self.assertAlmostEqual(ptm["worst_turn_miss_frac"],
                               max(t["get_misses"] / t["planned_gets"] for t in with_gets), places=6)
        print(f"\n[per-turn M4] turns={ptm['turns']} with_misses={ptm['turns_with_misses']} "
              f"worst={ptm['worst_turn_miss_frac']} rid={ptm['worst_turn_rid']}")
        print(f"\n[per-turn] M1 n={g['M1']['n']} p5={g['M1']['margin_p5']}  "
              f"M5 n={g['M5']['n']} p95={g['M5']['hyd_p95_ms']} ms  M4 miss={g['M4']['raw_miss_frac']}")

    # ------------------------------------------------------------------
    # 7. Session-sharded read lanes: overlap in the plan and in real execution;
    #    MinIO S3 still PASS with low host lateness
    # ------------------------------------------------------------------
    @staticmethod
    def _read_lanes(ast: dict) -> list[list[int]]:
        body = ast["actors"]["client"]["body"][0]["timeline"]["body"]
        lanes = []
        for s in body:
            if "parallel" in s:
                lanes = [c["cond"]["then"] for c in s["parallel"]["body"]]
        out = []
        for lane in lanes:
            rids = [int(g["group"]["measure"][1:]) for g in lane
                    if "group" in g and str(g["group"].get("measure", "")).startswith("h")]
            if rids:
                out.append(rids)
        return out

    @staticmethod
    def _read_overlap_ms(results_dir: str) -> tuple[float, int]:
        """Time during which >= 2 read-side ops (stat / RDONLY open) were in flight, from aeiou's
        answers file (issued/done wall clock per judged op). A lane issues its next op only after
        the previous one completes, so overlap means different read lanes ran concurrently."""
        import struct
        f = next((Path(results_dir) / "order").glob("*.answers"))
        b = f.read_bytes()
        data = b[b.index(b"\n") + 1:]
        ev = []
        for i in range(0, len(data) - 31, 32):
            _, iss, done, kind, _ = struct.unpack_from("<QqqBB", data, i)
            if kind in (0, 1):
                ev += [(iss, 1), (done, -1)]
        ev.sort()
        cur = 0
        last = None
        ov = 0
        mx = 0
        for t, d in ev:
            if last is not None and cur >= 2:
                ov += t - last
            cur += d
            mx = max(mx, cur)
            last = t
        return ov / 1e6, mx

    def test_07_session_sharded_read_lanes_overlap_and_s3_pass(self) -> None:
        import zlib
        sched_dir = self.tmp / "sched_shard"
        summary = _build_schedule(sched_dir, nodes=2, vnodes=4, dram_kv_gib=0.001, tiers="shared")
        plans = {}
        for rl in (1, 4):
            prefix = self.tmp / f"shard{rl}"
            plan.compile_schedule(sched_dir, prefix, protocol="s3", run_id="shard", speedup=1.0,
                                  object_bytes=65536, shards=1, max_events=1200, write_style="staged",
                                  read_lanes=rl)
            ast = json.loads(prefix.with_name(prefix.name + ".ast.json").read_text())
            pj = json.loads(prefix.with_name(prefix.name + ".plan.json").read_text())
            plans[rl] = (prefix, ast, pj)
        self.assertEqual(len(self._read_lanes(plans[1][1])), 1)
        lanes4 = self._read_lanes(plans[4][1])
        self.assertGreaterEqual(len(lanes4), 2, "sessions must spread over several read lanes")
        sid_of = {t["rid"]: t["sid"] for t in plans[4][2]["turns"]}
        shard_of_sid = {}
        for i, rids in enumerate(lanes4):
            for rid in rids:
                shard_of_sid.setdefault(sid_of[rid], set()).add(i)
        self.assertTrue(all(len(v) == 1 for v in shard_of_sid.values()), "a session stays on one read lane")
        self.assertGreaterEqual(len({next(iter(v)) for v in shard_of_sid.values()}), 2)
        for t in plans[4][2]["turns"]:
            self.assertEqual(t["read_shard"], zlib.crc32(str(t["sid"]).encode()) % 4)

        # (a) real execution on POSIX: overlap with 4 read lanes, none with 1
        overlap = {}
        for rl in (1, 4):
            prefix = self.tmp / f"pshard{rl}"
            plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id="pshard", speedup=1.0,
                                  object_bytes=65536, shards=1, max_events=1200, read_lanes=rl)
            data = self.tmp / f"pshard_data{rl}"
            data.mkdir()
            tel = runner.run_plan(prefix, self.tmp / f"pshard_out{rl}", self.res_tmp / f"pshard{rl}",
                                  root=self.tmp / f"pshard_root{rl}", endpoints=[f"kv_shared={data}"],
                                  aeiou_bin=str(AEIOU_BIN))
            overlap[rl] = self._read_overlap_ms(tel["results_dir"])
        self.assertEqual(overlap[1][1], 1, f"one read lane must not overlap reads: {overlap}")
        self.assertGreaterEqual(overlap[4][1], 2, f"sharded read lanes must overlap: {overlap}")
        self.assertGreater(overlap[4][0], 0.0)

        # (b) MinIO S3 with the default 4 read lanes
        self.assertTrue(MINIO_BIN.is_file(), f"missing MinIO binary at {MINIO_BIN}")
        port = _free_port()
        minio_data = self.tmp / "minio_shard"
        minio_data.mkdir()
        env = os.environ.copy()
        env["MINIO_ROOT_USER"] = "minioadmin"
        env["MINIO_ROOT_PASSWORD"] = "minioadminpass"
        proc = subprocess.Popen([str(MINIO_BIN), "server", str(minio_data), "--address", f"127.0.0.1:{port}"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            endpoint_url = f"http://127.0.0.1:{port}"
            for _ in range(60):
                try:
                    with urllib.request.urlopen(f"{endpoint_url}/minio/health/live", timeout=1) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.15)
            _sigv4_put_bucket(endpoint_url, "kvbench", "minioadmin", "minioadminpass")
            os.environ.update({"AWS_ENDPOINT_URL": endpoint_url, "AWS_ACCESS_KEY_ID": "minioadmin",
                               "AWS_SECRET_ACCESS_KEY": "minioadminpass", "AWS_REGION": "us-east-1",
                               "AWS_ALLOW_HTTP": "true"})
            prefix = plans[4][0]
            tel = runner.run_plan(prefix, self.tmp / "s3_shard_out", self.res_tmp / "s3_shard",
                                  root=self.tmp / "s3_shard_root", endpoints=["kv_shared=s3://kvbench/shard"],
                                  s3_mode="async", object_direct_put=True, aeiou_bin=str(AEIOU_BIN))
            scored = score.score_aeiou_run(tel, schedule_summary=summary)
            s3_overlap = self._read_overlap_ms(tel["results_dir"])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
        self.assertEqual(scored["verdict"], "PASS", scored["why"])
        self.assertFalse(tel["host_lateness_invalid"])
        self.assertLess(tel["lateness"]["p99_ms"], 10.0)
        self.assertTrue(tel["object_direct_put"])
        self.assertEqual(tel["object_copy_objects"], 0)
        self.assertGreaterEqual(s3_overlap[1], 2, f"S3 reads must overlap across read lanes: {s3_overlap}")
        print(f"\n[read lanes] POSIX overlap ms/max-in-flight: 1 lane {overlap[1]}, 4 lanes {overlap[4]}; "
              f"S3 4 lanes {s3_overlap}; S3 lateness p99 {tel['lateness']['p99_ms']} ms; verdict {scored['verdict']}")



    # ------------------------------------------------------------------
    # 8-12. POSIX / NFS as a first-class target alongside S3
    # ------------------------------------------------------------------
    def _both_tiers_schedule(self, name: str, nodes: int = 2) -> tuple[Path, dict]:
        sched_dir = self.tmp / name
        argv = [sys.executable, str(KV / "schedule.py"), "build", "--trace", str(MINI), "--out", str(sched_dir),
                "--model", "tiny-test", "--gpu", "H100", "--tp", "2", "--prefill-tps", "200000",
                "--decode-tps", "2000", "--preset", "write-through", "--tiers", "both", "--hbm-kv-gib", "0.005",
                "--nodes", str(nodes), "--dram-kv-gib", "0.001", "--vnodes", "4", "--shared-cap-gib", "100",
                "--local-cap-gib", "100", "--seed", "42"]
        subprocess.run(argv, check=True, stdout=subprocess.DEVNULL)
        return sched_dir, json.loads((sched_dir / "summary.json").read_text())

    def test_08_posix_full_e2e_parity_with_s3(self) -> None:
        """POSIX: ceiling probe, fs_separation, HeadroomSampler, sharded read lanes with verified
        concurrent read overlap, direct per-turn M1/M4/M5 from aeiou, verdict PASS."""
        sched_dir, summary = self._both_tiers_schedule("sched_posix_full")
        prefix = self.tmp / "posix_full"
        manifest = plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id="posix_full",
                                         speedup=20.0, object_bytes=65536, shards=1)
        self.assertEqual(manifest["read_lanes"], 4)
        self.assertGreaterEqual(len(self._read_lanes(json.loads(prefix.with_name("posix_full.ast.json").read_text()))), 2)

        data = self.tmp / "posix_full_data"
        data.mkdir()
        out = self.tmp / "posix_full_out"
        tel = runner.run_plan(prefix, out, self.res_tmp / "posix_full", root=self.tmp / "posix_full_root",
                              endpoints=[f"kv_local={data}", f"kv_shared={data}"], aeiou_bin=str(AEIOU_BIN),
                              headroom_interval_s=0.1)
        self.assertTrue(tel["fs_separation_ok"], tel["fs_separation_issues"])
        hr = json.loads((out / "headroom_node0.json").read_text())
        for k in ("cpu_busy_frac", "swap_pages", "dispatch_late_p95_ms"):
            self.assertIn(k, hr)
        self.assertEqual(tel["headroom"]["swap_pages"], hr["swap_pages"])
        overlap = self._read_overlap_ms(tel["results_dir"])
        self.assertGreaterEqual(overlap[1], 2, f"POSIX sharded read lanes must overlap: {overlap}")
        self.assertGreater(overlap[0], 0.0)

        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        g = scored["gates_detail"]
        measured = [t for t in tel["turns"] if t["hydration_ms"] is not None]
        self.assertEqual(len(measured), len(tel["turns"]))
        self.assertGreaterEqual(g["M1"]["n"], 100)
        self.assertEqual(g["M1"]["status"], "pass")
        self.assertEqual(g["M5"]["status"], "pass")
        self.assertEqual(g["M4"]["planned_gets"], manifest["ops"]["get"])
        self.assertLess(g["M4"]["raw_miss_frac"], 0.01)
        self.assertEqual(tel["per_turn_gets"], {"unknown_open_answers": 0, "mismatched_paths": 0})
        with_gets = [t for t in tel["turns"] if t["planned_gets"] > 0]
        self.assertEqual(sum(t["get_misses"] for t in with_gets), g["M4"]["get_misses"])
        self.assertEqual(g["M4"]["per_turn"]["turns"], len(with_gets))
        self.assertEqual(scored["verdict"], "PASS", scored["why"])

        ceil_dir = self.tmp / "posix_full_ceil"
        ceil_dir.mkdir()
        ceil = runner.run_ceiling(self.tmp / "posix_full_ceil_out", self.res_tmp / "posix_full_ceil",
                                  endpoint=str(ceil_dir), protocol="posix", object_bytes=65536, count=8, width=2,
                                  root=self.tmp / "posix_full_ceil_root", aeiou_bin=str(AEIOU_BIN))
        self.assertGreater(ceil["read_gbps"], 0)
        self.assertGreater(ceil["write_gbps"], 0)
        print(f"\n[POSIX full E2E] verdict={scored['verdict']} M4 miss={g['M4']['raw_miss_frac']:.5f} "
              f"overlap ms/max-in-flight={overlap} ceiling r/w={ceil['read_gbps']}/{ceil['write_gbps']} Gbps")

    def test_09_posix_split_tier_local_and_shared_dirs(self) -> None:
        """Local NVMe + shared NFS/POSIX: kv_local and kv_shared on distinct directories."""
        sched_dir, summary = self._both_tiers_schedule("sched_split")
        prefix = self.tmp / "split"
        manifest = plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id="split", speedup=20.0,
                                         object_bytes=65536, shards=1)
        self.assertEqual(manifest["tiers"], ["local", "shared"])
        local = self.tmp / "nvme_local"
        shared = self.tmp / "nfs_shared"
        local.mkdir()
        shared.mkdir()
        self.assertNotEqual(local.resolve(), shared.resolve())
        tel = runner.run_plan(prefix, self.tmp / "split_out", self.res_tmp / "split", root=self.tmp / "split_root",
                              endpoints=[f"kv_local={local}", f"kv_shared={shared}"], aeiou_bin=str(AEIOU_BIN))
        self.assertTrue(tel["fs_separation_ok"])
        # aeiou keeps its namespace marker and the seed object in every namespace; ignore both
        meta_files = {".aeiou-namespace.json", "split_kvbenchseed.data"}
        lf = [p for p in local.rglob("*") if p.is_file() and p.name not in meta_files]
        sf = [p for p in shared.rglob("*") if p.is_file() and p.name not in meta_files]
        self.assertGreater(len(lf), 0, "local-tier objects must land in the local directory")
        self.assertGreater(len(sf), 0, "shared-tier objects must land in the shared directory")
        # local keys are v<vnode>_b<block>_s<shard>, shared keys b<block>_s<shard>
        odd_l = [p.name for p in lf if not p.name.startswith("split_v")]
        odd_s = [p.name for p in sf if not p.name.startswith("split_b")]
        self.assertFalse(odd_l, odd_l[:10])
        self.assertFalse(odd_s, odd_s[:10])
        self.assertFalse([p for p in shared.rglob("split_v*")])
        self.assertFalse([p for p in local.rglob("split_b*")])
        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(scored["verdict"], "PASS", scored["why"])
        print(f"\n[POSIX split tier] local files={len(lf)} shared files={len(sf)} verdict={scored['verdict']}")

    def test_10_posix_target_envs_load_and_compile(self) -> None:
        import targets
        sched_dir, _ = self._both_tiers_schedule("sched_targets")
        listed = subprocess.run([sys.executable, "targets.py"], cwd=KV, capture_output=True, text=True, check=True)
        for name, kind, root in (("nfs-rdma", "shared", "/mnt/kv-nfs-rdma/kvbench"),
                                 ("nfs-tcp", "shared", "/mnt/kv-nfs-tcp/kvbench"),
                                 ("local-nvme", "local", "/mnt/nvme/kvbench")):
            with self.subTest(target=name):
                cfg = targets.load(name)
                self.assertEqual(cfg["BACKEND"], "fs")
                self.assertEqual(cfg["TIER_KIND"], kind)
                self.assertEqual(cfg["FS_ROOT"], root)
                self.assertEqual(cfg["TARGET"], name)
                self.assertIn(name, listed.stdout)
                desc = targets.describe(cfg)
                self.assertEqual(desc["BACKEND"], "fs")
                prefix = self.tmp / f"target_{name}"
                r = subprocess.run([sys.executable, "plan.py", "compile", "--schedule", str(sched_dir), "--out",
                                    str(prefix), "--protocol", "posix", "--speedup", "1", "--object-bytes",
                                    "65536", "--shards-per-block", "1"], cwd=KV, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                man = json.loads(prefix.with_name(prefix.name + ".plan.json").read_text())
                ast = json.loads(prefix.with_name(prefix.name + ".ast.json").read_text())
                self.assertEqual(man["protocol"], "posix")
                self.assertEqual(man["tiers"], ["local", "shared"])
                self.assertGreater(man["ops"]["get"], 0)
                self.assertGreater(man["ops"]["put"], 0)
                self.assertTrue(all("protocol" not in ns for ns in ast["namespaces"].values()),
                                "POSIX plans must not mark a namespace as s3")
        self.assertIn("proto=rdma", targets.load("nfs-rdma")["MOUNT_OPTS"])
        self.assertIn("proto=tcp", targets.load("nfs-tcp")["MOUNT_OPTS"])

        # runner.host_endpoints resolves LOCAL_TARGET + SHARED_TARGET to the two POSIX tier roots
        old = {k: os.environ.get(k) for k in ("LOCAL_TARGET", "SHARED_TARGET")}
        try:
            os.environ.update(LOCAL_TARGET="local-nvme", SHARED_TARGET="nfs-rdma")
            eps, _, proto = runner.host_endpoints("t")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(proto, "posix")
        self.assertEqual(sorted(eps), ["kv_local=/mnt/nvme/kvbench", "kv_shared=/mnt/kv-nfs-rdma/kvbench"])

    def test_11_posix_fs_separation_failure_is_invalid(self) -> None:
        """Results on the same filesystem as the POSIX data: detected, refused by aeiou, INVALID."""
        sched_dir = self.tmp / "sched_fssep"
        summary = _build_schedule(sched_dir, nodes=2, vnodes=4, dram_kv_gib=0.001, tiers="shared")
        prefix = self.tmp / "fssep"
        plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id="fssep", speedup=20.0,
                              object_bytes=65536, shards=1, max_events=1200)
        data = self.tmp / "fssep_data"   # /tmp, same filesystem as the results prefix below
        data.mkdir()
        same_fs_results = self.tmp / "fssep_results"
        same_fs_results.mkdir()
        ok, issues = runner.check_fs_separation(same_fs_results, [data])
        self.assertFalse(ok)
        self.assertTrue(issues)
        with self.assertRaises(RuntimeError) as cm:
            runner.run_plan(prefix, self.tmp / "fssep_out", same_fs_results, root=self.tmp / "fssep_root",
                            endpoints=[f"kv_shared={data}"], aeiou_bin=str(AEIOU_BIN))
        self.assertIn("apart from the storage under test", str(cm.exception))

        # the same plan with results on another filesystem runs, and scoring marks the recorded
        # fs_separation failure INVALID
        tel = runner.run_plan(prefix, self.tmp / "fssep_ok_out", self.res_tmp / "fssep_ok",
                              root=self.tmp / "fssep_ok_root", endpoints=[f"kv_shared={data}"],
                              aeiou_bin=str(AEIOU_BIN))
        self.assertTrue(tel["fs_separation_ok"])
        self.assertEqual(score.score_aeiou_run(tel, schedule_summary=summary)["verdict"], "PASS")
        tel.update(fs_separation_ok=ok, fs_separation_issues=issues)
        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(scored["verdict"], "INVALID")
        self.assertTrue(any("filesystem" in r for r in scored["invalid_reasons"]), scored["invalid_reasons"])

    def test_12_posix_shape_invariance_verdicts(self) -> None:
        """P=2 vs P=8 physical clients for fixed V: identical POSIX I/O and identical PASS verdicts."""
        verdicts, fps = [], []
        for p in (2, 8):
            sched_dir, summary = self._both_tiers_schedule(f"sched_shape_p{p}", nodes=p)
            self.assertEqual(summary["topology"]["physical_hosts"], p)
            fps.append(summary["storage_io_fingerprint"])
            prefix = self.tmp / f"shape_p{p}"
            plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id=f"shape_p{p}", speedup=20.0,
                                  object_bytes=65536, shards=1)
            data = self.tmp / f"shape_p{p}_data"
            data.mkdir()
            tel = runner.run_plan(prefix, self.tmp / f"shape_p{p}_out", self.res_tmp / f"shape_p{p}",
                                  root=self.tmp / f"shape_p{p}_root", endpoints=[f"kv_local={data}", f"kv_shared={data}"],
                                  aeiou_bin=str(AEIOU_BIN))
            # executed reads may differ by a handful of timing-dependent misses; the planned I/O
            # (plan_ops, storage fingerprint) and the verdict must not
            verdicts.append((score.score_aeiou_run(tel, schedule_summary=summary)["verdict"],
                             tel["plan_ops"], tel["bytes_written"], tel["storage_io_fingerprint"]))
        self.assertEqual(fps[0], fps[1])
        self.assertEqual(verdicts[0], verdicts[1])
        self.assertEqual(verdicts[0][0], "PASS")

    # ------------------------------------------------------------------
    # 13-16. Regression tests: multi-client shared tier, M2 lag, M3 staging, FS_DIRECT -> O_DIRECT
    # ------------------------------------------------------------------
    def test_13_two_clients_share_posix_tier_without_wiping(self) -> None:
        """Two physical clients on one shared POSIX directory, run as aeiou ranks of one fleet
        abstract: neither empties the shared tier under the other, cross-client reads succeed,
        and both clients score."""
        import threading
        sched_dir = self.tmp / "sched_mc"
        summary = _build_schedule(sched_dir, nodes=2, vnodes=2, dram_kv_gib=0.001, tiers="shared")
        prefixes = []
        for n in (0, 1):
            pfx = self.tmp / f"mc_p{n}"
            plan.compile_schedule(sched_dir, pfx, node=n, protocol="posix", run_id="mc", speedup=20.0,
                                  object_bytes=65536, shards=1)
            prefixes.append(pfx)
        fleet = self.tmp / "mc_fleet"
        self.assertEqual(plan.merge_fleet(prefixes, fleet)["clients"], 2)
        fleet_ast = fleet.with_name("mc_fleet.ast.json")

        gets, puts = [set(), set()], [set(), set()]
        for n in (0, 1):
            for line in (sched_dir / f"node{n}.jsonl").read_text().splitlines()[1:]:
                r = json.loads(line)
                gets[n] |= set(r.get("get_shared", []))
                for _, bs in r.get("put_shared", []):
                    puts[n] |= set(bs)
        cross = len(gets[1] & (puts[0] - puts[1])) + len(gets[0] & (puts[1] - puts[0]))
        self.assertGreater(cross, 0, "schedule must have cross-client reads")

        shared = self.tmp / "mc_shared"
        shared.mkdir()
        port = _free_port()
        results = {}

        def go(n):
            try:
                results[n] = runner.run_plan(
                    prefixes[n], self.tmp / f"mc_out{n}", self.res_tmp / "mc", root=self.tmp / f"mc_root{n}",
                    endpoints=[f"kv_shared={shared}"], aeiou_bin=str(AEIOU_BIN),
                    ranks=2, rank=n, coordinator=f"127.0.0.1:{port}", fleet_ast=fleet_ast)
            except Exception as e:  # noqa: BLE001
                results[n] = e

        th = [threading.Thread(target=go, args=(0,))]
        th[0].start()
        time.sleep(0.5)
        th.append(threading.Thread(target=go, args=(1,)))
        th[1].start()
        for t in th:
            t.join()
        for n in (0, 1):
            self.assertIsInstance(results[n], dict, f"client {n}: {results[n]}")
        tels = [results[0], results[1]]
        for n, t in enumerate(tels):
            self.assertEqual((t["ranks"], t["rank"]), (2, n))
            self.assertIn("--ranks", t["aeiou_cmd"])
            self.assertGreater(t["bytes_read"], 0)
            self.assertEqual(t["per_turn_gets"], {"unknown_open_answers": 0, "mismatched_paths": 0})
            misses = sum(x["get_misses"] for x in t["turns"] if x.get("get_misses") is not None)
            self.assertEqual(t["plan_ops"]["get"], t["by_kind"].get("read", 0) + misses)
            self.assertLess(misses / t["plan_ops"]["get"], 0.01, f"client {n} misses {misses}")
        files = [p for p in shared.rglob("*") if p.is_file() and p.name != ".aeiou-namespace.json"]
        names = {p.name for p in files}
        writes = sum(t["by_kind"].get("write", 0) for t in tels)
        # both clients' objects survive (the two seed objects share one key)
        self.assertGreaterEqual(len(files), writes - 1, f"files={len(files)} writes={writes}")
        only0 = {f"mc_b{b}_s0.data" for b in puts[0] - puts[1]}
        only1 = {f"mc_b{b}_s0.data" for b in puts[1] - puts[0]}
        self.assertTrue(only0, "client 0 writes blocks of its own")
        self.assertTrue(only0 <= names, f"client 0 objects missing: {sorted(only0 - names)[:5]}")
        if only1:
            self.assertTrue(only1 <= names, f"client 1 objects missing: {sorted(only1 - names)[:5]}")
        scored = score.score_telemetry(tels, summary)
        self.assertNotEqual(scored["verdict"], "INVALID", scored["why"])
        self.assertIsNotNone(scored["gates_detail"]["M2"]["lag_p99_ms"])
        print(f"\n[multi-client POSIX] cross-client read blocks={cross} files={len(files)} writes={writes} "
              f"read0={tels[0]['bytes_read']} read1={tels[1]['bytes_read']} "
              f"M4={scored['gates_detail']['M4']['raw_miss_frac']} verdict={scored['verdict']} ({scored['why']})")

    def test_14_m2_lag_p99_from_aeiou_and_threshold_fails(self) -> None:
        sched_dir, summary = self._both_tiers_schedule("sched_m2")
        prefix = self.tmp / "m2"
        plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id="m2", speedup=20.0,
                              object_bytes=65536, shards=1)
        data = self.tmp / "m2_data"
        data.mkdir()
        tel = runner.run_plan(prefix, self.tmp / "m2_out", self.res_tmp / "m2", root=self.tmp / "m2_root",
                              endpoints=[f"kv_local={data}", f"kv_shared={data}"], aeiou_bin=str(AEIOU_BIN))
        lag = json.loads((Path(tel["results_dir"]) / "report.json").read_text())["result"]["timeline"]["lag"]
        self.assertIn("p99_ns", lag)
        self.assertNotIn("p95_ns", lag)
        self.assertIsNotNone(tel["timeline_lag"]["p99_ms"])
        self.assertAlmostEqual(tel["timeline_lag"]["p99_ms"], lag["p99_ns"] / 1e6, places=3)
        self.assertIsNotNone(tel["headroom"]["dispatch_lag_p99_ms"])
        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(scored["gates_detail"]["M2"]["status"], "pass")
        self.assertIsNotNone(scored["gates_detail"]["M2"]["lag_p99_ms"])
        # lag p99 at 10% of elapsed -> keep-up 0.90 < 0.95 -> FAIL (M2)
        late = json.loads(json.dumps(tel))
        late["timeline_lag"]["p99_ms"] = late["elapsed_s"] * 1000 * 0.10
        s2 = score.score_aeiou_run(late, schedule_summary=summary)
        self.assertEqual(s2["gates_detail"]["M2"]["status"], "fail")
        self.assertEqual(s2["verdict"], "FAIL")
        self.assertIn("M2", s2["fail_reasons"])
        # missing lag is never treated as zero lag
        missing = json.loads(json.dumps(tel))
        missing["timeline_lag"] = {"p95_ms": None, "max_ms": 0.0}
        s3 = score.score_aeiou_run(missing, schedule_summary=summary)
        self.assertEqual(s3["verdict"], "INVALID")
        self.assertTrue(any("lag p99 missing" in r for r in s3["invalid_reasons"]), s3["invalid_reasons"])
        print(f"\n[M2] lag p99 {tel['timeline_lag']['p99_ms']} ms, keepup {scored['gates_detail']['M2']['keepup']}")

    def test_15_m3_staging_populated_and_overflow_fails(self) -> None:
        sched_dir, summary = self._both_tiers_schedule("sched_m3")
        data = self.tmp / "m3_data"
        data.mkdir()
        prefix = self.tmp / "m3"
        man = plan.compile_schedule(sched_dir, prefix, protocol="posix", run_id="m3", speedup=20.0,
                                    object_bytes=65536, shards=1)
        self.assertGreater(man["staging_bytes"], 0)
        ast = json.loads(prefix.with_name("m3.ast.json").read_text())
        self.assertEqual(ast["actors"]["client"]["body"][0]["timeline"]["workers"][0]["staging"], man["staging_bytes"])
        tel = runner.run_plan(prefix, self.tmp / "m3_out", self.res_tmp / "m3", root=self.tmp / "m3_root",
                              endpoints=[f"kv_local={data}", f"kv_shared={data}"], aeiou_bin=str(AEIOU_BIN))
        self.assertIn("store", tel["staging"], "aeiou staging telemetry must be populated")
        self.assertEqual(tel["staging"]["store"]["capacity_bytes"], man["staging_bytes"])
        self.assertEqual(tel["staging_would_be_drops"], 0)
        self.assertEqual(score.score_aeiou_run(tel, schedule_summary=summary)["verdict"], "PASS")

        # staging smaller than one store submission: would-be drops, aeiou exits 1, kvbench scores M3 FAIL
        small = self.tmp / "m3_small"
        plan.compile_schedule(sched_dir, small, protocol="posix", run_id="m3s", speedup=20.0,
                              object_bytes=65536, shards=1, staging_bytes=1024)
        data2 = self.tmp / "m3_small_data"
        data2.mkdir()
        tel2 = runner.run_plan(small, self.tmp / "m3_small_out", self.res_tmp / "m3_small",
                               root=self.tmp / "m3_small_root",
                               endpoints=[f"kv_local={data2}", f"kv_shared={data2}"], aeiou_bin=str(AEIOU_BIN))
        self.assertTrue(tel2["staging_overflow"])
        self.assertGreater(tel2["staging_would_be_drops"], 0)
        s2 = score.score_aeiou_run(tel2, schedule_summary=summary)
        self.assertTrue(s2["validity"]["headroom"][0]["passed"])
        self.assertEqual(s2["gates_detail"]["M3"]["status"], "fail")
        self.assertEqual(s2["verdict"], "FAIL", s2["why"])
        self.assertIn("M3", s2["fail_reasons"])
        nost = json.loads(json.dumps(tel))
        nost["staging"] = {}
        nost["staging_would_be_drops"] = 0
        self.assertEqual(score.score_aeiou_run(nost, schedule_summary=summary)["verdict"], "INVALID")
        print(f"\n[M3] staging capacity {man['staging_bytes']} B peak {tel['staging']['store']['peak_bytes']} B; "
              f"overflow drops={tel2['staging_would_be_drops']} verdict={s2['verdict']}")

    def test_16_posix_fs_direct_uses_o_direct(self) -> None:
        """FS_DIRECT=1 on a POSIX target reaches aeiou as --cache direct (O_DIRECT) and passes."""
        sched_dir, summary = self._both_tiers_schedule("sched_direct")
        local = self.tmp / "direct_local"
        shared = self.tmp / "direct_nfs"
        local.mkdir()
        shared.mkdir()
        tdir = self.tmp / "targets"
        tdir.mkdir()
        (tdir / "t-local.env").write_text(f"BACKEND=fs\nFS_ROOT={local}\nFS_DIRECT=1\n")
        (tdir / "t-shared.env").write_text(f"BACKEND=fs\nFS_ROOT={shared}\nFS_DIRECT=1\n")
        old_dir = targets.DIR
        old_env = {k: os.environ.get(k) for k in ("LOCAL_TARGET", "SHARED_TARGET")}
        try:
            targets.DIR = str(tdir)
            os.environ.update(LOCAL_TARGET="t-local", SHARED_TARGET="t-shared")
            rc = runner.main(["host", "--schedule", str(sched_dir), "--node", "0",
                              "--out", str(self.tmp / "direct_out"), "--run-id", "direct", "--speedup", "20",
                              "--shards-per-block", "1", "--results-prefix", str(self.res_tmp / "direct")])
        finally:
            targets.DIR = old_dir
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(rc, 0)
        tel = json.loads((self.tmp / "direct_out" / "telemetry.json").read_text())
        self.assertEqual(tel["posix_cache"], "direct")
        self.assertIn("--cache", tel["aeiou_cmd"])
        self.assertEqual(tel["aeiou_cmd"][tel["aeiou_cmd"].index("--cache") + 1], "direct")
        rep = json.loads((Path(tel["results_dir"]) / "report.json").read_text())
        self.assertIn("direct", json.dumps(rep.get("cache", "")).lower())
        self.assertGreater(tel["bytes_read"], 0)
        scored = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(scored["verdict"], "PASS", scored["why"])
        print(f"\n[O_DIRECT] cache={rep.get('cache')} verdict={scored['verdict']}")


# ----------------------------------------------------------------------
# 17-19. Bug-sweep regressions: controller multi-client path (lib.sh run_all), unused targets /
# mixed POSIX local + S3 shared, staging drops counted to the end of the replay
# ----------------------------------------------------------------------
def _sweep_schedule(out_dir: Path, nodes: int, tiers: str) -> None:
    argv = [sys.executable, str(KV / "schedule.py"), "build", "--trace", str(MINI), "--out", str(out_dir),
            "--model", "tiny-test", "--gpu", "H100", "--tp", "2", "--prefill-tps", "200000",
            "--decode-tps", "2000", "--preset", "write-through", "--tiers", tiers, "--hbm-kv-gib", "0.005",
            "--nodes", str(nodes), "--dram-kv-gib", "0.001", "--vnodes", str(max(nodes, 2)),
            "--shared-cap-gib", "100", "--seed", "42"]
    if tiers in ("local", "both"):
        argv += ["--local-cap-gib", "100"]
    subprocess.run(argv, check=True, stdout=subprocess.DEVNULL)


class TestBugSweepRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="kvbench_sweep_", dir="/tmp"))
        res_base = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path("/tmp")
        self.res_tmp = Path(tempfile.mkdtemp(prefix="kvbench_sweep_res_", dir=str(res_base)))
        # target files must live in kvbench/targets (runner.py host subprocesses read targets.DIR)
        self.tdir = KV / "targets"
        self._made = []

    def tearDown(self) -> None:
        for f in self._made:
            f.unlink(missing_ok=True)
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.res_tmp, ignore_errors=True)

    def _write_target(self, name: str, text: str) -> None:
        f = self.tdir / f"{name}.env"
        f.write_text(text)
        self._made.append(f)

    def _target_env(self, **targets_: str) -> dict:
        env = dict(os.environ)
        env["KVBENCH_RESULTS"] = str(self.res_tmp)
        env.update(targets_)
        return env

    def test_17_controller_two_clients_posix_and_stale_shared_tier(self) -> None:
        """lib.sh run_all with HOSTS > 1: fleet abstract + aeiou ranks, shared tier emptied once by
        rank 0 (stale objects from an earlier run are gone), both clients read everything."""
        sched = self.tmp / "sched2"
        _sweep_schedule(sched, 2, "shared")
        shared = self.tmp / "shared"
        shared.mkdir()
        (shared / "stale_from_earlier_run.data").write_bytes(b"x" * 4096)
        self._write_target("sweep-shared", f"BACKEND=fs\nFS_ROOT={shared}\nFS_DIRECT=1\n")
        cluster = self.tmp / "cluster.env"
        cluster.write_text("HOSTS=(a b)\nSHARED_TARGET=sweep-shared\n")
        env = dict(os.environ, LOCAL="1", CLUSTER_ENV=str(cluster), KVBENCH_RESULTS=str(self.res_tmp))
        p = subprocess.run(["bash", "-c", f'cd "{KV}" && source ./lib.sh && run_all "{sched}" "{self.tmp / "out"}" '
                            "--speedup 20 --shards-per-block 1 --duration 5 --run-id sweepmc"],
                           env=env, capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("unbound variable", p.stderr)
        self.assertFalse((shared / "stale_from_earlier_run.data").exists(), "rank 0 must empty the shared tier once")
        tels = []
        for n in (0, 1):
            tel = json.loads((self.tmp / "out" / f"node{n}" / "telemetry.json").read_text())
            self.assertEqual((tel["ranks"], tel["rank"]), (2, n))
            self.assertEqual(tel["posix_cache"], "direct")
            misses = tel["plan_ops"]["get"] - tel["by_kind"].get("read", 0)
            self.assertLess(misses / tel["plan_ops"]["get"], 0.01, f"client {n} misses {misses}")
            tels.append(tel)
        summary = json.loads((sched / "summary.json").read_text())
        scored = score.score_telemetry(tels, summary)
        self.assertEqual(scored["verdict"], "PASS", scored["why"])
        print(f"\n[lib.sh 2 clients] verdict={scored['verdict']} reads={[t['by_kind'].get('read') for t in tels]}")

    def test_18_unused_targets_and_mixed_posix_local_s3_shared(self) -> None:
        """Endpoints/protocol flags only for the namespaces the plan declares; FS_DIRECT only from the
        POSIX targets in use; local NVMe (POSIX) + shared S3 runs with compatible APIs."""
        local = self.tmp / "local"
        shared = self.tmp / "shared"
        local.mkdir()
        shared.mkdir()
        self._write_target("sweep-local", f"BACKEND=fs\nFS_ROOT={local}\nFS_DIRECT=1\n")
        self._write_target("sweep-shared", f"BACKEND=fs\nFS_ROOT={shared}\nFS_DIRECT=0\n")

        def host(tag, sched, **tg):
            env = self._target_env(**tg)
            p = subprocess.run([sys.executable, str(KV / "runner.py"), "host", "--schedule", str(sched),
                                "--node", "0", "--out", str(self.tmp / f"out_{tag}"), "--run-id", tag,
                                "--speedup", "20", "--duration", "4", "--shards-per-block", "1",
                                "--results-prefix", str(self.res_tmp / tag)],
                               env=env, capture_output=True, text=True, timeout=600)
            self.assertEqual(p.returncode, 0, p.stdout[-2000:] + p.stderr[-2000:])
            return json.loads((self.tmp / f"out_{tag}" / "telemetry.json").read_text())

        s_local = self.tmp / "sched_local"
        _sweep_schedule(s_local, 1, "local")
        tel = host("localonly", s_local, LOCAL_TARGET="sweep-local", SHARED_TARGET="sweep-shared")
        eps = [c for c in tel["aeiou_cmd"] if c.startswith("kv_")]
        self.assertEqual(eps, [f"kv_local={local}"])
        self.assertEqual(tel["posix_cache"], "direct")

        s_shared = self.tmp / "sched_shared"
        _sweep_schedule(s_shared, 1, "shared")
        tel = host("sharedonly", s_shared, LOCAL_TARGET="sweep-local", SHARED_TARGET="sweep-shared")
        eps = [c for c in tel["aeiou_cmd"] if c.startswith("kv_")]
        self.assertEqual(eps, [f"kv_shared={shared}"])
        # the unused local target's FS_DIRECT=1 must not force O_DIRECT on the shared tier (FS_DIRECT=0)
        self.assertEqual(tel["posix_cache"], "per-open")
        self.assertNotIn("--cache", tel["aeiou_cmd"])

        if not MINIO_BIN.is_file():
            self.skipTest(f"missing MinIO binary at {MINIO_BIN}")
        port = _free_port()
        mproc = subprocess.Popen([str(MINIO_BIN), "server", str(self.tmp / "minio"), "--address", f"127.0.0.1:{port}"],
                                 env=dict(os.environ, MINIO_ROOT_USER="minioadmin", MINIO_ROOT_PASSWORD="minioadminpass"),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(60):
                try:
                    urllib.request.urlopen(f"{url}/minio/health/live", timeout=1)
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.5)
            _sigv4_put_bucket(url, "kvbench", "minioadmin", "minioadminpass")
            self._write_target("sweep-s3", f"BACKEND=s3\nS3_ENDPOINT={url}\n")
            s_both = self.tmp / "sched_both"
            _sweep_schedule(s_both, 1, "both")
            tel = host("mixed", s_both, LOCAL_TARGET="sweep-local", SHARED_TARGET="sweep-s3",
                       AWS_ACCESS_KEY_ID="minioadmin", AWS_SECRET_ACCESS_KEY="minioadminpass",
                       AWS_REGION="us-east-1", AWS_ALLOW_HTTP="true")
            cmd = tel["aeiou_cmd"]
            self.assertEqual(cmd[cmd.index("--posix") + 1], "io_uring")
            self.assertIn("--cache", cmd)
            self.assertEqual(tel["posix_cache"], "direct")
            self.assertGreater(tel["bytes_read"], 0)
            self.assertTrue(any(local.rglob("*.data")), "local tier objects written on POSIX")
        finally:
            mproc.terminate()
            mproc.wait()

    def test_19_staging_drops_counted_over_the_whole_replay(self) -> None:
        """aeiou stops at the first staging would-be drop by default; kvbench runs with
        --on-certain-failure continue so every drop is counted and the replay completes."""
        sched = self.tmp / "sched_m3"
        _sweep_schedule(sched, 1, "shared")
        prefix = self.tmp / "m3"
        plan.compile_schedule(sched, prefix, protocol="posix", run_id="m3c", speedup=20.0,
                              object_bytes=65536, shards=1, staging_bytes=1024)
        data = self.tmp / "m3_data"
        data.mkdir()
        tel = runner.run_plan(prefix, self.tmp / "m3_out", self.res_tmp / "m3", root=self.tmp / "m3_root",
                              endpoints=[f"kv_shared={data}"], aeiou_bin=str(AEIOU_BIN))
        self.assertIn("--on-certain-failure", tel["aeiou_cmd"])
        self.assertEqual(tel["aeiou_cmd"][tel["aeiou_cmd"].index("--on-certain-failure") + 1], "continue")
        self.assertTrue(tel["staging_overflow"])
        writes = tel["by_kind"].get("write", 0)
        self.assertGreater(writes, 10)
        self.assertGreater(tel["staging_would_be_drops"], 1)
        summary = json.loads((sched / "summary.json").read_text())
        s = score.score_aeiou_run(tel, schedule_summary=summary)
        self.assertEqual(s["gates_detail"]["M3"]["status"], "fail")
        self.assertEqual(s["verdict"], "FAIL", s["why"])
        print(f"\n[M3 continue] writes={writes} drops={tel['staging_would_be_drops']} verdict={s['verdict']}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
