# AMD hipObject S3-over-RDMA transport (opt-in)

kvbench can drive the shared tier over S3 with AMD's hipObject library, next to the existing
NVIDIA cuObject path (`s3-rdma`, `aeiou --s3 rdma`). This is opt-in and experimental.

## Build

Build aeiou from the `feat/amd-hipobject` branch with the optional feature:

```bash
cd runner && cargo build --release --locked --features hipobj
# both vendors in one binary:
cargo build --release --locked --features "cuobj hipobj"
```

Default builds stay free of ROCm, CUDA, and HIP and gain no new dependencies. hipObject's
`libhipobj.so` is loaded at run time with `dlopen` and is never bundled. Run with
`--s3 hipobj`. `--s3 blocking`, `--s3 async`, and `--s3 rdma` are unchanged.

## Runtime requirements

- AMD hipObject 0.1.0 (AMD marks it experimental). The library it builds is `libhipobj.so`
  (soname `libhipobj.so.0`); aeiou also tries `libhipobject.so`. `AEIOU_HIPOBJ_LIB` overrides.
- An RC RoCE NIC: Broadcom Thor-2 (bnxt) or AMD Pensando Pollara (ionic). `AEIOU_HIPOBJ_NIC`
  sets hipObject's NIC hint and `AEIOU_HIPOBJ_GPU` the HIP device index (default -1).
- An endpoint that serves RC clients. cuObject uses Dynamic Connection (DC); hipObject uses
  Reliable Connection (RC). A stock `libcuobjserver` needs an RC-to-DC adapter, or use a
  gateway with an RC listener. versitygw has been described as offering an RC
  `hipobj-rc-v2` listener beside its DC listener; that is unverified here.
- Path MTU 4096 bytes end to end (jumbo frames). hipObject does not negotiate MTU.
- Target file: `kvbench/targets/s3-hipobj.env` (`BACKEND=s3`, `S3_MODE=hipobj`). The host
  path passes `S3_MODE` through to `aeiou --s3`. The `runner.py --s3` command-line choices
  and `BACKEND=s3hipobj` are not added, so `ceiling --target s3-hipobj` keeps its default
  S3 mode unless `--s3` learns `hipobj`.

## Protocol (as documented by hipObject 0.1.0)

- Control plane: S3 requests carry `x-amz-rdma-token`; responses carry `x-amz-rdma-reply`.
  The token is exactly 88 hex characters (44 packed bytes, little-endian integers):
  transport (0x00 DC, 0x01 RC), QP number, 16-byte GID, rkey, remote address, length, port, LID.
- Replies: `ok`, `err`, a three-digit status, or `200:<peer token>` for the RC handshake. A
  peer token must be RC.
- aeiou sends the request itself, as it does for cuObject: it registers a host buffer, gets a
  token from `hipObjGetRdmaToken`, signs with SigV4 including the token header, and checks the
  reply. It also asks `hipObjParseRdmaReply` to check the reply.
- No fallback: a missing feature, missing library, failed init, DC token, missing or failed
  reply, or a multipart upload (object larger than `--object-part-mib`) fails loudly.
- Counters (transport `hipobj-rc`, reply checks, DC mismatches, fallback=false) are kept in
  `hipobj::telemetry()`. They are not yet written to report.json.

## What is tested, and what is not

Unit-tested in aeiou (`cargo test --lib --features hipobj hipobj`, 13 tests): token
encode/decode round trip and field layout, length and hex validation, reply forms, DC-vs-RC
mismatch on client and peer tokens, SigV4 signing that covers `x-amz-rdma-token`, the
missing-library and missing-symbol errors, and PUT/GET against a local mock HTTP server with a
mock provider (including missing reply and 501).

Not validated: anything that loads the real `libhipobj.so`, `hipObjInit`, buffer
registration, the RC handshake ordering (hipObject's own architecture notes list it as an open
question), and end-to-end transfers. Those need AMD hardware (or hipObject's emulated-NIC CI),
the library, and an RC-capable S3 endpoint. The loaded C ABI follows `include/hipobj.h` at
0.1.0 but has not been exercised against a real library.

## Merging with cuObject

The hipObject code lives in its own module `runner/aeiou/src/hipobj.rs` behind its own
feature. It does not modify `cuobj.rs`. Shared files get small, separately named additions
(`S3Api::Hipobj`, `hipobj` fields beside the `rdma` fields, `init_hipobj`), so it can merge
beside `cuobj` and a future vendor-neutral S3/RDMA branch with only small, local conflicts.
The SigV4 and HTTP helpers are copied into `hipobj.rs` rather than shared, so neither feature
depends on the other.
