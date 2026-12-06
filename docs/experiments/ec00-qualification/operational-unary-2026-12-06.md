# ER-043: bounded unary owner workload observation (6 December 2026)

**Result: a scoped, reproducible operational observation; not an architecture
decision, production benchmark, or closure of EC-00/ER-043.** This result
does not revise the operator's TypeSpec/HTTP selection or imply a speedup.

## Predeclared scope and provenance

The [workload configuration](../../../tests/experiments/ec00/operational_unary_workload.json)
was committed **before measurement** in
`3bcbf817ce833e6d8376d7572e1ca44f4a32d3ed`.
The [comparator](../../../tests/experiments/ec00/operational_unary_checks.py)
was committed after a separately labeled small semantic smoke and before the
full run in `55d8d55ba7aa0a8ab96991d19025b3fe6f9dc267`
(file SHA-256 `871b36ffdd53013490c266a14ef710497294f57facc0ef983776331ffb55d9ed`).
No fixture, generated output, lock or oracle changed relative to
`7df1efb526084d24380064509f517ec725b997d8`; the harness verifies the
fixture paths against that Git revision.

The workload is the same synthetic OA owner command/query/durable-observation
shape across all arms, a proxy motivated by the EC-01 first consumer
command/query/observation path. It is **not** a sample of deployed EC-01
operations, populations or payloads. Only the existing generated Python
HTTP v2 JSON, native gRPC protobuf and direct Connect binary clients and
their existing loopback servers are used. Every revision actually commits
in the same file-backed SQLite owner oracle. No live endpoint, user
identity, credential, provider action or private payload is used.

Public candidate dependency artifacts were restored separately from
`candidates/uv.lock` without editing it (SHA-256
`96161a92636333d06bec555d8b62d99f70e0bb07614a34e4c9973f0e8af9ad6b`).
The exact production-toolchain CPython vendor archive was verified
(SHA-256 `ffcb50e716789d1a6e1db5e745d4d194ac8ed9b015ccf5eabcaccb179a25e4a8`);
the measurement executable was CPython 3.13.16 (SHA-256
`f8188f8dec8f4ae9865dc6789323327c50bb275a5a301373d675464fdbbf933f`).
The script refused version/hash drift and verified all 49 installed package
versions against the lock (including grpcio 1.84.0, connectrpc 0.12.1,
protobuf 7.36.2, httpx 0.28.1 and Uvicorn 0.54.0). SQLite was 3.53.1.
The dependency restore used local uv 0.13.10, not a timed generation tool;
measurement did not invoke a registry or installer.

The predeclared three repetitions per arm ran in rotating order, each in a
fresh client/server process with a fresh fixture DB. Five serial warmup
cycles and two warmup cycles per concurrent worker were excluded from
timing. Each measured serial cycle is one CAS revise (256-byte ASCII
objective, exact ID above JS safe integer and one durable idempotency key),
typed read and durable bounded watch (limit 2). There are 30 measured
serial cycles per repetition. After serial work the same DB is reopened
in a new fixture server instance, and three cold clients replay the final
serial input cursor. Four separate request IDs/clients then execute ten
measured CAS + read cycles each after the warmup barrier. Cursor drain
after load is checked against the independently read owner row order,
not included in timed load throughput. Server-instance restart is
measured separately; this is not a process crash or production recovery.

All nine repetitions succeeded, each with **88 persisted events**, the
expected request revisions and idempotency keys, and identical logical
owner digest
`c6c1ab32f95ed7b8a5cf74e0b48ee5795c4957eda08f8a3bdae7fb848776a35d`.
Concurrent global event ordering was allowed to vary but each served
cursor page matched its own persisted sequence; disconnected replay
did not mutate any owner row. No failed or skipped sample was excluded.

## Generated-call latency and serialized payload bodies

Values below are pooled from the three repetitions per arm.
Milliseconds include the generated call, serialization and decoding;
request construction and post-return size accounting are excluded.
Cold reconnect includes fresh client setup and close. p50 is median;
p95 uses nearest rank; SD is sample standard deviation, not a confidence
interval. At n=9 cold-reconnect p95 is effectively the maximum.

Payload columns are median **application message body bytes**, not wire
traffic: HTTP uses the captured actual request body and returned content;
protobuf uses uncompressed message serialization length. URI/query,
headers, gRPC/Connect framing, TLS and packet overhead are not counted.
A zero HTTP GET body does not mean zero request bytes on the network.

| Arm | Operation | n | p50 ms | p95 ms | SD ms | request B | response B |
|---|---|---:|---:|---:|---:|---:|---:|
| HTTP v2 JSON | Serial revise | 90 | 13.436 | 17.214 | 2.837 | 327 | 48 |
| HTTP v2 JSON | Serial read | 90 | 0.949 | 1.369 | 0.210 | 0 | 467 |
| HTTP v2 JSON | Serial watch | 90 | 0.930 | 1.293 | 0.545 | 0 | 280 |
| HTTP v2 JSON | Cold client replay | 9 | 4.531 | 5.634 | 0.659 | 0 | 280 |
| HTTP v2 JSON | 4-worker revise | 120 | 14.908 | 198.143 | 103.676 | 326 | 47 |
| HTTP v2 JSON | 4-worker read | 120 | 1.090 | 1.547 | 7.252 | 0 | 465 |
| Native gRPC protobuf | Serial revise | 90 | 13.167 | 16.136 | 3.180 | 279 | 20 |
| Native gRPC protobuf | Serial read | 90 | 0.549 | 0.742 | 0.384 | 18 | 292 |
| Native gRPC protobuf | Serial watch | 90 | 0.491 | 0.649 | 0.218 | 165 | 196 |
| Native gRPC protobuf | Cold client replay | 9 | 0.982 | 1.838 | 0.355 | 165 | 196 |
| Native gRPC protobuf | 4-worker revise | 120 | 12.877 | 191.797 | 97.028 | 279 | 20 |
| Native gRPC protobuf | 4-worker read | 120 | 0.498 | 0.689 | 30.246 | 18 | 292 |
| Direct Connect protobuf | Serial revise | 90 | 54.982 | 59.924 | 2.132 | 279 | 20 |
| Direct Connect protobuf | Serial read | 90 | 41.969 | 42.990 | 0.778 | 18 | 292 |
| Direct Connect protobuf | Serial watch | 90 | 41.997 | 44.030 | 0.849 | 165 | 196 |
| Direct Connect protobuf | Cold client replay | 9 | 41.487 | 42.682 | 20.205 | 165 | 196 |
| Direct Connect protobuf | 4-worker revise | 120 | 54.983 | 88.928 | 12.046 | 279 | 20 |
| Direct Connect protobuf | 4-worker read | 120 | 41.968 | 50.945 | 5.023 | 18 | 292 |


## Resource use, reconnect and load

These are per-repetition ranges (n=3 per arm), not population estimates.
CPU is whole client+server process user + system time delta for the
measured stage. RSS is Linux process high-water KiB including interpreter,
imports and server setup; it is not a transport-only memory allocation.
The load stage has 80 timed calls per repetition, serial has 90 and cold
reconnect has three. Wall time includes stage orchestration, so aggregate
throughput includes concurrent completion and client teardown.

| Arm | Stage | wall s range | CPU s range | peak RSS KiB range | calls/s range |
|---|---|---:|---:|---:|---:|
| HTTP v2 JSON | Serial | 0.465–0.507 | 0.112–0.141 | 98772–99052 | 177.67–193.37 |
| HTTP v2 JSON | Cold reconnect | 0.012–0.016 | 0.012–0.016 | 98772–99052 | 187.75–244.02 |
| HTTP v2 JSON | Four-worker load | 0.678–0.795 | 0.133–0.159 | 98772–99052 | 100.63–117.98 |
| Native gRPC protobuf | Serial | 0.447–0.483 | 0.073–0.091 | 98772–98840 | 186.47–201.23 |
| Native gRPC protobuf | Cold reconnect | 0.003–0.004 | 0.005–0.005 | 98772–98840 | 771.47–967.97 |
| Native gRPC protobuf | Four-worker load | 0.666–0.673 | 0.081–0.095 | 98772–98840 | 118.93–120.11 |
| Direct Connect protobuf | Serial | 4.175–4.224 | 0.125–0.138 | 98772–99000 | 21.30–21.56 |
| Direct Connect protobuf | Cold reconnect | 0.084–0.086 | 0.003–0.004 | 98772–99000 | 34.82–35.73 |
| Direct Connect protobuf | Four-worker load | 1.016–1.082 | 0.099–0.114 | 98772–99000 | 73.93–78.74 |

Fresh server-instance restart wall times (three observed values, in ms):

- HTTP v2 JSON: 502.2, 502.1, 501.5.
- Native gRPC protobuf: 467.4, 435.1, 458.4.
- Direct Connect protobuf: 154.0, 209.7, 172.8.


The synthetic fixture exhibited substantial variance in concurrent revise
latencies; the HTTP/gRPC fixture shares a SQLite write lock, and direct
Connect's roughly 42 ms read floor changes offered load. No causal
attribution or superiority follows from these figures. The workstation
was not CPU-isolated (16 logical CPUs; observed one-minute load average
7.67–9.47). The HTTP and gRPC arms use the existing dual-listener fixture,
whose HTTP/1.0 closes each connection, while gRPC uses a persistent
channel. Connect uses its existing direct ASGI server composition. These
are measurements of those **specific fixture stacks**, not optimized
transport-only implementations or actual deployed gateway/load behavior.

## Reproduction and residual ER-043 requirements

Restore the explicitly pinned CPython vendor artifact and candidate
lock as above. The following commands run only the local synthetic
loopback fixtures; `--smoke` is a smaller semantic check, not measurement.
The full command refuses an altered fixture/lock or any failed arm,
and emits raw per-operation samples and resource receipts for all nine
repetitions.

```sh
uv sync --project tests/experiments/ec00/candidates --locked --python /path/to/pinned/python3.13
tests/experiments/ec00/candidates/.venv/bin/python tests/experiments/ec00/operational_unary_checks.py --smoke
tests/experiments/ec00/candidates/.venv/bin/python tests/experiments/ec00/operational_unary_checks.py > /tmp/ec00-unary-operational.json
```

The full run's host-local original report SHA-256 is
`2d9559ccc950c8f1db0a99a17e9190c77f989d5a3228ae16427edc1af9ac35e2`;
its configuration SHA-256 is
`633121c154878b4ba45dc343e762403a5ea9b57a9fb314f29fe4277b94c54e5f`.
The public table is an aggregate projection; original per-repetition
samples and environment metadata remain in the review artifact.

Generation/build time and maintenance effort were **not measured**.
The exact locked Node build output was absent locally; a different
same-version executable has a different hash and was not substituted.
A valid generation/build comparison needs the full pinned toolchains
restored and an independently predeclared common input/build lifecycle.
Maintenance and economics need actual owner/consumer cohorts, not line
counts or extrapolation. Actual EC-01 representative workload and
supported ingress, TLS/authentication, broader load/reconnect conditions,
other-language and browser performance, streaming/SSE (if adopted),
and comparative generation/maintenance evidence remain unestablished.
No speedup or release/cutover authority is inferred; ER-043 and EC-00
stay open.
