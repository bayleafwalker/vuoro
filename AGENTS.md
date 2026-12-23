# Vuoro Agent Guidance

Vuoro packages governed-work capabilities without taking ownership away from
their domain repositories.

## Ownership boundaries

- `packages/vuoro-client/` is transport-only. Do not add database drivers,
  migrations, domain adapters, authority implementations, or hard-coded domain
  commands.
- `packages/vuoro-service/` owns the reusable HTTP/process shell,
  compatibility gates, operational entrypoints, and composition of released
  adapters. Domain state machines and migration assets remain in their owner
  repositories and are consumed as pinned releases.
- `deploy/` will own neutral public packaging. Appservice-specific identities,
  addresses, credentials, CNPG resources, and production rollout policy do not
  belong here.
- Sprintctl, actionq, kctl, and auditctl retain their respective work,
  execution, knowledge, and audit semantics.
- `packages/vuoro-knowledge/` resolves Git-authored repository documentation
  and records which sources were supplied to work. Git owns the documents, the catalog is
  a rebuildable projection, and manifests bind through the existing evidence
  path. It holds no review, approval or publication state, and its metadata
  grants no authority (`docs/architecture/knowledge-resolution.md`).
- `packages/vuoro-workspace/` owns the knowledge workspace domain: workspace
  collections (membership and roles, revisions, proposals and review,
  artifact versions, publication state), the PostgreSQL `knowledge` schema
  and its migrations, and the object store. It never writes or mirrors
  Git-authored repository documentation; it may only cite it
  (`docs/plans/2026-10-14-knowledge-workspace-phase0.md`).

## Runtime invariants

- Service startup checks compatibility and never migrates automatically.
- Runtime roles do not execute DDL; migration roles do not serve requests.
- Catalog contents derive from the immutable service artifact and compatible
  adapters, never from deployment overlays.
- Generic development guards are reusable product behavior. Test-only HTTP
  endpoints and environment-specific application branches are forbidden.

## Verification

Run targeted package tests first, then the repository boundary gate:

```bash
uv sync --all-packages --all-extras
uv run --package vuoro-client --extra test pytest packages/vuoro-client/tests
uv run --package vuoro-service --extra test pytest packages/vuoro-service/tests
uv run --package vuoro-mcp-edge --extra test pytest packages/vuoro-mcp-edge/tests
uv run --package vuoro-reconciler --extra test pytest packages/vuoro-reconciler/tests
uv run --package vuoro-knowledge --extra test pytest packages/vuoro-knowledge/tests
VUORO_WORKSPACE_TEST_PG_BIN=/usr/lib/postgresql/16/bin uv run --package vuoro-workspace --extra test pytest packages/vuoro-workspace/tests
uv run --package vuoro-knowledge vuoro-knowledge validate --root . --errors-only
uv build --package vuoro-client --wheel --out-dir dist/vuoro-client
uv build --package vuoro-service --wheel --out-dir dist/vuoro-service
uv build --package vuoro-schema-runtime --wheel --out-dir dist/vuoro-schema-runtime
uv build --package vuoro-adapter-kit --wheel --out-dir dist/vuoro-adapter-kit
uv run pytest
python /projects/dev/agentops/scripts/validate_verification_artifacts.py --root .
```

Inspect `vuoro.dispatch.json` risk surfaces before changing compatibility,
migration, identity, authority, invocation, or adapter-composition paths.

<!-- agentops-project-pointer:start -->
See `.agents/project.generated.md` for cross-repo project context (agentops-managed; do not hand-edit).
<!-- agentops-project-pointer:end -->

<!-- agentops-environment-pointer:start -->
See `.agents/environment.generated.md` for the active Vuoro environment's constraints and runbooks (agentops-managed; do not hand-edit).
<!-- agentops-environment-pointer:end -->
