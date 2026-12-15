# ER-043 generation and build timing for frozen v1 clients

This measures the Python and TypeScript client generation and compilation work
for the frozen Operator Action contracts at Vuoro revision
`2c255035caf3eb74e269ead2b4e0d2eb7c079172`. It extends the
[bounded transport comparison](operational-unary-2026-12-06.md). The contracts
share thirteen operations. The protobuf input also includes the two retained
v2 pagination and watch RPCs. The OpenAPI artifact and the generated clients
carry the frozen v1 wire behavior, including the version's known limitations.

## Method

The plan was hashed before timing. Each of the six possible arm orders ran
twice after one warm-up cycle. Dependencies were restored before timing. Each sample generated
into a fresh output directory and compared the full selected source file paths
and SHA-256 hashes with the frozen outputs before compiling. The generation
interval includes the emitter commands and the existing output normalizations.
The build interval includes fresh Python bytecode compilation and TypeScript
checking with the candidate compiler options. Hash verification runs between the
timed phases. Each command and hash check must succeed for a run to produce a
report. [Predeclared plan](../../../tests/experiments/ec00/generation_build_plan.json)

The Python gRPC arm uses the pinned Python gRPC plugin and the protobuf
compiler. The Python Connect arm uses the pinned Connect plugin and the same
protobuf compiler. Both use `protoc-gen-es` for TypeScript descriptors. The
TypeSpec arm emits OpenAPI and generates Python and TypeScript clients with the
pinned OpenAPI generators. It also retains the emitted OpenAPI document in the
source comparison. The contract, package locks and exact executable hashes
are linked by the report. Source and generated trees in the repo stay fixed.

## Results

Twelve measured samples per arm ran on Linux x86-64 on a Ryzen 7 7800X3D
workstation. Each arm also had one warm-up sample. Times are wall-clock seconds.
The p95 is the nearest-rank estimate, which is the maximum of twelve samples.

| Arm | Generation p50 | p95 | Sample SD | Compile p50 | p95 | Sample SD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TypeSpec/OpenAPI | 1.346 | 1.362 | 0.010 | 0.521 | 0.546 | 0.010 |
| Protobuf/gRPC | 0.229 | 0.239 | 0.004 | 0.418 | 0.429 | 0.005 |
| Protobuf/Connect | 0.329 | 0.338 | 0.004 | 0.419 | 0.431 | 0.007 |

All 39 samples regenerated their exact frozen trees and passed compilation.
The first smoke check detected Python output drift when the locked Ruff
executable was absent from the child `PATH`. Selecting the venv tools fixed
the smoke check before data collection. After timing, adding one byte to the
reference OpenAPI document failed the drift guard. A different Node binary
carrying the same version failed the executable guard.

The generation times include different generator processes and outputs. The
OpenAPI arm emits an intermediate specification and runs two client generators.
The protobuf arms share descriptor output and use different Python RPC
plugins. The results characterize these frozen pipelines on the measured host.
The receipt retains the ordered samples, warm-ups and child CPU times.
[Timing receipt](generation-build-2026-12-15.json)

## Reproduction

Restore the exact candidate Node 24.21.0 / npm 11.19.0 and protoc 36.2 from the
candidate Nix lock, and CPython 3.13.16 from the pinned vendor archive. The
benchmark refuses an executable with a different SHA-256. In a checkout of the
frozen fixture with the plan and harness applied, install the candidate npm
lock with `npm ci --ignore-scripts --no-audit --no-fund` and restore the
candidate Python lock with `uv sync --locked --no-install-project --python
/path/to/pinned/python3.13` in `tests/experiments/ec00/candidates`. Use its venv
for the actual generation, including the pinned Ruff post-processor.

```sh
tests/experiments/ec00/candidates/.venv/bin/python \
  tests/experiments/ec00/generation_build_checks.py \
  --node /path/to/locked/bin/node --protoc /path/to/locked/bin/protoc --smoke

tests/experiments/ec00/candidates/.venv/bin/python \
  tests/experiments/ec00/generation_build_checks.py \
  --node /path/to/locked/bin/node --protoc /path/to/locked/bin/protoc \
  > /tmp/ec00-generation-build.json
```

This scope covers local generation and compilation with restored dependencies.
ER-043 still needs representative full owner build workloads, maintenance
measurements and its unverified operational conditions.
