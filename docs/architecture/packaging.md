# Packaging boundary

Vuoro has one repository and fourteen Python distributions under `packages/`.
They share protocol vocabulary through versioned schemas, not through a combined
application package.

"Release asset" means a publish workflow attaches the wheel to a GitHub release
for that package's tag. "Service image" means the root `Dockerfile` installs it.

| Package | What it is | Release asset | Service image | Key boundary |
| --- | --- | --- | --- | --- |
| `vuoro-client` | Service client and `vuoro-client` CLI | yes | yes, released 0.1.2 wheel | Transport only |
| `vuoro-service` | HTTP and process shell that composes owner adapters | yes | yes, from source | No domain state machines or migrations |
| `vuoro-schema-runtime` | Central-schema contract and migration-asset utilities | yes | yes, pinned wheel | Stdlib only; never executes SQL or DDL |
| `vuoro-adapter-kit` | Schema and catalog definition builders for adapters | yes | yes, pinned wheel | Stdlib only; no authentication or write authority |
| `vuoro-contracts` | Runtime for generated JSON Schema operation boundaries | yes, own workflow | no | No domain state, transport, SQL or authorization |
| `vuoro-workspace` | Knowledge workspace store and `knowledge` domain adapter | yes | yes, pinned wheel | Owns the `knowledge` schema; only `vuoro-workspace migrate` runs DDL |
| `vuoro-demo` | Disposable native settlement conformance demonstration | yes | no | Outside the uv workspace; adds no owner API or state store |
| `vuoro-evidence` | EvidenceSet claim reducer and decision path | no | yes, from source | Core is host-agnostic |
| `vuoro-mcp-edge` | MCP server for hosted runtimes (`vuoro-service mcp-serve`) | no | yes, from source | Gateway identity assertions only; holds no DSN, workspace token or signing key |
| `vuoro-reconciler` | Trusted-side executor of accepted effect intents | no | no | Only component that applies, signs and opens PRs for effect intents; unreachable from the MCP edge |
| `vuoro-worker` | Self-hosted Managed Agents poller with an internal MCP server | no, has its own `Dockerfile` | no | Opens no public endpoint |
| `vuoro-knowledge` | Documentation resolution and provenance over Git | no | no | Reads the checkouts it is given and writes nothing to them |
| `vuoro-workflow` | Host-local CI and release workflow observations | no | no | Observations grant no authority |
| `vuoro-budget` | Shared commitment budgets, reservations and the spend-control inventory | yes | optional, after immutable service pin | Owns the `commitment` schema; only `vuoro-budget migrate` runs DDL; stops no provider |

## `vuoro-client`

The client may depend on HTTP, identity-profile, cache, and JSON Schema
libraries. Its wheel contains only the `vuoro_client` Python package and the
`vuoro-client` console entrypoint. The architecture test rejects migration, adapter,
domain-core, and database-driver material in the built wheel or its dependency
metadata.

This makes client upgrades a protocol concern rather than an authority-schema
deployment. Installing the client can never grant DDL capability.

The client also validates the shared `vuoro-discovery/v1` and
`vuoro-bootstrap-manifest/v1` documents. Validation remains transport-only;
filesystem changes and package installation are not performed by this
repository; the `vuoro-bootstrap` companion distribution was deleted in the S2
consolidation, and the manifest's `vuoro-bootstrap` version key is retained
only as wire vocabulary.

Tag publication for the client, service, schema-runtime, adapter-kit,
workspace and demo synchronizes and tests the complete locked workspace, builds
each candidate wheel once, and runs release and served-conformance gates.
Workspace and demo tags add their own qualification. The tagged wheel is
selected from that run's build for publication and attestation; it is never
rebuilt after the gates. `vuoro-contracts` tags use a separate workflow that
publishes the candidate qualified in the same run. GitHub
Releases are the sole artifact authority for this currently single-operator
ecosystem: the workflow attests the selected wheel, attaches it to the
verified tag's draft release, and publishes that release immediately. There
is no PyPI publication or index precedence. Consumers install an immutable
GitHub release wheel URL and verify its recorded SHA-256 digest.

## `vuoro-service`

The service owns FastAPI/uvicorn hosting (`vuoro-service serve` and
`mcp-serve`) and the `vuoro-ops` diagnostic commands, including a migration
preflight. Importing or starting the service does not run migrations; each
domain owner's own entrypoint does. Domain adapters are consumed as pinned
releases from three required owners: `sprintctl` (work), `auditctl` (audit)
and this repository's `vuoro-workspace` (knowledge). Immutable composition
manifests may add the optional `lanectl` or, after the actual wheel is
published, `vuoro-budget` owner. The service source has budget registration,
but the checked-in canonical release manifest remains three-domain until the
released budget wheel's real commit and digest are added.

The released service image contains its checked-in composition manifest and
the exact wheels it locks: three required adapters and two shared contract
wheels in the current canonical composition. Optional owner descriptors add
only the matching locked releases. Each wheel is checked against the
manifest's SHA-256 before it is installed; the running process checks the same
bundled wheels before importing an adapter. Deployment must pin the resulting
OCI image digest. Configuration may provide runtime DSNs and an identity
registry, but cannot change the catalog composition.

Service-image publication uses an isolated Buildx builder and attaches a
max-level BuildKit provenance statement and an SBOM to the registry image.
It also records GitHub build provenance for the resulting digest and pushes
that attestation to the registry. A release candidate is not deployable until
the release-tag and source-commit aliases resolve to the same digest, GitHub
verifies provenance for that digest and repository, and the registry artifact
can be pulled and exercised by digest. A successful image build without those
attestations is a rejected candidate; its immutable tag and digest remain as
evidence and must not be reused.

## Shared contract wheels

`vuoro-schema-runtime` and `vuoro-adapter-kit` are independent, versioned,
stdlib-only wheels. The former provides owner-configured migration assets,
rendering, and pure read-only, fail-closed schema compatibility reports; the latter provides
strict Draft 2020-12 object schemas, operation metadata, and a structural
catalog registration protocol. They do not import the service shell, a
database driver, Pydantic, or any domain owner, and never execute SQL or DDL.
Domain owners retain migration runners, database policy, operation
schemas, and handlers.

## Versioning

Each package is versioned on its own in its `pyproject.toml`; there is no
common candidate version. Releases remain independent even when versions
match. Protocol and schema compatibility are
reported explicitly by the service handshake and bootstrap manifest; equal
package versions are not a compatibility guarantee.
