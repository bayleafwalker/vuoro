---
doc_id: vuoro-knowledge-workspace-composition
title: Knowledge workspace composition
purpose: specification
lifecycle: proposed
effective: 2026-10-14
subjects: [knowledge-workspace]
related: [vuoro-knowledge-workspace-phase0]
---

# Knowledge workspace composition (P1b)

Step P1b of `docs/plans/2026-10-14-knowledge-workspace-phase0.md` serves the
`vuoro-workspace` store as `knowledge.*` operations in vuoro-service. This page
records how the domain is bound, configured, migrated and released.

## Domain binding

- **Owner adapter.** `vuoro_workspace.vuoro_adapter:register_knowledge_catalog`
  in `packages/vuoro-workspace`. It uses the same function-registration
  protocol as Sprintctl: `register(registry, application)`, where the
  application is a `KnowledgeApplication` built from the runtime DSN and the
  object store.
- **Descriptor.** Domain `knowledge`, API version `vuoro-workspace/v1` (the
  store's own `domain_api_version`), and schema version `knowledge-schema/v1`.
  It depends on the shared `vuoro-adapter-kit` and `vuoro-schema-runtime`
  locks.
- **Required domain.** From vuoro-service 0.1.96, `knowledge` is a
  required domain beside `work` and `audit`. The runtime gate
  (`composition.py`) and the fetch and attest scripts all refuse any
  manifest that does not pin exactly these three. The checked-in manifest
  pins the released `vuoro-workspace` 0.1.4 wheel (see "Release and pin").
- **Operations.** Vuoro-service 0.1.96 served 18 operations, `knowledge.<noun>.<verb>-v1`, none
  of them repo-scoped:

  | Operation | Authority | Semantics | Idempotency |
  | --- | --- | --- | --- |
  | `workspace.create`, `member.set`, `item.delete`, `artifact.delete` | `knowledge:admin` | write | required |
  | `workspace.reconcile` | `knowledge:admin` | write | not-allowed (convergent; `grace_seconds` ≥ 3600, default 86400) |
  | `item.create`, `revision.draft`, `proposal.submit`, `proposal.withdraw`, `artifact.begin`, `artifact.finalize` | `knowledge:contribute` | write | required |
  | `artifact.upload` | `knowledge:contribute` | write | not-allowed (last write wins until finalize; see below) |
  | `proposal.review`, `artifact.review` | `knowledge:review` | write | required |
  | `item.read`, `artifact.download`, `workspace.search`, `workspace.changes` | `knowledge:read` | read | not-allowed |

  This is the operation set of vuoro-service 0.1.96. Workspace 0.1.1 adds
  `workspace.identity`. Workspace 0.1.2 adds no operation. It returns
  `relations` from `artifact.download` and `target_changed` on every relation,
  so the catalog revision changes. Workspace 0.1.3 adds
  `workspace.context` and `workspace.affected` (see "Kinds of context").
  Workspace 0.1.4 adds no operation. `workspace.search` returns `anchor` on
  each hit, `artifacts_without_text` and `texts_partly_indexed`, and a `repository_document` relation
  accepts an optional `section`, so the catalog revision changes again. See
  [the extension decisions](../plans/2026-12-23-knowledge-extension-decisions.md).
  The operation counts and the revision of
  the pinned three-domain catalog are the constants in
  `scripts/validate_released_catalog_composition.py`, checked against the
  released wheels.
- **Authority.** The shell checks the coarse credential authority
  (`authority-required`, 403). The store then intersects the credential's
  `knowledge:*` authorities with the caller's current membership role on
  every call. A refusal from the store is served as `knowledge-forbidden`
  (403), and every other mapped store error as `knowledge-<code>`. Error
  details are filtered to a per-code allowlist, so storage internals such as
  object keys and schema diagnostics are logged server-side and never sent to
  the caller. An unmapped store code is served as a generic
  `knowledge-internal-error` (500), and a failed schema check as
  `knowledge-unavailable` (503).
- **Principal.** The store principal is the identity's minted `principal_id`,
  never the display `actor`. An identity without a `principal_id` is refused.
  The agent cap **fails closed**. Every caller is an agent, capped at
  contributor, unless its credential carries the explicit `knowledge:human`
  marker authority. Only two issuers may mint that marker:
  - the operator-controlled static identity registry;
  - Vuoro Cloud, for human sessions.

  An identity minted under a delegated OAuth client grant (`client_id` or
  `grant_id` set) stays an agent even if it carries the marker. A workspace
  token or any other identity without the marker is an agent. A membership
  row can also mark a principal as an agent. The marker is not passed on as
  an authority.

  `knowledge:human` is only as strong as its issuer's policy. Vuoro
  verifies that a trusted issuer minted the credential, but it cannot verify
  that a person is behind it. Two issuers are allowed:
  - the operator-controlled static identity registry (`VUORO_IDENTITIES_FILE`),
    which must grant the marker only to identities a person uses directly;
  - Vuoro Cloud, which must grant it only to interactive human sessions,
    never to a connector, an OAuth client or a workspace token.

  An issuer that grants the marker to an automated credential lets that
  automation review and publish. Granting the marker is therefore an
  operator decision, made under the same review as granting
  `knowledge:review`.
- **Idempotency keys.** The shell accepts envelope keys of 1–256 characters,
  and the store's ledger takes `^[A-Za-z0-9._:-]{8,128}$`. A key that already
  matches passes through unchanged. Any other key becomes
  `vk1:<sha256 hex>` deterministically, so its replays and conflicts behave
  exactly like a conforming key's. The ledger is per principal, so a derived
  key can collide only with the same caller's own literal `vk1:` key.
- **Upload retries.** `artifact.upload` keeps no ledger. A retry with the
  same bytes converges. A retry with different bytes replaces the stored
  object, because the last write before finalize wins. Finalize then verifies
  the object against the SHA-256 and size fixed by `artifact.begin`, and
  rejects the version on a mismatch.
- **Bytes.** Uploads send `content_base64` in the JSON envelope. The limit is
  8 MiB per call in Phase 1, so a version is reserved with
  `expected_size` ≤ 8 MiB. Downloads compare the recorded size with the cap
  before fetching any bytes. They return base64 together with the recorded
  media type and `content_disposition: attachment`, in JSON only, and never
  as an HTTP body with an active content type. Larger artifacts wait for
  presigned uploads.
- **Request body limit.** The service shell refuses a
  `POST /api/invoke/v1` body over 12 MiB with `request-too-large` (413)
  before parsing it. The limit is `ServiceSettings.invoke_body_limit_bytes`
  and applies to the invoke route only. The MCP edge keeps its own 64 KiB
  limit; P2 handles that.
- **Concurrency.** Handlers are synchronous store calls, and they run in a
  worker thread (`asyncio.to_thread`), never on the service event loop.
  Connections come from a bounded pool of runtime-role connections (8 by
  default). A caller waits at most 10 s for a free connection; after that it
  gets `knowledge-unavailable` (503). Each connection has a 5 s
  `connect_timeout`, a 30 s `statement_timeout` (appended to any `options`
  already in the DSN, which are kept) and TCP keepalives (30 s idle, 3 probes
  10 s apart), so a dead network path is detected in about a minute. Before an idle
  connection is reused, the pool probes it with `SELECT 1` and replaces it
  if it is dead. The pool also discards a connection after any non-domain
  failure. The store's schema check runs once, when a pooled connection is
  opened, not on every call.

### Kinds of context (vuoro#2674)

A revision can declare what kind of statement it is. New work asks
`workspace.context` which records are in force, and `workspace.affected` what
rests on a record that was corrected. Both are `knowledge:read`, take no
idempotency key and change nothing.

**Declaration.** `item.create` and `revision.draft` accept an optional
`context`:

| Field | Meaning |
| --- | --- |
| `kind` | `preference`, `standing_decision`, `observation`, `hypothesis`, `lesson` or `creative_canon` |
| `basis` | `stated` by an authority, or `inferred`. A `standing_decision` and a `creative_canon` must be `stated` |
| `authority` | `{owner, ref, revision?}`: where the original lives, for example `{sprintctl, vuoro#2674}`. Required when `stated` |
| `expires_at` | the expiry the authority set; `null` if it set none; omitted if not known |

The declaration is stored as one `vuoro-context/v1` entry in the revision's
`sources`. Only a top-level entry counts; one nested in another source is
ordinary data. The declaration is therefore immutable, is reviewed with the revision, needs no
migration and is exported and imported unchanged. It is not inherited by the
next revision. A record without a valid one has the kind `unknown`; the kind is
never guessed from text. The workspace does not check the named authority. It
copies no work item, decision or household record, and the owner's answer wins.

**In force.** `workspace.context` takes `ids` (items, artifacts or exact
versions, at most 100) or lists the published items, optionally by `kinds`.
Every id asked for gets an entry:

| `state` | `use` |
| --- | --- |
| `current`, kind `standing_decision` | `governs` |
| `current`, any other kind or `unknown` | `informs` |
| `superseded`, `expired`, `deleted`, `draft`, `proposed`, `unreviewed`, `rejected`, `withdrawn` | `none` |
| `not-available`: absent, or not visible to this caller | `none` |

A record is superseded by a newer approved revision of its item, or by a
published record that declares `supersedes` on it. In the second case every
version created before that replacement was first approved stays superseded,
in whatever order the approvals happen, and also after the replacement is
edited or deleted. Only a revision created later and then approved brings the
record back. An edit of the replacement that restates the relation to the same
version, with the same or a changed declaration, does not undo that; to replace
the record again, supersede its new version. An edit that adds any other version
of the record, even an older one, or a new record that supersedes it, also
replaces it again. A declared record gives way only to its own kind, and a stated one
never to an inference. Any other claim is listed once per claiming record in
`claimed_superseded_by`, at most 10 with `claims_truncated` when cut, and the
record stays in force. `superseded_by` can be null on a superseded record in an
imported workspace, when the replacement was deleted at the source.

`basis_changed` is true when a published version the record rests on is
superseded, expired or deleted. It does not suspend the record: that is a
reviewer's decision. It is null when only Git can answer.

**On approved text.** Every `workspace.search` hit, `item.read` and
`artifact.download` result carries `in_force`: `kind`, `declaration`,
`dropped_kind`, `state`, `use` and `superseded_by`, with the meaning above.
Their other fields are unchanged, so `publication_state: approved` still means
reviewed, not in force. Check `in_force.use`.

**Declaration.** `declaration` says how the kind was found:

| Value | Meaning |
| --- | --- |
| `declared` | one valid declaration |
| `missing` | none, and none earlier on this item |
| `dropped` | none, but an earlier published revision had one; `dropped_kind` names it |
| `conflicting` | the item was published with another kind, so this declaration does not count |
| `invalid` | present but not valid |

Everything but `declared` reads as kind `unknown` and never governs. A revision
without `context` is accepted on a declared item, because a client that does
not know the field could otherwise no longer edit it. The reviewer sees
`dropped` when reading the proposed revision, before approving it.

**A kind is not a permission.** Authorization reads the credential and the
membership row, never a record. Both answers carry `confers_authority: false`.
An item keeps the kind it was published with, so an approved preference cannot
become a decision by revision. Record the decision as a new item, with its own
authority and review. An older release, or a bundle, can have stored such a
change; it then reads as `conflicting`, neither kind counts, it lifts no other
record, and import warns `conflicting-kinds`: a rule that such a record had
replaced may govern again.

**Affected records.** `workspace.affected` takes an item, an artifact, a
repository document (`repository`, `path`) or an external authority (`owner`,
`ref`). It follows `derived_from`, `cites` and `supports` for up to 5 levels
(default 3) and 200 records (default 50). It follows `supports` in both
directions, because the contract never fixed which end rests on the other;
`via.direction` says which it was. A dependent is the exact version that names
the source. Relations are not inherited by the next revision, so
`item_current` adds the state of the item's current version, which can govern
without naming the source. Items whose current version is a decision come first
at each level.
`truncated_by` is `limit` or `depth` when there is more. Records the caller may
not see are neither shown nor followed.

**Deletion and retention.** A deletion hides a record at once. A deleted record
is answered with its identifiers and deletion time only, and the answer's
`retention` list says what remains, who can see it and why. In short: nothing is
purged and no age limit is enforced. The content stays in the database and
object store, out of reach of every operation. Only the bytes of rejected or
expired artifact versions can go, through reconcile with `delete_orphans`. The
feed keeps identifiers, including those in the payload of proposal events. The
audit rows stay, with their original detail, for accountability and because
deletion recovery compares them. The 30-day purge and the one-year audit period
in the Phase 0 plan are proposals, not behaviour.

**Export.** The bundle keeps its format. It gains `retention` when it lists
tombstones, and `context`: the versions whose superseding or underlying record
was deleted and so is not in the bundle. Import keeps that in the new
workspace's `origin`, so a copy does not put a superseded rule back in force. A
release before this one ignores both keys, but it also has no operation that
says a record governs.
A bundle exported by an older release has no `context`. Importing one puts a
rule back in force if the record that superseded it had been deleted. If such a
bundle lists tombstones, the import result's `warnings` says
`supersession-not-recorded`; export again with this release.

**Support and rollback.** The schema stays at version 1. An older service reads
and exports declared records normally and shows the declaration as an ordinary
source. It accepts writes that this release would refuse; those read as
`declaration: invalid`, kind `unknown`. After a rollback the two operations and
the `context` argument are gone from the catalog, and nothing needs undoing.
Kinds apply to workspace items. Artifacts always have the kind `unknown`, and
Git documents keep their own `purpose` and `lifecycle` in `vuoro-knowledge`.

### Contract deviation: export and import are not served

Phase 0 §3.5 lists `export` and `import` among the store operations served as
`knowledge.*`. P1b deliberately does **not** serve them. They read and write
server-side bundle directories, and serving them would turn a filesystem path
into a caller-supplied argument. In Phase 1 they stay available through the
store API and to the operator only. Serving them needs a bundle-transfer
design, for example a bundle as an artifact with presigned transfer. That
design is open, and it must be decided before the Phase 1 export/import
scenario is served.

## Runtime configuration

| Variable | Required | Meaning |
| --- | --- | --- |
| `VUORO_KNOWLEDGE_RUNTIME_DSN` (alias `VUORO_KNOWLEDGE_DSN`) | yes | runtime-role DSN; it never runs DDL |
| `VUORO_KNOWLEDGE_OBJECT_STORE` | yes | `fs:/absolute/path` or `s3://bucket[/prefix]` |
| `VUORO_KNOWLEDGE_S3_ENDPOINT_URL`, `VUORO_KNOWLEDGE_S3_REGION` | for S3-compatible stores | boto3 client endpoint and region; credentials come from the standard AWS environment |
| `VUORO_KNOWLEDGE_SCHEMA` | no (default `knowledge`) | schema name |
| `VUORO_KNOWLEDGE_RUNTIME_ROLE` | yes | the runtime role the DSN must connect as; never defaulted to the connecting role |

The S3 backend needs the `vuoro-workspace[s3]` extra (boto3) installed in the
image.

## Startup gate (handshake)

`KnowledgeApplication.compatibility()` is the store's SELECT-only
`compatibility()` check. It never migrates, and it ignores
`VUORO_WORKSPACE_SCHEMA_MODE`. The result becomes the handshake's
`compatibility.domains.knowledge` entry. If the schema is incompatible, the
store's API version differs from the pin, or the database is unreachable,
startup refuses, exactly as for work and audit.

The gate also refuses an owner or migration DSN. The connecting role must
equal the configured `VUORO_KNOWLEDGE_RUNTIME_ROLE`. If the runtime role is
unset, schema-runtime's `role_not_configured` makes the check fail closed.
The gate further rejects a connection that owns the schema or is a member of
its owner role (`runtime_role_owns_schema`, checked with
`pg_has_role(current_user, nspowner, 'MEMBER')`, which also covers
non-inheriting membership), and a connection that is a
superuser (`runtime_role_is_superuser`).

## Migration entrypoint

The owner CLI ships in the same wheel. It runs as the migration role only,
like `sprintctl remote-schema migrate` in the work Job. Both read the connection
string from the environment: other users of the host can read process arguments.

```bash
VUORO_WORKSPACE_DSN="$VUORO_KNOWLEDGE_MIGRATION_DSN" vuoro-workspace migrate --schema knowledge
VUORO_WORKSPACE_DSN="$VUORO_KNOWLEDGE_RUNTIME_DSN" vuoro-workspace check --schema knowledge \
  --runtime-role "$VUORO_KNOWLEDGE_RUNTIME_ROLE"   # exits 2 when incompatible
```

The runtime role needs `USAGE` on the schema and DML on its tables. P1c owns
the grants.

The physical schema is installation configuration. Before migration, inspect
its ownership, tables and migration ledger. An existing knowledge service may
already use the default `knowledge` namespace with an incompatible ledger.
Preserve that namespace and choose a separate schema for Workspace; pass the
same explicit name to the owner CLI, runtime configuration and grant scripts.
Schema coexistence does not import or migrate the legacy service's data.

## Release and pin

- `vuoro-workspace` is released like the other in-repo packages: tag
  `vuoro-workspace-v<version>`, built by
  `.github/workflows/publish-python-packages.yaml`. That workflow also runs
  the workspace tests against a disposable PostgreSQL 16, then attests the
  wheel and publishes it as a GitHub release.
- Pinned release: `vuoro-workspace-v0.1.4`, built from source revision
  `0856ccce63561c2c1438a510cb4ffc66d8ae5c3a`. The wheel is
  `vuoro_workspace-0.1.4-py3-none-any.whl`, SHA-256
  `c805491fc9795ee27c1c535f15dba603d9fda2ae3e71d517cdd8706ac5c9c1c3`.
- The image installs that wheel `--no-deps` from the hash-verified lock,
  alongside the other owner wheels. The install attestation covers it. Every
  third-party runtime distribution comes from `deploy/image/requirements.txt`
  with `--require-hashes --no-deps`, so nothing resolves against an index at
  build time. That set includes `boto3`, which the S3-compatible object store
  needs. The file is a hash-locked export of `uv.lock`, generated by
  `scripts/export_image_requirements.py`, and a test fails if it drifts from
  the lock.
  The same wheel ships the `vuoro-workspace migrate` operator entrypoint.
- CI composes the fetched released wheels:
  - The three-domain catalog gate checks the pinned operation counts and
    revision.
  - The schema-22 and schema-25 upgrade proofs prepare the knowledge domain
    as a deployment does. Separate knowledge migration and runtime roles,
    `vuoro-workspace migrate` and the runtime grants come first; startup
    then gets `VUORO_KNOWLEDGE_RUNTIME_DSN`, `VUORO_KNOWLEDGE_RUNTIME_ROLE`
    and `VUORO_KNOWLEDGE_OBJECT_STORE`.

## Cutover requirement (P1c, appservice)

An image that pins `knowledge` refuses to start without its configuration.
Before deploying it, appservice must provide:

1. the knowledge migration Job, which runs `vuoro-workspace migrate` as the
   knowledge migration role and has completed;
2. the knowledge runtime DSN (`VUORO_KNOWLEDGE_RUNTIME_DSN`), the configured
   object store (`VUORO_KNOWLEDGE_OBJECT_STORE`) and the runtime grants.

The storage choice is installation-specific. S3 deployments need a
bucket-scoped credential. The supported filesystem backend needs a persistent
volume at the configured absolute path, writable by the service UID under its
normal containment settings. Neither choice grants callers knowledge scopes
or workspace membership.

Recovery must cover both the database and object store. Establish a writer
fence before creating a paired recovery point; record the exact database and
object-store backup identities together, and qualify restoring both together
before granting knowledge write access. Independent scheduled database dumps
and volume snapshots do not establish a coherent pair. Preserve existing
domain data and grants throughout the cutover.

This storage requirement supersedes the earlier P1c assumption that every
installation would use a bucket-scoped credential. Deployment-specific volume,
backup and retention configuration belongs in appservice.

Deploying the pinned image before both are in place fails startup closed. It
does not degrade.
