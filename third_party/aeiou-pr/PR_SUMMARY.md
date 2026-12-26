# PR Summary: S3 Timelines, Direct-PUT KV Object Semantics, and Unified S3/RDMA Transport

S3 is the S3-compatible object API. KV means key-value. RDMA is remote direct memory access.

- **Base commit:** `fb85f5a6` of the upstream aeiou repository used by `scripts/build_aeiou.sh`.
- **Cargo.lock:** Unchanged (zero new external crates; default and `--features s3-rdma` builds use `--locked`)

## Patches

1. **Enable timeline execution on S3 object namespaces**
   - Lifts the `if used.s3` timeline guard in `runner/aeiou/src/main.rs`.
   - Adds `object::warm()` (called from `run.rs` and `uring.rs` ahead of timeline `t0`) to pre-initialize the tokio worker runtime before planned-time scheduling begins.
   - Adds an S3 integration test `object::a_timeline_with_an_object_namespace_runs_on_s3_blocking_and_async` exercising multi-lane KV timelines on S3 under both `--s3 blocking` and `--s3 async`. kvbench self-tests do not run this aeiou test.

2. **Add `--object-direct-put` for zero-CopyObject KV writes on S3**
   - Adds `--object-direct-put` CLI (command-line interface) flag (`main.rs`, `options.rs`) and `object::set_direct_put` / `object::copy_count` tracking (`object.rs`).
   - Stages single-shot `.tmp` uploads in memory on `Close` and flushes them as a single direct `PUT` straight to the final destination key on `Rename`, eliminating the `PUT .tmp + CopyObject + DELETE .tmp` round-trip on S3 while preserving POSIX (local-file interface) `rename` semantics on POSIX namespaces.
   - Reports top-level `object_direct_put` and `object_copy_objects` fields in the JSON (JavaScript Object Notation) report without altering `result.object`.
   - Adds an S3 integration test `object::direct_put_eliminates_copy_object_on_s3_kv_writes` verifying: (a) `.tmp + rename` without flag produces 3 `CopyObject` calls; (b) `.tmp + rename` with `--object-direct-put` produces 0 `CopyObject` calls with exact fingerprint and `HEAD`/`GET`/`DELETE` parity; (c) native direct-PUT KV timeline (`open NAME.data -> write -> close -> stat -> read -> unlink`) produces 0 `CopyObject` calls. kvbench self-tests do not run this aeiou test.

3. **Add unified optional S3/RDMA transport (`--features s3-rdma`)**
   - Adds one optional Cargo feature, `s3-rdma`, off by default. The feature names `cuobj`, `hipobj`, and `rdma-verbs` are aliases for it.
   - `runner/aeiou/src/s3_rdma.rs` contains the shared page-aligned host buffer pool, SigV4 (Signature Version 4) request signing, HTTP control plane, and reply checks. Requests carry `x-amz-rdma-token`; responses must carry `x-amz-rdma-reply`.
   - Each provider registers memory and creates tokens. Only the selected provider's library is loaded, at run time.

## Selecting a transport

| aeiou and kvbench `S3_MODE` | Provider | Runtime library | Library path override |
|---|---|---|---|
| `rdma` (default) | cuObject, Dynamic Connection (DC) | `libcuobjclient.so.1` | `AEIOU_CUOBJ_LIB` |
| `hipobj` | hipObject 0.1.0, Reliable Connection (RC) | `libhipobj.so.0`, `libhipobj.so`, or `libhipobject.so` | `AEIOU_HIPOBJ_LIB` |
| `verbs` | standard Linux RDMA verbs | `libibverbs.so.1` | `AEIOU_IBVERBS_LIB` |

kvbench uses the single `s3-rdma` target for all three. Set `S3_MODE` or pass `--s3` to
`runner.py host`, `runner.py ceiling`, or `runner.py run`. The command line overrides the
environment, which overrides the target default.

```bash
./scripts/build_aeiou.sh --copy
./scripts/build_aeiou.sh --s3-rdma --copy
```

All transports use `S3_RDMA_ENDPOINT`, falling back to `AWS_ENDPOINT_URL`, with the usual S3
credentials. A binary built without the feature, a missing library, a failed registration, or a
missing or rejected reply fails the run. None of the transports falls back to TCP for these errors.

## Provider requirements

- **cuObject:** requires an RDMA NIC (network interface card) and a client configuration file selected by `CUOBJ_ENV_PATH_JSON` (default `/etc/cuobj.json`). `csrc/cuobj_shim.c` loads the library through its C++ ABI (application binary interface).
- **hipObject:** `AEIOU_HIPOBJ_NIC` selects the RDMA device and `AEIOU_HIPOBJ_GPU` selects the accelerator index (default `-1`). The endpoint must accept RC clients, and both ends need a path MTU (maximum transmission unit) of 4096 bytes. aeiou uses the library's application-driven token API; transfers on its shared token connection are serialized. Empty objects are rejected.
- **verbs:** `AEIOU_RDMA_VERBS_DEVICE` selects the RDMA device; otherwise the first device is used. The default draft token is `kvverbs1:<transport>:<op>:<addr hex>:<rkey hex>:<len>`. Set `AEIOU_RDMA_VERBS_TOKEN_FORMAT=template` and `AEIOU_RDMA_VERBS_TOKEN_TEMPLATE` to substitute `{transport}`, `{op}`, `{addr}`, `{rkey}`, `{lkey}`, and `{len}`. `AEIOU_RDMA_VERBS_REPLY_PREFIX` optionally requires a reply prefix, and `bytes=<n>` in a reply gives the transferred length. The module also provides optional dma-buf registration; aeiou's object path uses host buffers.

## Patch Series

- `0001-Enable-timeline-execution-on-S3-object-namespaces.patch`
- `0002-Add-object-direct-put-for-zero-CopyObject-KV-writes-.patch`
- `0003-Add-unified-optional-S3-RDMA-transport.patch`

## Caveats

- hipObject and verbs are experimental. Their unit tests use mocks; transfers against real RDMA hardware and an S3/RDMA server have not been validated.
- hipObject and verbs refuse multipart uploads. Set `--object-part-mib` larger than the objects being written. cuObject retains its existing multipart behavior.
- The verbs transport creates no queue pairs and exchanges no connection information. The server must accept its draft token format.
- The aeiou S3 integration tests are part of the patch series and are separate from the kvbench self-tests.
- kvbench does not distribute `libcuobjclient.so`, `libhipobj.so`, or `libibverbs.so`. Install the selected runtime library on each client.
