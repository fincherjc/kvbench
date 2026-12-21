#!/usr/bin/env python3
"""S3-over-RDMA smoke test for one UVM. Run before any s3rdma benchmark.

1. Confirms the cuObject runtime and RDMA fabric are usable (CuObjEngine).
2. PUTs an object over RDMA, reads it back over plain TCP, and compares bytes.
3. PUTs an object over TCP, GETs it over RDMA into a registered buffer, and compares.
4. Times 50 RDMA GETs and 50 TCP GETs of the same object (single stream).

Usage: source cluster.env; ./venv/bin/python rdma_check.py [--target s3-rdma] [--size-mib 7]
A decline (endpoint not RDMA-enabled) raises CuObjError: there is no TCP fallback.
"""
import argparse, os, statistics, time

import boto3

import targets
from backends import S3BotoBackend


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default="s3-rdma")
    ap.add_argument("--size-mib", type=float, default=7)
    a = ap.parse_args()
    cfg = targets.load(a.target)
    n = int(a.size_mib * 2**20) // 4096 * 4096
    be = S3BotoBackend(cfg, n, get_inflight=1, put_inflight=1, rdma=True)
    print("cuObject engine: OK")
    tcp = boto3.client("s3", endpoint_url=cfg["S3_ENDPOINT"], region_name=cfg.get("AWS_REGION", "us-east-1"),
                       aws_access_key_id=cfg["AWS_ACCESS_KEY_ID"], aws_secret_access_key=cfg["AWS_SECRET_ACCESS_KEY"],
                       verify=cfg.get("S3_INSECURE") != "1")
    b = cfg["S3_BUCKET"]
    k1, k2 = "rdmacheck/put-rdma", "rdmacheck/put-tcp"

    # RDMA PUT -> TCP GET
    be._put(k1)
    buf = be.puts.all[0]
    got = tcp.get_object(Bucket=b, Key=k1)["Body"].read()
    print("RDMA PUT, TCP GET:", "MATCH" if got == bytes(buf) else f"MISMATCH ({len(got)} bytes)")

    # TCP PUT -> RDMA GET
    data = os.urandom(n)
    tcp.put_object(Bucket=b, Key=k2, Body=data)
    gbuf = be.gets.all[0]
    nb = be._get(k2)
    print(f"TCP PUT, RDMA GET: {nb} bytes,", "MATCH" if bytes(gbuf[:nb]) == data else "MISMATCH")

    for name, fn in (("RDMA", lambda: be._get(k2)), ("TCP ", lambda: tcp.get_object(Bucket=b, Key=k2)["Body"].read())):
        lat = []
        for _ in range(50):
            t = time.perf_counter(); fn(); lat.append((time.perf_counter() - t) * 1000)
        lat.sort()
        print(f"{name} GET {a.size_mib} MiB x50: p50 {statistics.median(lat):.2f} ms  p99 {lat[-1]:.2f} ms  "
              f"single-stream {n/1e6/statistics.median(lat):.2f} GB/s")
    for k in (k1, k2):
        tcp.delete_object(Bucket=b, Key=k)


if __name__ == "__main__":
    main()
