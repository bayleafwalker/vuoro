# vuoro-contracts

Pure runtime for owner-packaged, generated JSON Schema operation boundaries.
This package owns no domain state, network client, SQL, authorization or transport.
It consumes an operation manifest and independent JSON Schema 2020-12 bundle.
The F1 profile, validation, production compiler and native SDK attachments pass
local source qualification. Canonical CI and real-owner F2 remain separate gates.

`ContractBundle.load(root, integrity_sha256=...)` accepts a filesystem directory
or an `importlib.resources` root. It snapshots the complete tree within fixed
file-count and byte limits, verifies the exact inventory, and checks the
externally supplied integrity digest. Resource roots are read directly without
extracting files beside installed Python modules, so ordinary `__pycache__`
creation cannot change contract data inventory. A digest supplied from the same
untrusted directory is not a trust anchor.
`validate_request`, `validate_response`, and `validate_parameter` preserve the
original value without coercion, defaults or removal. `parse_json` refuses duplicate
keys, nonfinite numbers and invalid UTF-8 before a handler can be invoked.
Errors expose stable safe codes and schema paths, never input values.

The runtime wheel ships only its JSON Schema format documents. Each generated
Python SDK carries its own authenticated manifest, OpenAPI document and schema
bundle under `<contract package>/data`; it depends on the separately installed
`vuoro-contracts` runtime and does not copy that runtime or share a fixed SDK
module namespace. The compiler/SDK gate exercises real TypeSpec emission and
generated Python/TS requests through bounded in-process transports. It supplies
no server or owner qualification; actual owner state and deployment require F2.

## Shared domain types

Authored in [`contracts/domain`](../../contracts/domain). The wheel
carries the generated `formats/domain.schema.json`; do not edit it.

| Need | TypeSpec | Python | TypeScript |
|---|---|---|---|
| Work item, request, run, event, artifact and provider references | `Vuoro.Contracts.Identity` | `check_reference`, `check_attempt`, `check_continuation` | schema only |
| Error category, effect certainty, retry guidance | `Vuoro.Contracts.Errors` | `classify_error` | `typescript/errors.ts` |
| Digest of meaning, with the original bytes | `Vuoro.Contracts.Semantics` | `bind_semantics`, `verify_binding`, `semantic_sha256` | `typescript/semantics.ts` |
| Exact decimal, UTC time, bytes, safe integer | `Vuoro.Contracts.Values` | `check_domain_value` | schema only |

**References** carry a scope: the workspace and the repository authority UUID.
Pass the scope of the authenticated request, never the one in the reference. A
repository name is routing, not identity. An `ArtifactRef` is a content address;
a workspace artifact, which can change, is a `ProviderRef`. The schema checks
form only. The owner still decides whether the thing exists and may be used.

An event reference names its owner in `kind`, because each owner issues another
form of `event_id`:

| Kind | `event_id` |
|---|---|
| `sprintctl-event` | integer row of the event log, at most 2^53 - 1 |
| `sprintctl-record` | UUID of an observation or authority record |
| `auditctl-event` | `ad:` and 26 characters |

Auditctl stores no authority UUID. The scope of an `auditctl-event` says where it
was cited; Auditctl cannot confirm it.

`check_continuation` compares two attempts. It refuses a return to the run just
before, but only the owner can see a run reused further back.

**Errors.** `classify_error(code, http_status, read_only=..., idempotency_key=...)`
takes the owner's code, or None when no envelope arrived. A write whose outcome
is unknown is never "retry later": it is "resend the identical request with the
same key" or, without a key, "read owner state first". A missing answer is
`unavailable`, never `not-found`. `formats/error-codes.json` lists the codes that
vuoro-service, vuoro-workspace, the pinned Sprintctl and the pinned Auditctl adapter
serve. Codes of the command line tools are not listed. An unlisted code is
classified by HTTP status, conservatively.

**Digests.** `SHA-256(domain || 0x00 || RFC 8785 JSON)`, integers only. The domain
ends in a version; change it when the schema changes. This is the form of
Sprintctl's `sprintctl-run-owner-record/v1`. Digests in another form stay valid
and stay with their owner; do not recompute them with this function:

| Existing digest | Form |
|---|---|
| Sprintctl operator request and packet | SHA-256 of JSON with names sorted by code point, no domain |
| Sprintctl effect intent and effect attempt | the same, with the domain as a `schema` or `schema_version` member |
| Evidence chain entry | `sha256:` prefix, sorted JSON with non-ASCII escaped, no domain |

## Use from another repository

Python, from a release that contains these modules (0.2.0 does not):

```toml
dependencies = ["vuoro-contracts @ https://github.com/bayleafwalker/vuoro/releases/download/vuoro-contracts-vX.Y.Z/vuoro_contracts-X.Y.Z-py3-none-any.whl#sha256=<digest>"]
```

TypeSpec. The package is not on a registry. Check this repository out at a
pinned commit and install its `contracts` directory beside the locked compiler:

```bash
npm install --save-exact --install-links ./vuoro/contracts \
  @typespec/compiler@1.17.0 @typespec/http@1.17.0 @typespec/json-schema@1.17.0
```

```typespec
import "@vuoro/contracts";
import "@vuoro/contracts/domain";
using Vuoro.Contracts;
@TypeSpec.JsonSchema.jsonSchema
model Command { work: Identity.WorkItemRef; revision: NonnegativeInt64Decimal; }
```

`./domain` is a separate import because all its types enter your schema bundle.
If you already declare a type with the same name, such as `WorkspaceId`, the
compiler reports `duplicate-id`; use the shared one. Give each request and
response body a model of your own; its fields may be shared types.

`--install-links` matters: a linked package cannot find the compiler.

To generate the full bundle and SDKs instead, run the generator from a checkout of
this repository. It accepts only the exact Node and Python builds that
[`contracts-production-toolchain.yml`](../../.github/workflows/contracts-production-toolchain.yml)
installs in its step "Restore locked contract toolchain and test environments";
do that step first. Then put three files in one directory: `main.tsp`,
`tspconfig.yaml` (a copy of `tools/contracts/tspconfig.template.yaml`) and
`contract.json`, which gives each operation an exposure and byte limits:

```json
{"contractVersion": "1.0.0", "exposures": {"save": "internal"},
 "byteBounds": {"save": {"requestMaxBytes": 4096, "responseMaxBytes": {"200": 4096, "409": 4096}}}}
```

```bash
export VUORO_CONTRACT_NODE=<qualified node> VUORO_CONTRACT_PYTHON=$PWD/tools/contracts/.venv/bin/python
export PYTHONPATH=$PWD/packages/vuoro-contracts/src
.venv/bin/python scripts/contracts/generate.py --source <directory> --output <new directory> --contract-id another/v1 --write
```

`--check` instead of `--write` fails if the output is out of date.
[`FORMAT.md`](../../tools/contracts/FORMAT.md) describes the output.

TypeScript: copy `typescript/errors.ts` or `typescript/semantics.ts` and
`vectors/` at the same commit, and run the vectors in your tests.

## Changing the shared types

```bash
npm ci --prefix tools/contracts --ignore-scripts
uv run python packages/vuoro-contracts/emit_domain_schema.py --write
python scripts/fetch_pinned_adapters.py packages/vuoro-service/composition/adapter-pins.json dist/adapters
VUORO_ADAPTER_WHEELS=dist/adapters uv run pytest packages/vuoro-contracts/domain_tests tests/test_contract_foundation.py
```

The generator pins the installed files. After a change under `contracts/`, also
update their hashes in `tools/contracts/toolchain/tool-artifacts.json` and that
file's hash in `scripts/contracts/generate.py`.

A new Sprintctl or Auditctl pin that adds an error code fails these tests until the code is
in `error-codes.json`. Adding a type or a code is compatible. Changing the
meaning of an existing type, code or digest domain needs a new name or version.
