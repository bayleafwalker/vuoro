# Adapter promotion contract

This document governs a source-only update to
`packages/vuoro-service/composition/adapter-pins.json`. It does not authorize
an image release, deployment change, schema migration, data backfill, or
runtime validation.

> **S2 item 4 (2026-09):** the execution (ActionQ) and knowledge (kctl) domains
> are unbound. The composition pins only work (Sprintctl) and audit (Auditctl),
> the served catalog is 51 operations, and the execution/knowledge release
> gates and their validator scripts are deleted. Sections below that describe
> ActionQ or kctl pins are historical.

## Release-lock and runtime-descriptor update

Composition v3 deliberately separates immutable release identity from
serve-time registration. `release_locks` contain `lock_id`, `lock_kind`, owner
repository/revision, wheel URL/digest, and distribution/version. Runtime
descriptors bind one domain to an adapter `lock_id`, any dependency lock IDs,
and its adapter module, registration entrypoint, API, and schema versions.
Descriptors contain no migration entrypoint: Vuoro never migrates an owner
domain at startup.

An adapter lock is an exclusive descriptor primary. An `owner-dependency` is
referenced by exactly one descriptor and must come from that descriptor's
adapter owner repository. A `shared-dependency` is never a primary and may be
referenced by multiple descriptors, but must be a release from the canonical
Vuoro source repository and use the `vuoro-schema-runtime` or
`vuoro-adapter-kit` distribution. Every lock is referenced, distributions and
artifact filenames are unique, and each immutable wheel is fetched and
attested once even when a shared dependency is reused.

The two shared wheels are deliberately stdlib-only. `vuoro-schema-runtime`
owns pure migration-asset metadata, SQL rendering, and fail-closed
compatibility reporting; it does not connect to a database or execute DDL.
`vuoro-adapter-kit` owns pure JSON-Schema/object-spec builders; its registry
surface is typing-only. Neither package owns domain migration runners, a
database driver, or service composition. Domain owners may promote them only
as exact, digest-verified `shared-dependency` locks.

For every changed release lock, the reviewer must establish all of the
following before editing it:

1. The owner repository has committed the adapter implementation and its
   contract/integration tests. Record the full source commit SHA in
   `source_revision`.
2. The owner has published an immutable wheel release. For the current
   single-operator ecosystem, GitHub Releases are the sole artifact authority:
   the wheel URL must be a GitHub release asset, its SHA-256 must match the
   downloaded bytes, and its installed distribution version must equal
   `distribution_version`. A package index is neither required nor an
   alternative source of truth.
   Reusing a version for a different wheel is not a valid promotion.
3. The matching runtime descriptor's declared API and schema versions are
   compatible with the owner release. A version change requires the corresponding Vuoro
   compatibility review; matching Python package versions are not sufficient.
4. The descriptor lock reference, source commit, release asset, checksum, and
   distribution version describe the *same* owner release.

A descriptor may declare strict `dependency_lock_ids` when its public runtime
contract is a separate distribution. Each owner companion is its own release
lock and must share the adapter lock's owner repository, but it records the
source revision of *its own* published wheel. Shared Vuoro dependencies are
the exception to descriptor exclusivity and are fetched once. Duplicate
distributions, colliding filenames, orphan locks, and shared adapter locks are
refused.

Owner releases may use either a source-SHA tag or an exact semantic-version
tag. For a semantic-version tag, evidence must show that the tag resolves to
`source_revision`; the release URL, full revision, digest, and installed
version remain independently checked. ActionQ `v0.1.26` resolves to
`0f13e76f953bcacafbf16c41d29e830ffd84f755` and ships `actionq` 0.1.26,
whose published metadata requires `actionq-contracts==0.1.1` and the shared
`vuoro-adapter-kit` and `vuoro-schema-runtime` 0.1.0 release wheels. The
separately released contracts companion remains locked at 0.1.1. Kctl 0.1.3,
Auditctl 0.1.2, and ActionQ 0.1.22 reuse the single schema-runtime lock rather
than duplicating it; Sprintctl remains an adapter-kit-only consumer.

The execution descriptor selects `actionq-schema/v12`. This is a source
composition declaration, not migration authorization: migration
`012_managed_dispatch_envelopes.sql` must be applied by an Appservice migration
Job before the managed-dispatch operation can be served.

Update a lock and its descriptor together. Do not install from a local
checkout, mutate a downloaded wheel, or substitute a deployment overlay for
the manifest. The container build fetches exactly these release assets and
records the installed wheel files; service startup verifies that record before
importing an owner adapter. Auditctl intentionally remains an explicit
instance-registration exception because its released adapter contract exposes
`VuoroAuditAdapter.register`, not the shared function registration protocol.

## Sprintctl blind-agent promotion gate

The checked-in Sprintctl adapter must not be re-pinned merely because a source
commit contains served CLI guards. A candidate work adapter is ready for a
Vuoro pin only after its own checked-in tests prove catalog registration and
invocation for the complete blind-agent surface:

- scoped usage/context and work-item list reads;
- item-reference and dependency add/list/remove;
- claim list, list-by-sprint, show, and resume; and
- tracker handoff plus the finish/release route used by the documented
  workflow.

The Sprintctl change must also prove repository-qualified `repo#id` parsing
where a user can select a repository, sprint, or item ambiguously. Commands
that remain intentionally unavailable must fail before a direct store is
constructed with the stable served-unavailable error class; this is not a
catalog substitute.

The expected evidence is owner-side: focused adapter/application tests,
served CLI tests, and a catalog assertion that names every operation consumed
by those CLI routes. Vuoro must then run a composition-level compatibility
test against the released wheel (not an editable checkout) before its pin is
merged. A catalog operation's presence alone is insufficient: the test must
include accepted and rejected invocations appropriate to its authority and
idempotency contract.

The released execution gate installs the pinned ActionQ adapter and its
contracts companion before installing both shared wheels with `--no-deps`,
then runs `scripts/validate_released_execution_adapter.py`. It
registers the real owner catalog into the Vuoro shell with a side-effect-free
stub application and proves all 26 operations, the frozen owner metadata hash,
portable candidate/group surface, exact identity-derived provenance, schema
rejection, and absence of migration or runner operations. It opens no database
and runs no startup or migration code.

The gate also proves the exact 26-operation owner catalog hash, the four
completion-operation authorities, schema-11 compatibility, migration-011
packaging, byte equality of the old 22-operation subset, and stale-catalog
rejection. The accepted composed service total and revision are pinned by
`EXPECTED_TOTAL`, `EXPECTED_DOMAIN_COUNTS`, and `EXPECTED_REVISION` in
`scripts/validate_released_catalog_composition.py`, not restated here.

Completion serving remains deployment-blocked until Appservice supplies
separate execution-runtime, completion-ingest, and completion-read DSNs and
secrets. The completion roles must be distinct from the queue runtime role;
ingest receives append/projection privileges only, read receives SELECT only,
and neither receives queue lifecycle DML, schema CREATE, or migration-ledger
writes. The served authorities are
`execution.session-completion.ingest` and `execution.session-completion.read`.
Vuoro requires these DSNs as `VUORO_EXECUTION_COMPLETION_INGEST_DSN` and
`VUORO_EXECUTION_COMPLETION_READ_DSN`, rejects missing/empty or equal values
before application construction, and passes explicit connection factories so
ActionQ cannot fall back to the queue runtime DSN. Local fixtures must set all
three DSNs explicitly.

Parity fixtures must be falsifiable. For every supported filter, include at
least one independently excluded record; supply matching records out of their
expected order; invoke the real owner read boundary; and assert exact results.
Ignoring a filter, preserving input order accidentally, substituting an empty
response, or replacing the behavior under test must make the fixture fail.

CI fetches the immutable artifacts from the checked-in manifest, verifies
their digests, installs the pinned Sprintctl wheel and the one locked shared
`vuoro-adapter-kit` wheel explicitly with `--no-deps` in an isolated
environment, runs `pip check`, and then runs
`scripts/validate_released_work_adapter.py`. The gate proves the installed
metadata identity, the owner metadata hash pinned by
`_EXPECTED_WORK_METADATA_SHA256` in that script, the `work-api/v1`
and `work-schema/v1` descriptor, populated and malformed/unauthorized reads,
project routing across the canonical member binding, the maintenance-resource
registration and owner result decoder, and the composed catalog totals and
revision pinned by `EXPECTED_TOTAL`, `EXPECTED_DOMAIN_COUNTS`, and
`EXPECTED_REVISION` in `scripts/validate_released_catalog_composition.py`.
It does not import Sprintctl from a neighboring checkout or change the
schema/runtime contract.

For the first repin after Sprintctl 0.31.4, the work gate also requires
the attention and step reads, both deferral writes and protected progress-v2.
It exercises
missing authority, a foreign repository and malformed arguments for each
operation through the service. This checks admission only. Successful writes,
revision conflicts, lost replies and resurfacing after material changes
require the Sprintctl PostgreSQL suite.

## Repin checklist

A `sprintctl` repin touches more than the composition manifest. Each of the
following files must be reviewed together; a repin that updates only the
manifest will fail CI on the second pass.

- `packages/vuoro-service/composition/adapter-pins.json` — the work-adapter
  release lock's wheel filename and `artifact_sha256`. Both come from the
  Sprintctl release body: the GitHub release asset URL/filename and the
  published SHA-256 of that asset, not a locally rebuilt wheel.
- `packages/vuoro-service/tests/test_composition.py` — every literal that
  names the pinned Sprintctl version, wheel filename, or distribution
  version, including the `tmp_path` fixture wheel filenames used by the
  staged-wheel and colliding-lock tests.
- `packages/vuoro-service/pyproject.toml` and
  `packages/vuoro-service/tests/test_api_contract.py` — the served service
  `version`, which Vuoro bumps alongside a repin.
- `scripts/validate_released_work_adapter.py` `_EXPECTED_WORK_METADATA_SHA256`
  (line 32) — recompute as the SHA-256 of
  `json.dumps(catalog_operation_specs(resource_schema_available=False), sort_keys=True, separators=(",", ":")).encode()`
  under the newly pinned wheel, exactly as `_assert_owner_metadata` does. The
  operation-spec diff between the old and new wheel must be reviewed and the
  PR must state whether it is additive or not.
- `scripts/validate_released_catalog_composition.py` `EXPECTED_REVISION`
  (line 11) — measure it, not guess it: build the CI venv the way
  `.github/workflows/ci.yml` does (install the built `vuoro-service` wheel,
  then the pinned adapter wheels with `--no-deps`), then run the script and
  read the assertion failure's actual value. `EXPECTED_TOTAL` and
  `EXPECTED_DOMAIN_COUNTS` change only when operations are added or removed.
  Record the digest of each reviewed new descriptor in `REVIEWED_ADDITIONS`
  and verify that the historical catalog guard still passes unchanged.

## Source acceptance commands

Run these from the Vuoro repository after a pin update, in this order:

```bash
uv sync --all-packages --all-extras
uv run --package vuoro-client --extra test pytest packages/vuoro-client/tests
uv run --package vuoro-service --extra test pytest packages/vuoro-service/tests
uv build --package vuoro-client --wheel --out-dir dist/vuoro-client
uv build --package vuoro-service --wheel --out-dir dist/vuoro-service
uv build --package vuoro-schema-runtime --wheel --out-dir dist/vuoro-schema-runtime
uv build --package vuoro-adapter-kit --wheel --out-dir dist/vuoro-adapter-kit
uv run pytest
python /projects/dev/agentops/scripts/validate_verification_artifacts.py --root .
```

For a changed work adapter, also run the owner repository's focused catalog,
application, served-route, and served-CLI tests recorded by that release.
The owner release evidence must identify the exact commands and revision; do
not treat Vuoro's manifest-shape test as evidence that an adapter implements
new operations.

For a changed execution adapter, install the pinned adapter and every pinned
companion wheel into an isolated environment with the built service wheel. The
owner wheels are installed first and both shared wheels are installed with
`--no-deps` to honor the immutable shared locks, then run
`scripts/validate_released_execution_adapter.py`. The gate exercises
the owner-published catalog through Vuoro's invocation shell, including
authenticated provenance, required authority, idempotency, and schema-negative
paths. It must not substitute an editable ActionQ checkout or a runner wheel
for the released service adapter.

Installation on a workstation or devbox is not release evidence. If an owner
change is committed and locally installed but has no immutable release, record
the tested source revision and stop before editing the composition manifest.
Publication by the owner and pinning by Vuoro are separate reviewable units.

## Release and operator boundary

Only after the source acceptance commands and released-wheel composition test
pass may a Vuoro maintainer create a `vuoro-service-v*` tag. That tag invokes
the image-publishing workflow and builds with the immutable checked-in pins.

Pinning or tagging does **not** authorize appservice work. An operator must
independently review and perform any image-digest update, identities or
authorization change, migration, backfill, rollout, four-domain black-box
validation, and the two-agent rehearsal. Source contributors must stop at the
published image artifact and hand those actions back to the operator.
