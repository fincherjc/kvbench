"""Storage backends for replay. Each takes a target config (targets.py) and exposes async
get(key) -> bytes, put(key), head(key), delete(key); a missing object raises FileNotFoundError.

  s3      S3 over HTTP(S) with obstore (Rust, async)              S3_ENDPOINT
  s3boto  S3 over HTTP(S) with boto3 in threads (client-stack control for s3rdma)
  s3rdma  S3 over RDMA with NVIDIA cuObject: boto3 control plane, payload by RDMA into
          pre-registered host buffers. No TCP fallback.           S3_RDMA_ENDPOINT or S3_ENDPOINT
  fs      POSIX files under FS_ROOT: local NVMe, NFS over TCP or NFS over RDMA (the mount decides).
          O_DIRECT by default (FS_DIRECT=0 allows the page cache). head() = stat().

Write payloads are unique per PUT: every 4 KiB page gets a fresh 16-byte stamp, so storage
dedup cannot collapse them, and the data stays incompressible.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import mmap
import os
import queue
import struct

PAGE = 4096
_stamp = itertools.count(int.from_bytes(os.urandom(6), "little") << 16)


class BufferPool:
    """Fixed set of page-aligned buffers; acquire() is exclusive until release()."""

    def __init__(self, nbytes: int, count: int, random_fill: bool):
        self.n = nbytes
        self.q = queue.Queue()
        tmpl = os.urandom(nbytes) if random_fill else None
        self.all = []
        for _ in range(max(1, count)):
            m = mmap.mmap(-1, nbytes)
            if tmpl:
                m[:] = tmpl
            self.all.append(m)
            self.q.put(m)

    def acquire(self):
        return self.q.get()

    def release(self, m):
        self.q.put(m)


def stamp(buf) -> None:
    """Make this buffer's content unique (16 bytes at the start of every 4 KiB page)."""
    s = next(_stamp)
    for off in range(0, len(buf) - 15, PAGE):
        struct.pack_into("<QQ", buf, off, s, off)


def _need(cfg, k, default=None):
    v = cfg.get(k, default)
    if v in (None, ""):
        raise SystemExit(f"{cfg.get('TARGET', 'target')}: {k} is not set (target file or cluster.env)")
    return v


# ---------------- s3 (obstore) ----------------
class S3Backend:
    def __init__(self, cfg, obj_bytes, get_inflight, put_inflight):
        import obstore
        from obstore.exceptions import NotFoundError
        from obstore.store import S3Store
        self.ob, self.NotFoundError = obstore, NotFoundError
        ep = _need(cfg, "S3_ENDPOINT")
        opts = {"allow_http": ep.startswith("http://"), "timeout": "120s", "connect_timeout": "10s",
                "pool_max_idle_per_host": str(2 * (get_inflight + put_inflight))}
        if cfg.get("S3_INSECURE") == "1":
            opts["allow_invalid_certificates"] = True
        self.store = S3Store(_need(cfg, "S3_BUCKET"), endpoint=ep, region=cfg.get("AWS_REGION", "us-east-1"),
                             access_key_id=_need(cfg, "AWS_ACCESS_KEY_ID"),
                             secret_access_key=_need(cfg, "AWS_SECRET_ACCESS_KEY"),
                             virtual_hosted_style_request=False, client_options=opts)
        self.puts = BufferPool(obj_bytes, put_inflight, random_fill=True)

    async def get(self, key):
        try:
            r = await self.ob.get_async(self.store, key)
            n = 0
            async for chunk in r.stream(min_chunk_size=8 << 20):
                n += len(chunk)  # streamed and discarded: full transfer, no reassembly
            return n
        except self.NotFoundError as e:
            raise FileNotFoundError(key) from e

    async def head(self, key):
        try:
            await self.ob.head_async(self.store, key)
        except self.NotFoundError as e:
            raise FileNotFoundError(key) from e

    async def put(self, key):
        buf = self.puts.acquire()
        try:
            stamp(buf)
            await self.ob.put_async(self.store, key, buf, use_multipart=False)
        finally:
            self.puts.release(buf)

    async def delete(self, key):
        await self.ob.delete_async(self.store, key)


# ---------------- s3boto / s3rdma (boto3 in threads) ----------------
class S3BotoBackend:
    """boto3 client in a thread pool. rdma=True moves payloads with cuObject."""

    def __init__(self, cfg, obj_bytes, get_inflight, put_inflight, rdma=False, per_op_register=False):
        import boto3
        from botocore.config import Config
        from botocore.exceptions import ClientError
        self.ClientError, self.n, self.rdma, self.per_op = ClientError, obj_bytes, rdma, per_op_register
        bcfg = dict(max_pool_connections=2 * (get_inflight + put_inflight),
                   retries={"max_attempts": 3, "mode": "standard"}, tcp_keepalive=True,
                   s3={"addressing_style": "path"})
        endpoint = _need(cfg, "S3_ENDPOINT")
        if rdma:
            if cfg.get("CUFILE_ENV_PATH_JSON"):
                os.environ["CUFILE_ENV_PATH_JSON"] = cfg["CUFILE_ENV_PATH_JSON"]  # read by libcuobjclient
            from multistorageclient.providers import _cuobj as co
            self.co = co
            self.eng = co.CuObjEngine()  # raises if no cuObject runtime / RDMA fabric
            ov = self.eng.client_config_overrides()
            bcfg.update(request_checksum_calculation=ov["request_checksum_calculation"],
                       response_checksum_validation=ov["response_checksum_validation"],
                       s3={**ov["s3"], "addressing_style": "path"})
            endpoint = cfg.get("S3_RDMA_ENDPOINT") or endpoint
        self.bucket = _need(cfg, "S3_BUCKET")
        self.s3 = boto3.client("s3", endpoint_url=endpoint, region_name=cfg.get("AWS_REGION", "us-east-1"),
                               aws_access_key_id=_need(cfg, "AWS_ACCESS_KEY_ID"),
                               aws_secret_access_key=_need(cfg, "AWS_SECRET_ACCESS_KEY"),
                               verify=cfg.get("S3_INSECURE") != "1", config=Config(**bcfg))
        self.gets = BufferPool(obj_bytes, get_inflight, random_fill=False) if rdma else None
        self.puts = BufferPool(obj_bytes, put_inflight, random_fill=True)
        self.addr = {}
        if rdma:
            self.eng.install_hooks(self.s3)
            for m in self.puts.all + self.gets.all:
                self.addr[id(m)] = co._buffer_address(m, obj_bytes)
                if not per_op_register:
                    co.register_buffer(self.addr[id(m)], obj_bytes)

    def _not_found(self, e):
        code = e.response.get("Error", {}).get("Code")
        return code in ("NoSuchKey", "404", "NotFound")

    def _rdma_call(self, buf, is_put, call):
        co, addr = self.co, self.addr[id(buf)]
        if self.per_op:
            co.register_buffer(addr, self.n)
        co._thread_state.rdma_region = (addr, self.n, is_put)
        try:
            try:
                resp = call()
            except self.ClientError as e:
                co.raise_if_declined(e.response)
                raise
            if not is_put:
                resp["Body"].read()  # empty: payload arrived by RDMA
            self.eng.check_reply(resp, is_put=is_put)
            return co.parse_rdma_bytes_transferred(resp, self.n) if not is_put else self.n
        finally:
            co._thread_state.rdma_region = None
            try:
                co._release_thread_token()
            finally:
                if self.per_op:
                    co.deregister_buffer(addr)

    def _get(self, key):
        try:
            if self.rdma:
                buf = self.gets.acquire()
                try:
                    return self._rdma_call(buf, False, lambda: self.s3.get_object(Bucket=self.bucket, Key=key))
                finally:
                    self.gets.release(buf)
            body = self.s3.get_object(Bucket=self.bucket, Key=key)["Body"]
            return sum(len(c) for c in body.iter_chunks(8 << 20))
        except self.ClientError as e:
            if self._not_found(e):
                raise FileNotFoundError(key) from e
            raise

    def _put(self, key):
        buf = self.puts.acquire()
        try:
            stamp(buf)
            if self.rdma:
                from awscrt import checksums
                crc = base64.b64encode(struct.pack(">Q", checksums.crc64nvme(memoryview(buf)))).decode()
                self._rdma_call(buf, True, lambda: self.s3.put_object(
                    Bucket=self.bucket, Key=key, Body=b"", ChecksumCRC64NVME=crc))
            else:
                buf.seek(0)
                self.s3.put_object(Bucket=self.bucket, Key=key, Body=buf, ContentLength=self.n)
        finally:
            self.puts.release(buf)

    def _head(self, key):
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key)
        except self.ClientError as e:
            if self._not_found(e):
                raise FileNotFoundError(key) from e
            raise

    async def get(self, key):
        return await asyncio.to_thread(self._get, key)

    async def put(self, key):
        await asyncio.to_thread(self._put, key)

    async def head(self, key):
        await asyncio.to_thread(self._head, key)

    async def delete(self, key):
        await asyncio.to_thread(self.s3.delete_object, Bucket=self.bucket, Key=key)


# ---------------- fs ----------------
class FsBackend:
    def __init__(self, cfg, obj_bytes, get_inflight, put_inflight):
        self.root = _need(cfg, "FS_ROOT").rstrip("/")
        os.makedirs(self.root, exist_ok=True)
        self.n = obj_bytes
        self.direct = cfg.get("FS_DIRECT", "1") == "1" and hasattr(os, "O_DIRECT")
        if self.direct and obj_bytes % PAGE:
            raise SystemExit(f"FS_DIRECT=1 needs object size divisible by 4096 (got {obj_bytes})")
        self.sync = cfg.get("FS_SYNC", "none")
        self.gets = BufferPool(obj_bytes, get_inflight, random_fill=False)
        self.puts = BufferPool(obj_bytes, put_inflight, random_fill=True)
        self.flags = os.O_DIRECT if self.direct else 0

    def _path(self, key):
        return os.path.join(self.root, key)

    def _get(self, key):
        buf = self.gets.acquire()
        try:
            fd = os.open(self._path(key), os.O_RDONLY | self.flags)
            try:
                got, mv = 0, memoryview(buf)
                while got < self.n:
                    k = os.readv(fd, [mv[got:]])
                    if k == 0:
                        break
                    got += k
                return got
            finally:
                os.close(fd)
        finally:
            self.gets.release(buf)

    def _put(self, key):
        p = self._path(key)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        buf = self.puts.acquire()
        try:
            stamp(buf)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | self.flags, 0o644)
            try:
                mv, off = memoryview(buf), 0
                while off < self.n:
                    off += os.writev(fd, [mv[off:]])
                if self.sync == "data":
                    os.fdatasync(fd)
                elif self.sync == "full":
                    os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            self.puts.release(buf)

    def _head(self, key):
        os.stat(self._path(key))

    async def get(self, key):
        return await asyncio.to_thread(self._get, key)

    async def put(self, key):
        await asyncio.to_thread(self._put, key)

    async def head(self, key):
        await asyncio.to_thread(self._head, key)

    async def delete(self, key):
        try:
            await asyncio.to_thread(os.unlink, self._path(key))
        except FileNotFoundError:
            pass


def make_backend(cfg, obj_bytes, get_inflight, put_inflight, rdma_register="pool"):
    name = cfg["BACKEND"]
    if name == "s3":
        return S3Backend(cfg, obj_bytes, get_inflight, put_inflight)
    if name == "s3boto":
        return S3BotoBackend(cfg, obj_bytes, get_inflight, put_inflight)
    if name == "s3rdma":
        return S3BotoBackend(cfg, obj_bytes, get_inflight, put_inflight, rdma=True,
                             per_op_register=rdma_register == "per-op")
    if name == "fs":
        return FsBackend(cfg, obj_bytes, get_inflight, put_inflight)
    raise SystemExit(f"unknown backend {name}")
