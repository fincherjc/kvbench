# Vendor-neutral S3-over-RDMA (`--s3 verbs`)

kvbench can drive S3 over RDMA through a vendor-neutral transport in aeiou, on branch
`feat/s3-rdma-verbs` of aeiou. It uses the standard Linux RDMA verbs library (`libibverbs`)
and Linux `dma-buf` memory descriptors, in the style of the SNIA Accelerated Object I/O
Technical Working Group work and public Intel demonstrations of S3-over-RDMA with `dma-buf`
and standard RDMA verbs. It needs no NVIDIA cuObject, AMD hipObject, CUDA, or ROCm library.

## Build and select

~~~bash
# in the aeiou checkout, branch feat/s3-rdma-verbs
cd runner && cargo build --release --locked -p aeiou --features rdma-verbs
~~~

- The feature is off by default. Default builds gain no crates and do not link libibverbs;
  `libibverbs.so.1` is opened at run time (override with `AEIOU_IBVERBS_LIB`) and is never bundled.
- Select it with `aeiou run ... --s3 verbs`, or in kvbench with target `s3-rdma-verbs`
  (`kvbench/targets/s3-rdma-verbs.env`: `BACKEND=s3`, `S3_MODE=verbs`).
- Endpoint and credentials: `S3_RDMA_ENDPOINT` or `AWS_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`,
  `AWS_SECRET_ACCESS_KEY`, optional `AWS_REGION` and `AWS_SESSION_TOKEN`.
- Device: `AEIOU_RDMA_VERBS_DEVICE` names the RDMA device; otherwise the first one is used.

There is no TCP fallback. A binary built without the feature, a missing `libibverbs.so.1`,
no RDMA device, a failed memory registration, or a missing or failing `x-amz-rdma-reply`
stops the run with an error that says what to fix. Objects larger than `--object-part-mib`
would need a multipart upload over HTTP, so `--s3 verbs` refuses them instead.

## How it compares with cuObject and hipObject

| | `--s3 rdma` (cuObject) | AMD hipObject | `--s3 verbs` |
|---|---|---|---|
| Client library | NVIDIA `libcuobjclient.so` | AMD `hipObject` | rdma-core `libibverbs.so.1` |
| Build flag | `--features cuobj` | (sibling branch `feat/amd-hipobject`) | `--features rdma-verbs` |
| Transport expectation | Dynamic Connection (DC) on ConnectX | Reliable Connection (RC) | RC assumed; see limitations |
| Memory | host buffers registered by cuObject | GPU or host memory | host buffers; `dma-buf` registration available in the module API |

All three share the same control plane idea: the client signs a request carrying
`x-amz-rdma-token`, sends an empty HTTP body, and requires `x-amz-rdma-reply` in the response.
The server is the RDMA initiator and reads or writes the client's registered memory.

## Memory

- Host buffers are page-aligned `mmap` slabs, registered once with `ibv_reg_mr` and reused
  from a pool; the pool deregisters them when it is dropped.
- `dma-buf`: `ibv_reg_dmabuf_mr` is looked up optionally. A `dma-buf` is just a file
  descriptor from its exporter, so memory exported by Intel Level Zero, or by other vendors'
  exporters, can be registered without vendor headers. aeiou's S3 object path reads and
  writes host buffers today, so `dma-buf` registration is exposed by the module API and
  exercised by the mock tests, not yet by kvbench runs.

## Wire format (draft)

The token layout is a documented placeholder, not a claim to match a vendor or final SNIA
encoding:

- default: `kvverbs1:<transport>:<op>:<addr hex>:<rkey hex>:<len>`, where transport is
  `verbs-rc` (host memory) or `verbs-dmabuf-rc` (`dma-buf`).
- `AEIOU_RDMA_VERBS_TOKEN_FORMAT=template` with `AEIOU_RDMA_VERBS_TOKEN_TEMPLATE` substitutes
  `{transport}`, `{op}`, `{addr}`, `{rkey}`, `{lkey}`, `{len}`, so a lab can match its server.
- Reply: `x-amz-rdma-reply` must be present and non-empty and not start with `error` or
  `fail`; `bytes=<n>` in it, if present, gives the transferred length.
  `AEIOU_RDMA_VERBS_REPLY_PREFIX` optionally requires a prefix.

The transport creates no queue pairs and exchanges no connection information. A real
S3/RDMA server must accept this token layout, or the layout must be aligned with the server
and with the finalized SNIA specification.

## What is tested, and what needs hardware

Tested on the build box (no RDMA NIC, no libibverbs installed), with unit tests in
`runner/aeiou/src/rdma_verbs.rs` using a mock verbs implementation and a local mock HTTP server:

- token encoding and decoding, template substitution, range checks;
- SigV4 signing with `x-amz-rdma-token` in SignedHeaders;
- `x-amz-rdma-reply` validation;
- buffer pool alignment, reuse, `dma-buf` registration through the mock, deregistration on drop;
- the full lifecycle: register, encode token, sign, send, verify reply, deregister;
- error paths: missing library, zero devices, missing or failed reply.

Also checked from the command line: `--s3 verbs` on a default build is refused with the
rebuild hint, and on a `--features rdma-verbs` build without libibverbs it fails with the
install hint.

Not tested, and needing hardware: loading a real `libibverbs`, opening a real RDMA device,
real `ibv_reg_mr` / `ibv_reg_dmabuf_mr`, and any transfer against an S3/RDMA server over
RoCEv2 or InfiniBand. No performance numbers exist for this transport.

## MLCommons vendor-neutrality

A verbs/`dma-buf` path lets submitters without a vendor storage SDK run S3 over RDMA with the
same op stream (`storage_io_fingerprint`) as the other S3 targets. That helps answer the
question of whether a vendor without `libcuobjclient.so` can compete on equal footing. Until
the hardware validation above is done, treat `--s3 verbs` as an experimental transport, not
a submission path.
