# PR Summary: S3 Timelines, Direct-PUT KV Object Semantics, and Optional cuobj S3/RDMA Transport

- **Base commit:** `fb85f5a6`
- **Branch:** `feat/s3-timeline-cuobj` (local in `/workspace/aeiou`, nothing pushed)
- **Cargo.lock:** Unchanged (zero new external crates; `--locked` passes for both default and `--features cuobj` builds)

## Commits

1. **`8bf40f51` — Enable timeline execution on S3 object namespaces**
   - Lifts the `if used.s3` timeline guard in `runner/aeiou/src/main.rs`.
   - Adds `object::warm()` (called from `run.rs` and `uring.rs` ahead of timeline `t0`) to pre-initialize the tokio worker runtime before planned-time scheduling begins.
   - Adds MinIO integration test `object::a_timeline_with_an_object_namespace_runs_on_s3_blocking_and_async` exercising multi-lane KV timelines on S3 under both `--s3 blocking` and `--s3 async`.

2. **`5b0de007` — Add `--object-direct-put` for zero-CopyObject KV writes on S3**
   - Adds `--object-direct-put` CLI flag (`main.rs`, `options.rs`) and `object::set_direct_put` / `object::copy_count` tracking (`object.rs`).
   - Stages single-shot `.tmp` uploads in memory on `Close` and flushes them as a single direct `PUT` straight to the final destination key on `Rename`, eliminating the `PUT .tmp + CopyObject + DELETE .tmp` round-trip on S3 while preserving POSIX `rename` semantics on POSIX namespaces.
   - Reports top-level `object_direct_put` and `object_copy_objects` fields in the JSON report without altering `result.object`.
   - Adds MinIO integration test `object::direct_put_eliminates_copy_object_on_s3_kv_writes` verifying: (a) `.tmp + rename` without flag produces 3 `CopyObject` calls; (b) `.tmp + rename` with `--object-direct-put` produces 0 `CopyObject` calls with exact fingerprint and `HEAD`/`GET`/`DELETE` parity; (c) native direct-PUT KV timeline (`open NAME.data -> write -> close -> stat -> read -> unlink`) produces 0 `CopyObject` calls.

3. **`3177b33c` — Add optional `cuobj` S3/RDMA transport (`--features cuobj`, `--s3 rdma`)**
   - Adds optional Cargo feature `cuobj = ["object"]` (OFF by default) with zero new external crates and zero compile-time CUDA dependency.
   - Adds `runner/aeiou/csrc/cuobj_shim.c` (compiled with system `cc`/`ar` in `build.rs` only when `CARGO_FEATURE_CUOBJ` is set) dynamically loading `libcuobjclient.so.1` via `dlopen`/`dlsym` using the exact Itanium C++ ABI symbols verified against NVIDIA `multi_storage_client 1.7.0`.
   - Adds `runner/aeiou/src/cuobj.rs`: page-aligned `mmap` pre-registered host buffer pool (`RegisteredPool`), pure-Rust AWS SigV4 signer carrying `x-amz-rdma-token` and `UNSIGNED-PAYLOAD` with empty HTTP body, strict `x-amz-rdma-reply` header validation with no silent TCP fallback, and 5 unit tests (SigV4 signing, mock HTTP server + mock RDMA provider GET/PUT, missing `x-amz-rdma-reply` error, missing `libcuobjclient.so` error, buffer-pool registration & reuse).
   - Wires `--s3 rdma` in `backend.rs`, `object.rs`, `endpoint.rs`, and `main.rs`: fails cleanly when built without `--features cuobj`, and fails loudly without TCP fallback when `libcuobjclient.so` is unavailable.

## Verification

- **Local MinIO:** `minio.linux-amd64.RELEASE.2025-09-07T16-13-09Z` installed at `~/.local/aeiou-tools/minio`, SHA-256 verified `7c5bd8512c6e966455b1d198209358b2d191c77a83ab377c4073281065fb855f`.
- **Default release build:** `cargo build --release --locked --bin aeiou --bin aeiou-trace` — PASS
- **RDMA release build:** `cargo build --release --locked --features cuobj --bin aeiou --bin aeiou-trace` — PASS
- **Default MinIO `object::` integration tests (`--test-threads=4`):** 22 passed, 0 failed
- **Default `options::` tests:** 7 passed, 0 failed
- **Default lib `object::` unit tests:** 7 passed, 0 failed
- **`--features cuobj` unit tests (`cuobj::tests::*`):** 5 passed, 0 failed
- **`--features cuobj` integration test (`object::s3_rdma_*`):** 1 passed, 0 failed

## Patch Series

- `0001-Enable-timeline-execution-on-S3-object-namespaces.patch`
- `0002-Add-object-direct-put-for-zero-CopyObject-KV-writes-.patch`
- `0003-Add-optional-cuobj-S3-RDMA-transport-features-cuobj-.patch`

## Caveats

- Hardware RDMA data transfer against a live S3/RDMA server + ConnectX NIC requires `libcuobjclient.so.1` and `cufile.json` on a GPU/RDMA node; on this non-RDMA box, the full wire contract (SigV4 signing with `x-amz-rdma-token`, `x-amz-rdma-reply` verification, no-TCP-fallback error paths, and buffer-pool registration/reuse) is verified via local mock HTTP server + mock RDMA provider tests.
- Running all 22 MinIO integration tests simultaneously on 8 cores can cause scheduling jitter on tight timeline lateness assertions; `--test-threads=4` is recommended locally.
