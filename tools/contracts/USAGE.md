# Using the contract toolchain

How a repository adds a contract package, consumes the generated artifacts offline,
and changes a contract safely. [FORMAT.md](FORMAT.md) defines the generated files,
[SUPPLY.md](SUPPLY.md) the locked sources. The toolchain runs from a Vuoro checkout;
there is no registry and no hosted generator.

## Prepare the tools

Linux x86-64 with Nix and uv. Run these in a Vuoro checkout at the revision you pin.
Use the exact Python archive named in `toolchain/source-pins.json`; a uv-managed
3.13.16 can have other bytes and is then refused.

```bash
nix develop ./tools/contracts/toolchain --command \
  npm ci --prefix tools/contracts --ignore-scripts --no-audit --no-fund
uv sync --project tools/contracts --python "$QUALIFIED_PYTHON" --locked --no-install-project
uv sync --python "$QUALIFIED_PYTHON" --all-packages --all-extras --locked
export VUORO_CONTRACT_NODE="$(nix develop ./tools/contracts/toolchain --command bash -c 'command -v node')"
export VUORO_CONTRACT_PYTHON="$PWD/tools/contracts/.venv/bin/python"
export PYTHONPATH="$PWD/packages/vuoro-contracts/src"
```

After this, generation needs no network. Keep the npm cache, the uv cache and the
Nix closure if you must be able to restore the tools offline.

## Add a contract package

1. Make a directory in your repository with `main.tsp`, `contract.json` and a copy of
   `tspconfig.template.yaml` named `tspconfig.yaml`. No other file types are allowed.
   Start from `fixtures/edge`.
2. In `contract.json` set `contractVersion`, and give every operation an exposure and
   byte bounds. Add `mcpTools` for each public operation.
3. Generate and commit the output. In CI run the same command without `--write`; it
   changes nothing and fails on any drift.

```bash
.venv/bin/python scripts/contracts/generate.py --source /path/to/contract \
  --output /path/to/generated --contract-id 'example/v1' --write
```

The output holds the OpenAPI document, the JSON Schema bundle, the operation manifest,
MCP tool definitions and both SDKs. Do not write a second model of the same fields.

## Wire types

| Value | Write | Why |
|---|---|---|
| Counter or ID above 2^53 | `NonnegativeInt64Decimal`, `SignedInt64Decimal` | JSON numbers round in TypeScript |
| Decimal | a string scalar with a pattern | Keeps `0.10` exact |
| Timestamp | a string scalar with a UTC pattern | `format` is not checked by validators |
| Bytes | a string scalar with a canonical base64 pattern | `bytes` content is not checked |
| Absent, null | `field?: T`, `field: T \| null` | The two stay distinct on every surface |
| Default | `field?: T`; the owner reports the value it used | No client fills in defaults |
| Open object | a named model with `...Record<unknown>` | Other objects refuse unknown fields |
| Union | a plain union of models with a literal tag | See the Rust limit below |
| Integer in a JSON number | `int32`, or `safeint` | Exact in every client. Values past 2^53 are refused while parsing |
| Approximate number | `float64` | Both SDKs hold it exactly; use decimal text for amounts |

Generation refuses `float32`, because Go and Rust would round it while Python and
TypeScript would not. `@minValueExclusive` and `@maxValueExclusive` work on integers;
they mean the next whole number. A field with read-only or write-only visibility is
refused: validators treat it as a note, so a request could set it. Write separate
request and response models.

Generation refuses `int64`, `decimal`, enveloped `@discriminated` unions and `@oneOf`
unions, because the OpenAPI document and the JSON Schema bundle would disagree about
them. It also refuses schema defaults, `format`, `bytes`, recursive models and anonymous
records. For a disagreement the message names the schema:
`contract generation refused (schema_profile): EdgeInput`.

## Consume artifacts offline

```bash
.venv/bin/python scripts/contracts/build_python_sdk.py --bundle GENERATED --output-dir dist
.venv/bin/python scripts/contracts/build_typescript_sdk.py --bundle GENERATED --output-dir dist
```

- Python: keep the SDK wheel, the `vuoro-contracts` wheel and their dependency wheels.
  Install with `uv pip install --offline --no-index --find-links DIR`.
- TypeScript: the tarball has no dependencies. Commit it or keep it with your release,
  then `npm install --offline ./FILE.tgz`. The lockfile hash makes `npm ci` refuse
  changed bytes. The package carries the licence text of what it bundles.
- Keep the SHA-256 of `integrity.json` outside the artifact, and pass it to
  `create_validated_client` or `ContractBundle.load`. A digest read from the same
  untrusted directory proves nothing.

## Support matrix

| Component | Version | Scope |
|---|---|---|
| `@typespec/compiler` | 1.17.0 | Generation |
| `@typespec/openapi3` | 1.17.0 | Generation, OpenAPI 3.0.0 |
| `@typespec/json-schema` | 1.17.0 | Generation, JSON Schema 2020-12 |
| `@hey-api/openapi-ts` | 0.99.0 | TypeScript SDK |
| `openapi-python-client` | 0.29.1 | Python SDK |
| `esbuild` | 0.28.2 | TypeScript package |
| `ajv` | 8.20.0 | TypeScript validation, bundled |
| `jsonschema` | 4.26.0 | Python validation |
| `vuoro-contracts` | 0.2.0 | Python runtime, Python 3.12 or newer |
| Node | 24.21.0 | Generation and TypeScript tests |
| Python | 3.13.16 | Generation |

Go and Rust have no packaged SDK, because no repository consumes one. CI decodes and
encodes the edge values through OpenAPI Generator 7.26.0 output for both. Those types
do not check patterns or unknown fields, and Go does not check a literal tag. The Rust
generator cannot decode a union of models, so a Rust consumer needs a contract without one.

## Change a contract

Each owner keeps a `vuoro-contract-support/v1` file
([schema](metadata/support.schema.json)) that lists the retained bundles by digest, and
runs the check in CI:

```bash
.venv/bin/python scripts/contracts/compatibility.py --support support.json --candidate GENERATED
```

```json
{
  "schemaVersion": "vuoro-contract-support/v1",
  "releases": [{"contractId": "example/v1", "contractVersion": "1.0.0", "status": "supported",
                "integritySha256": "...", "bundle": "retained/example-1.0.0"}],
  "retired": {"example/v1": ["submit:200.oldField"]}
}
```

- Every release marked `supported` must work with the candidate in both directions: an
  older client with the new server, and a new client with the older server. List at
  least N-1.
- An unknown contract ID is refused, so a mistyped ID cannot pass. For the first release
  of an ID, pass `--first-release`; `releases` may then be empty.
- Additions pass and are listed, including a new optional field in an open response. They need a higher minor version. A new client must not
  send an addition until the server reports a version that has it; an older server
  refuses it and never drops it silently.
- Naming a field of an open request object is refused, because callers may already send
  that name with another type. In a response it is an addition, unless the object is a
  pure map such as `Record<unknown>`.
- Do not use one model in both a request and a closed response. A new optional field is
  safe in the request, but an older client refuses it in the response.
- Anything else is refused. Use a new contract ID such as `example/v2`. Its SDK has
  another package name, so both can be installed. Serve both until every consumer has
  moved, then mark the old release `retired`.
- A name that disappears must be added to `retired`, and cannot be used again under that
  contract ID. Keep retired releases in the list so that their names stay reserved.
- The check compares structure. When it cannot prove that a change is safe it refuses.
  It cannot see changed behaviour behind an unchanged schema; owner tests cover that.

## Read and replay an exchange

`scripts/contracts/exchange.py` works on `vuoro-contract-exchange/v1` records
([schema](metadata/exchange.schema.json)), which an owner builds from original wire bytes
with `record_exchange`. A record is private and stays with the owner.

```bash
python scripts/contracts/exchange.py validate --bundle B --integrity-sha256 D --operation submit body.json
python scripts/contracts/exchange.py show     --bundle B --integrity-sha256 D --trace-id T records/*.json
python scripts/contracts/exchange.py replay   --bundle B --integrity-sha256 D record.json
```

`show` prints field names, enum values, booleans, nulls, verdicts and evidence digests.
Every other value is redacted, and undeclared fields are only counted. `replay` runs
the generated Python SDK against the recorded response, and takes no address. Before
generated code loads, a Python audit hook refuses sockets, new processes, files opened
for writing, SQLite and common file changes. It is not a sandbox. It does not stop calls
without an audit event, such as `os.kill` and `os.mkfifo`, or native code. Replay only
a bundle whose digest you trust; for other code use a container or a separate account.

## Upgrade and roll back the toolchain

1. Change one component and its lock in a branch. Restore the tools from the new locks.
2. Record the new installed hashes in `toolchain/tool-artifacts.json`, then the changed
   input hashes in `_QUALIFIED_INPUT_SHA256`. Until both agree, generation refuses to run.
3. Regenerate each contract. Review the output diff, run the conformance suite below, and
   run `compatibility.py` against the retained bundles.
4. To roll back, return to the previous Vuoro revision, restore its locks and regenerate.
   The output must be byte-identical to the retained bundle.

Rehearsals: [source chain](../../docs/experiments/ec00-qualification/local-chain-rollback-2026-12-06.md)
and [Python generator](../../docs/experiments/ec00-qualification/python-dependency-rollback-2026-12-06.md).
The second one found that `openapi-python-client` 0.30.0 is not usable yet.

All locked sources are public: registry.npmjs.org, files.pythonhosted.org, the Python
standalone build on GitHub and nixpkgs. A paid registry or a hosted generator needs a
separate sourcing decision.

## Run the conformance suite

```bash
.venv/bin/python -m pytest -q -o addopts= tools/contracts/conformance
nix develop ./tests/experiments/ec00/candidates/toolchain --command \
  .venv/bin/python tools/contracts/conformance/native/check_native_consumers.py
```
