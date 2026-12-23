# PR Summary: S3 Timelines, Direct-PUT KV Object Semantics, and Optional cuobj S3/RDMA Transport

S3 is the S3-compatible object API. KV means key-value. RDMA is remote direct memory access.

- **Base commit:** [`fb85f5a6`](https://github.com/FileSystemGuy/aeiou/commit/fb85f5a6) in [FileSystemGuy/aeiou](https://github.com/FileSystemGuy/aeiou)
- **Branch name used while preparing the patches:** `feat/s3-timeline-cuobj`. The patches in this directory are the published form; this repository does not depend on a local aeiou checkout path.
- **Cargo.lock:** Unchanged (zero new external crates; `--locked` passes for both default and `--features cuobj` builds)

## Commits

1. **`8bf40f51` — Enable timeline execution on S3 object namespaces**
   - Lifts the `if used.s3` timeline guard in `runner/aeiou/src/main.rs`.
   - Adds `object::warm()` (called from `run.rs` and `uring.rs` ahead of timeline `t0`) to pre-initialize the tokio worker runtime before planned-time scheduling begins.
   - Adds an S3 integration test `object::a_timeline_with_an_object_namespace_runs_on_s3_blocking_and_async` exercising multi-lane KV timelines on S3 under both `--s3 blocking` and `--s3 async`. kvbench self-tests do not run this aeiou test.

2. **`5b0de007` — Add `--object-direct-put` for zero-CopyObject KV writes on S3**
   - Adds `--object-direct-put` CLI (command-line interface) flag (`main.rs`, `options.rs`) and `object::set_direct_put` / `object::copy_count` tracking (`object.rs`).
   - Stages single-shot `.tmp` uploads in memory on `Close` and flushes them as a single direct `PUT` straight to the final destination key on `Rename`, eliminating the `PUT .tmp + CopyObject + DELETE .tmp` round-trip on S3 while preserving POSIX (local-file interface) `rename` semantics on POSIX namespaces.
   - Reports top-level `object_direct_put` and `object_copy_objects` fields in the JSON (JavaScript Object Notation) report without altering `result.object`.
   - Adds an S3 integration test `object::direct_put_eliminates_copy_object_on_s3_kv_writes` verifying: (a) `.tmp + rename` without flag produces 3 `CopyObject` calls; (b) `.tmp + rename` with `--object-direct-put` produces 0 `CopyObject` calls with exact fingerprint and `HEAD`/`GET`/`DELETE` parity; (c) native direct-PUT KV timeline (`open NAME.data -> write -> close -> stat -> read -> unlink`) produces 0 `CopyObject` calls. kvbench self-tests do not run this aeiou test.

3. **`3177b33c` — Add optional `cuobj` S3/RDMA transport (`--features cuobj`, `--s3 rdma`)**
   - Adds optional Cargo feature `cuobj = ["object"]` (OFF by default) with zero new external crates and zero compile-time CUDA (Compute Unified Device Architecture) dependency.
   - Adds `runner/aeiou/csrc/cuobj_shim.c` (compiled with system `cc`/`ar` in `build.rs` only when `CARGO_FEATURE_CUOBJ` is set) dynamically loading `libcuobjclient.so.1` via `dlopen`/`dlsym` using the exact Itanium C++ ABI (application binary interface) symbols verified against NVIDIA `multi_storage_client 1.7.0`.
   - Adds `runner/aeiou/src/cuobj.rs`: page-aligned `mmap` pre-registered host buffer pool (`RegisteredPool`), pure-Rust AWS SigV4 (Signature Version 4) signer carrying `x-amz-rdma-token` and `UNSIGNED-PAYLOAD` with empty HTTP body, strict `x-amz-rdma-reply` header validation with no silent TCP fallback, and 5 unit tests (SigV4 signing, mock HTTP server + mock RDMA (remote direct memory access) provider GET/PUT, missing `x-amz-rdma-reply` error, missing `libcuobjclient.so` error, buffer-pool registration & reuse).
   - Wires `--s3 rdma` in `backend.rs`, `object.rs`, `endpoint.rs`, and `main.rs`: fails cleanly when built without `--features cuobj`, and fails loudly without TCP fallback when `libcuobjclient.so` is unavailable.

## Verification

This note records the patch series shipped in `third_party/aeiou-pr/`. kvbench self-tests build
`bin/aeiou` with `scripts/build_aeiou.sh` and run the Python suite in `kvbench/tests/`. They do
not download or start an external object server.

Historical pass counts from the original patch preparation are omitted here. They depended on a
local object-server binary and a thread setting, and a reader of this repository cannot reproduce
those counts from the published files alone.

Build the driver from the kvbench repository root:

```bash
./scripts/build_aeiou.sh --copy
./scripts/build_aeiou.sh --cuobj --copy
```

## Patch Series

- `0001-Enable-timeline-execution-on-S3-object-namespaces.patch`
- `0002-Add-object-direct-put-for-zero-CopyObject-KV-writes-.patch`
- `0003-Add-optional-cuobj-S3-RDMA-transport-features-cuobj-.patch`

## Caveats

- Hardware RDMA data transfer against a live S3/RDMA server needs `libcuobjclient.so.1`, a ConnectX NIC (network interface card), and a cuObject configuration file selected by `CUOBJ_ENV_PATH_JSON` (default `/etc/cuobj.json`). NVIDIA's cuObject getting-started notes require CUDA Toolkit 13.1.1 or later and a compatible NVIDIA GPU driver ([getting started](https://docs.nvidia.com/gpudirect-storage/cuobject/cuobject-client-release-notes/getting-started.html)). kvbench writes `cuobj.json` and selects it with `CUOBJ_ENV_PATH_JSON`. `cufile.json` is a GPUDirect Storage file and is not the cuObject configuration selector.
- The aeiou S3 integration tests named above are part of the patch series. They are not part of the kvbench self-test.
