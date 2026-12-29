# Changelog

All notable changes to the separately versioned Vuoro distributions will be
recorded here.

## Unreleased

- vuoro-mcp-edge: `create_task` needs only a title and an idempotency key. Without
  `track_name` the task goes on the track `general`.

- vuoro-knowledge: a document that is a committed symlink is read through the
  link. `get --revision` returned the link's target path as the content, and the
  catalog reported such a document as uncommitted in a clean checkout.

- vuoro-budget and vuoro-workspace: the help of `--dsn` recommends the environment
  variable, because other processes can read arguments.

- vuoro-client: `StrictVuoroClient.snapshot` and `.changes` read a resource
  through the operations the catalog names. The caller holds the cursor. Delivery
  is at least once, and `cursor_expired` is not recovered automatically.

- vuoro-client: `wait` pauses between attempts while the service is unreachable
  or keeps answering `cursor_expired`, and when a long poll comes back empty at
  once: about 0.2 s at first, 10 s at most, with
  jitter. It retried at once before. A long poll is read for `wait_seconds` plus
  10 s; the 5 s default ended quiet polls early.

- vuoro-service: the strict invoke route refuses a body with a `Content-Encoding`
  other than `identity`. `/v1` is unchanged.

- vuoro-budget 0.1.2 adds a closed, read-only Work owner proof for explicitly
  enrolled dispatch scopes and refuses superseded runs at strict budget effect
  boundaries. The matching service endpoint is opt-in and requires its
  successor released owner composition.

- vuoro-client adds `vuoro_client.strict.StrictVuoroClient` behind the `strict`
  extra, and `load_strict_profile` for the profile that selects it. The default
  client and its dependencies are unchanged. The extra needs a vuoro-contracts
  release later than 0.2.0.

- vuoro-contracts classifies `catalog-revision-required` and
  `catalog-revision-invalid` as validation errors.

- vuoro-budget, vuoro-service and vuoro-adapter-kit:
  database connection errors use a fixed message. psycopg errors keep their
  class; a text encoding error is now a plain `ValueError`.
- vuoro-budget and vuoro-service: command-line usage errors use fixed text, as
  does an invalid `DOMAIN=VALUE` argument in vuoro-service. Their options
  refuse a PostgreSQL connection string, except `--dsn`.
- vuoro-contracts adds shared scoped references, error classification with
  effect certainty and retry guidance, and versioned digests of JSON meaning,
  each with Python and TypeScript vectors. Existing types and digests are
  unchanged. See `packages/vuoro-contracts/README.md`.

- vuoro-knowledge `search` names the section that holds the match instead of
  the title's section, matches a hyphenated identifier by its words, and
  reports `coverage`: the files read and left out per root. `validate` and
  `build` report it too.

- vuoro-service describes arguments that fail an operation's schema by field and
  rule, for example `arguments.value does not satisfy the schema rule type:
  "integer"`. The code `schema-validation-failed` and status 422 are unchanged.

- vuoro-service can bind repository grants to issued authority UUIDs. Set
  `VUORO_REPOSITORY_AUTHORITIES_FILE` to a `vuoro-repository-authorities/v1`
  map and grant `repository_authorities` instead of `repo_ids` in the identity
  registry. With a map, a Kubernetes identity binding also names a UUID, audit
  read authority needs a grant on every issued repository, and project bindings
  and observer policy may name only issued storage keys. Without the variable
  nothing changes. An envelope `repo_id` on an
  operation that is not repository-scoped no longer reaches the owner.

- vuoro-knowledge `get --revision` always returns the commit's bytes, also from
  a dirty checkout, names the resolved commit and blob, and adds a
  `source-changed` notice when the checkout differs.

- vuoro-reconciler publishes nothing for work whose current Release needs
  independent checks: the effect fails with `independent-checks-unsupported`. The
  owner still accepts such an effect, and an older reconciler publishes it.

- vuoro-reconciler refuses an acceptance by the proposing principal also after
  that principal was reissued under a new epoch, and re-reads the auto-accept
  file each cycle, so a withdrawn policy takes effect without a restart. While
  the file is missing, empty or not valid, policy acceptances are deferred
  with `policy-config-unreadable`. That has no time limit and is never recorded
  as `failed`. To withdraw a policy, disable or remove it in a valid file;
  deleting the file only suspends its acceptances.

- vuoro-client 0.1.9 adds an optional read for operator procedure progress and
  caller-relative step ownership on owners advertising `work.request.steps-v1`.
  Progress submissions require `work.request.progress-v2` and fail closed
  on older owners without exclusive starts.

- vuoro-client 0.1.9 adds optional attention reads and revision-bound deferral
  and clearing for operator requests. These require corresponding owner
  catalog entries. Existing request snapshots are unchanged.

- vuoro-service publishes a versioned tenant runtime to work schema map as
  package data, with a checked-in JSON Schema and a pure lookup helper for
  semantic versions and pinned image identities. Historical entries identify
  their prose evidence; the current row is drift-checked against the Sprintctl
  adapter pin and its compatibility constants. Each service release attaches
  the map and schema extracted byte-for-byte from the gated wheel, lists both
  SHA-256 digests in release notes and attests the assets. Extraction reads
  each wheel member through `ZipFile.read` (checking its CRC), compares the
  written file bytes with a fresh member read, and verifies the bytes' SHA-256
  against that member's SHA-256 entry in wheel `RECORD`. Published 0.1.105
  predates the map; the next service release is the first carrying it in both
  the wheel and standalone release assets.

- vuoro-client 0.1.8 sends each invocation's request ID in both the v1 JSON
  envelope and `X-Request-ID`, fixing gateway identity correlation for
  generated and caller-supplied IDs.

## vuoro-service 0.1.123

Carries vuoro-mcp-edge 0.1.14 and Sprintctl 0.39.0 (from 0.37.0).

- **Task management for bots and agents:** new MCP tools `update_task`,
  `comment_on_task`, `list_tasks`, `list_repositories` and `list_sprints`.
  `describe_work` also returns the description, the comments, and who created and
  changed the task. Every writing tool takes an optional declared `agent`, and
  `initialize` and `server/discover` return `instructions`. `create_task` uses
  `work.item.create-v2`.
- **New authority:** `update_task` and `comment_on_task` need `work:task.update`,
  which nobody has by default. Give it, with a repository grant, to the principals
  that may change tasks. `GET /mcp/capabilities` lists the assertion authorities
  the edge accepts; an issuer should check it before it asserts the new one.
- **Write scopes:** `work.read.write-scope-overlaps` is new, and a write scope can
  be a repository prefix.
- **Other new operations:** `work.effect.state-v1`, `work.evidence.evaluate-v2`,
  `work.lease.acquire-v2`, `work.lease.heartbeat-v2` and
  `work.lease.report-outcome-v3`. `work.event.add` and `work.item.note` now refuse
  the event types `item-created`, `item-updated`, `item-commented` and
  `agent-declared`.
- **Catalog:** it goes from 171 to 180 operations and its revision changes. A
  client that holds the old revision gets `stale-catalog` and reads it again.
- **Retries across the upgrade:** `create_task` moves from `create-v1` to
  `create-v2`, so a create sent before the upgrade and retried after it with the
  same `idempotency_key` makes a second task.
- **Upgrade effect:** no migration; Work stays at schema 38 and still accepts 32
  to 38. From 0.1.120 or earlier, follow the steps of those releases as well.
- **Upgrade order:** upgrade the service, then the MCP edge and other clients, then
  grant the new authority.
- **Rollback:** the previous image is enough. Sprintctl 0.37.0 reads a stored
  write scope that has a repository prefix as no declared scope.

## vuoro-service 0.1.122

Carries vuoro-mcp-edge 0.1.13. Only the MCP server changes.

- **Creating a task:** `create_task` no longer needs a sprint id. Without one the
  task goes into the repository's active sprint. If none or several are active,
  nothing is created and the answer lists the sprints to choose from. This needs
  `work:read`; a caller without it must still give `sprint_id`.
- **Retries:** the same `idempotency_key` returns the first task, also after the
  active sprint has changed. With many sprints the first task may not be found;
  the answer is then `idempotency-conflict`, which says that the key is used.
- **Sprints in reads:** `list_ready_work` and `describe_work` show each item's
  sprint (id and name).
- **Several repositories:** every tool now takes `repo_id`, and `repo-id-required`
  names the repositories the caller may choose.
- **Upgrade effect:** no migration and no new owner version. Work stays at schema
  38 and still accepts 32 to 38. The service API and its catalog do not change.
  From 0.1.120 or earlier, follow the steps of those releases as well.
- **Rollback:** the previous image is enough.

## vuoro-service 0.1.121

- **Independent checks:** a Release can require that someone other than the
  worker checks the result. The new operation `work.outcome.verify-v1` records
  that verdict; until then the report waits. Work that does not ask for this is
  unaffected. See `docs/architecture/grant-and-identity-enforcement.md`.
- **Independent checks, authority:** the operation needs the new authority
  `work.outcome.verify`, which nobody has by default. Give it to a principal that
  does not do the work. Until you do, work that asks for independent checks
  cannot be accepted.
- **Independent checks and effects:** do not combine them yet. For such a Release
  `work.effect.export-proposal-v2` to `-v4` answer 409
  `proposal-export-unsupported-contract` and `work.effect.basis-v1` and `-v2`
  answer 409 `effect-basis-invalid`. The owner still takes and accepts a proposal
  for it. A vuoro-reconciler built from the source of this release or later refuses
  to publish it; an older one publishes it. The package version does not tell them
  apart: both say 0.1.0.
- **Old contracts:** work that still has an `identity-separated` contract from
  Sprintctl 0.9.0 can be leased again and then needs a verdict.
- **Migration jobs:** the Kustomize work Job and the Compose migration pass the
  database URL to `sprintctl` and `vuoro-workspace` by environment, not as an
  argument that other processes can read. The Job still takes its DSN from
  `VUORO_WORK_MIGRATION_DSN`, so an overlay that sets only that needs no change. An
  overlay with its own command should drop `--url` too, one that patches the old
  arguments by position must drop that patch, and one that already sets
  `SPRINTCTL_URL` must stop doing so.
- **Request log:** `vuoro-service serve` writes one JSON line to stdout for each
  request under `/api/` and `/internal/`: the principal, the client's proven id
  and its stated name and version, the operation, and the status. The service
  writes no credential, argument or payload to it. The MCP edge now states its own name and version to
  the service. See `docs/architecture/request-log.md`.
- **Upgrade effect:** no migration; Work stays at schema 38 and still accepts 32
  to 38. The audit schema does not change either. Pins the published, attested
  Sprintctl 0.37.0 and auditctl 0.4.0 wheels in every image profile. The other
  owners are unchanged. A database that 0.1.120 still runs on schema 35 works too;
  its move to 38 stays the migration described for 0.1.120. From 0.1.119 or
  earlier, follow the steps of 0.1.120 as well. In those steps, read Sprintctl
  0.37.0 for 0.35.0.
- **Upgrade order:** back up, stop every runtime that uses the database, upgrade
  all of them to Sprintctl 0.37.0, then start them. Upgrade the service before
  the clients. Sprintctl 0.35.0 ignores the expiry of an attempt authorization and
  would redeem an expired one, and 0.36.0 and older do not enforce independent
  checks.
- **Rollback, independent checks:** first settle, withdraw or reject all work that
  requires them. Sprintctl 0.36.0 and older do not enforce the requirement: a plain
  accept closes such work, and after a `revise` the worker can settle it alone.
  `docs/architecture/grant-and-identity-enforcement.md` has a query that finds it.
- **Rollback, attempts:** to go back to 0.1.120 the old pin is enough to run; no
  restore is needed. To go back to 0.1.119 or earlier after the migration to 38,
  restore the backup. After a rollback to 0.1.120 two effects remain. Sprintctl 0.35.0 redeems an expired authorization, so first redeem or
  seal every one that has an `expires_at`. And 0.35.0 cannot return an attempt
  that has one, also when it is redeemed or sealed: `work.effect.attempt-get-v1`
  answers 500 `adapter-result-invalid` until the runtime is upgraded again. The
  records are kept. No operation lists attempts, so callers need their ids.
- **Rollback, audit:** auditctl 0.3.1 reads and continues what 0.4.0 stored, with
  two exceptions: a record of class `decision`, and a record whose `detail` is
  empty, as `auditctl add --detail ""` writes it. Every page that holds one answers
  500 `adapter-result-invalid`, and a reader has to step over it with
  `after_offset`. Look for both before going back. Receipts still work. Lines that carry
  `resolved_context` are refused again.
- **Audit submissions:** the service now stores lines as `auditctl add` writes
  them. Before, it refused every one with 422 `schema-validation-failed`, because
  of their `resolved_context`. That member can hold local paths; it is neither
  stored nor returned. Records of class `decision` are accepted as well, with the
  same authority `audit.observation.submit`: every client that may submit may now
  store one.
- Audit results have new required members: `missing_observations` on a page,
  `state` on a receipt lookup, both on a stream status. A consumer with its own
  closed copy of the old schemas has to replace it first.
- `audit-database-unavailable` (503) on a submission now means that the record may
  have been stored. The error table says "effect unknown"; send the same record
  again. It said "nothing happened" before.
- **New refusals:** `effect-self-acceptance-refused` (409) when the acceptor has
  the issuer and subject of the proposer, `effect-attempt-expired` (409) for a
  late redemption, and `self-approval-refused` (403) now also after a principal
  was reissued. For a verdict: `independent-verifier-required` (403),
  `verification-unsatisfied` and `evidence-missing` (422), and
  `evidence-contradicts-report`, `verification-basis-stale` and
  `independent-checks-not-required` (409). A worker's own report can get
  `evidence-contradicts-report` too.
- `work.effect.attempt-open-v1` takes `ttl_seconds`, 1 to 86400 and by default
  86400, and returns `authorization.expires_at`. An authorization opened before
  this release has no expiry; redeem or seal it. One that expired cannot be
  opened again for the same intent revision: submit a new proposal. A caller that
  passes no `ttl_seconds` gets the 24 hours too.
- New read `work.read.repositories`: the stored repositories the caller is
  authorized to read. With a repository authority map it returns storage keys,
  not the names or UUIDs that callers use in `repo_id`.
- `work.identity.current` also returns the caller's own `authorities`, and
  `vuoro-ops role-probe` includes them in its report.
- The catalog has 168 operations on schema 35 and 171 on 38. Its revision
  changes, so a client that holds the previous catalog gets `stale-catalog` and
  must rediscover. A client that checks attempt results against the previous
  schemas refuses `expires_at` until it does.

## vuoro-service 0.1.120

- **Upgrade effect:** a Work migration from schema 35 to 38. Pins the published,
  attested Sprintctl 0.35.0, auditctl 0.3.1 and vuoro-workspace 0.1.4 wheels in
  every image profile, and vuoro-budget 0.1.2 in the budget variant only. The
  default composition and image still have no budget owner. The service does not
  migrate at startup.
- **Upgrade order:**
  1. Send queued audit records with the old release if any use a form listed
     under "New refusals".
  2. Pin Sprintctl 0.35.0 in every runtime that shares the database and restart
     it. It runs on schemas 32 to 38; Sprintctl 0.34.0 refuses 36 and later.
  3. Give the runtime role rights on tables the migration will create, as the
     role that migrates or for it: `ALTER DEFAULT PRIVILEGES FOR ROLE
     <migration role> IN SCHEMA <work schema> GRANT SELECT, INSERT, UPDATE ON
     TABLES TO <runtime role>`. Set for another role it has no effect.
  4. Stop writers and back up the database.
  5. Migrate with the owner's `sprintctl remote-schema migrate`, as the migration
     role. If step 3 was left out, grant the same rights on `project_dep` now;
     next-work reads fail until then.
  6. Restart every service on the database. The three `work.project.dep.*`
     operations are registered at start, and only from schema 37 on.
  7. Check with a `work.read.next-work` call through the service. A compatible
     handshake is not enough: it passes without the grant and the read fails.
- **Rollback:** before step 5 the old pin is enough. After it, restore the backup
  and the old pin; everything written since the backup is lost. There is no
  downgrade.
- **New refusals.** Auditctl 0.3.1 refuses with 422 `audit-observation-invalid`
  some records that 0.1.9 accepted: larger than 16,384 bytes, timestamps not in
  the current form (such as `2026-01-01 00:00:00Z` or `2026-01-01T00:00Z`), and
  payload numbers such as `1e16` and `-0.0`. A stream has no gaps, so a refused
  record holds up the later records of its stream until it is corrected. Sprintctl 0.35.0 refuses
  a malformed `acceptance_contract.write_scope`, and submitted evidence of the
  kind `historical-source/v1`.
- **Do not declare a write scope on effect work yet.** It does not stop
  anything: vuoro-reconciler's ordinary path does not check the scope and still
  publishes the effect. Its protected path cannot process such an effect, because
  the older basis operation refuses it, as do the older proposal exports.
- New operations: `work.project.dep.add-v1`, `.remove-v1` and `.list-v1`
  (dependencies between a project's repositories), `work.effect.basis-v2` and
  `work.effect.export-proposal-v4`.
- Changed payloads: next-work has `graph_ready`, `dispatch_admissible` and
  reasons, and may report `waiting_on_other_repositories`;
  `work.project.next-work-explain` returns explanations under `next_work` and
  counts under `summary`; next-action kinds gain `document-ready-item`, and
  `triage-unreserved-active-item` is now `resume-unreserved-active-item`. An
  item held only by another repository is `blocked` with an empty `blocked_by`
  in `work.public.item-v1`. Work archives report
  `omitted_project_dependencies`, and completion assessment may report
  `remote_blocker_count`.
- Workspace search returns `anchor` on each hit, `artifacts_without_text` and
  `texts_partly_indexed`; a repository relation accepts an optional `section`.
- An unreachable audit database is now 503 `audit-database-unavailable`; nothing
  happened and the call may be retried.
- The service can serve a strict transport under `/api/strict/v1`, on which
  every invocation names the exact catalog revision. It is off unless
  `VUORO_STRICT_TRANSPORT_ENABLED=true`. `/v1` is unchanged. See
  `docs/architecture/strict-transport.md`.
- The budget variant can serve the Work owner proof of vuoro-budget 0.1.2. It is
  off unless `VUORO_BUDGET_DISPATCH_WORK_PROOF_ENABLED=true`, which also requires
  the budget dispatch identity to be enabled.
- Database connection errors and command-line usage errors use fixed text.
- The catalog has 166 operations on schema 35 and 169 once the service has been
  restarted on 38. Its revision changes both times. After each change a client
  that holds the previous catalog gets `stale-catalog` and must rediscover.

## vuoro-workspace 0.1.4

- Search returns `anchor` on each hit (page, or line and Markdown heading, in
  the exact version; null when there is none), `artifacts_without_text` and
  `texts_partly_indexed`, and `index_complete` is false when a text is longer
  than the 200,000 characters that are searched. A client that validates
  against the old strict result schema refuses the new fields until it reads
  the catalog again. A `repository_document` relation accepts an optional
  `section`. No migration. The catalog revision changes when a service release
  pins this Workspace.
- Comments in fenced code are no longer taken for headings, and a heading keeps
  a final `#` that belongs to its text, as in `# C#`.
- Database connection errors use a fixed message. psycopg errors keep their
  class; a text encoding error is now a plain `ValueError`.
- Command-line usage errors and an invalid schema mode use fixed text. Options
  other than `--dsn` refuse a PostgreSQL connection string.

## vuoro-service 0.1.119

- Pins the published, repository-attested vuoro-budget 0.1.1 wheel in the
  optional four-domain service composition. Enables the dedicated dispatch
  identity and private owner preflight only for explicitly selected hosted
  budget deployments with current enrollment.
- Retains the default and Lane adapter pins. Work schema 35 and accepted
  Work schemas 32–35 are unchanged. Budget schema 1 remains current, with
  explicit owner migration required for a first budget installation.
- Uses the locked security dependency updates for PyJWT 2.15.1 and certifi
  2026.11.20.

## vuoro-budget 0.1.1

- Adds the closed, operation-bound signed dispatch identity and owner preflight
  against current Sprintctl run, attempt and active lease scope.
- Retains the nine public operations, operation receipt contract and Budget
  schema 1.

## vuoro-budget 0.1.0

- Adds a shared spending budget per commitment. Concurrent attempts reserve
  against it atomically on PostgreSQL, missing bills retain their hold, and
  cancellation states explain in-flight work. Includes a spend-control
  inventory by provider and execution route.

## vuoro-service 0.1.118

- Pins the published, attested vuoro-workspace 0.1.3 wheel in both image
  profiles. Sprintctl stays on 0.34.0.
- Serves `knowledge.workspace.context-v1` and
  `knowledge.workspace.affected-v1`, which need `knowledge:read`. Item creation
  and revision drafts accept an optional `context`. Search hits, item reads and
  artifact downloads gain `in_force`.
- The catalog revision changes and the catalog has 164 operations. A client
  that holds the previous catalog gets `stale-catalog` once and must rediscover.
- No migration is needed. Work schema 35 and Workspace schema 1 remain current,
  and Work schemas 32–35 remain compatible.

## vuoro-service 0.1.117

- **Upgrade effect:** pins the published, attested Sprintctl 0.34.0 wheel in
  both image profiles. A dependency on a withdrawn or rejected item no longer
  counts as resolved. Open items that depend on one leave ready work, and can
  no longer be claimed, started or settled by an outcome report. This applies
  to existing data as soon as the new image serves. To continue such an item,
  remove the dependency with the command the refusal prints.
- Pins the published, attested vuoro-workspace 0.1.2 wheel in both image
  profiles. The artifact download result gains `relations`, and every relation
  gains `target_changed`.
- The catalog revision changes and the operation set does not. A client that
  holds the previous catalog gets `stale-catalog` once and must rediscover.
- No migration is needed. Work schema 35 and Workspace schema 1 remain current,
  and Work schemas 32–35 remain compatible.

## vuoro-workspace 0.1.3

- Records can declare a kind of context: `preference`,
  `standing_decision`, `observation`, `hypothesis`, `lesson` or
  `creative_canon`, with its basis, original authority and expiry.
  `knowledge.item.create-v1` and `knowledge.revision.draft-v1` accept an
  optional `context`. Two new read operations need `knowledge:read`:
  `knowledge.workspace.context-v1` says which records are in force and why the
  others are not, and explains what a deletion leaves behind;
  `knowledge.workspace.affected-v1` lists what rests on a corrected record,
  within stated bounds. Every `knowledge.workspace.search-v1` hit,
  `knowledge.item.read-v1` and `knowledge.artifact.download-v1` result gains
  `in_force`, because approved text can be superseded by another record or
  expired. Existing records read as kind `unknown`. Import results gain
  `warnings`. Export and
  import keep a rule superseded when the record that superseded it was deleted.
  There is no schema migration. The catalog revision changes when a service
  release pins this Workspace.

## vuoro-workspace 0.1.2

- The artifact download result gains `relations`, the version's relations, and
  every relation gains `target_changed`. The knowledge catalog revision changes.
- The change feed drops the payload of deleted items and artifacts.
  `index_complete` is computed instead of always true.
- Import keeps the review history of versions with missing bytes, which now
  answer `object-missing` instead of `not-found`, and keeps reject reasons.
- The `rebuild_index` store method re-extracts search text. It is not a served
  operation.
- No migration is needed. The composed service pins stay on 0.1.1.

## vuoro-service 0.1.107

- Pins the published, attested Sprintctl 0.30.0 wheel in both image profiles.
  Work schema 34 remains current and schemas 32–34 remain compatible.
- Adds retry-safe task creation and independent browser outcome review. The
  Work owner binds acceptance to the exact report, release and evidence.
- Adds a capability-gated MCP task creation tool and initializes the Work
  catalog from the observed PostgreSQL schema before serving.
- Documents Compose install, backup, restore, upgrade and image rollback with
  separate database credentials for runtime and migration roles.

## vuoro-service 0.1.106

- Prepares merged #321 Lane owner composition and #322 bounded work
  connections. Work composition uses one shared owner connection across
  project members, permits at most two private-delivery leases, and waits up
  to five seconds to acquire a connection.
- Keeps the Sprintctl 0.28.1 and vuoro-workspace 0.1.1 owner pins. Work schema
  34 remains current, schemas 32–34 remain compatible, and no migration from
  0.1.105 is required. This remains source/package preparation, not deployment
  or field acceptance.
- Adds the tenant runtime to work schema map and its checked-in JSON Schema to
  the service wheel and standalone release assets, with both asset digests
  listed and attested in release notes.

- vuoro-service 0.1.105 release-preparation candidate carries the private
  Cloud service-identity verifier and owner-only loopback app from merged
  source. The routes remain default-off, no private ingress/TLS issuer is
  qualified. Its Sprintctl 0.28.1 lock points at the published, attested wheel
  and recorded source revision. Its owner declares work schema 34 current and schema numbers 32–34 compatible;
  the exact historical schema32/33 catalogs are not independently qualified here.
  Migration from schema 31 to 34 is explicit.
  Disposable PostgreSQL qualification covers schema29→34; this remains source/package
  preparation only, not a deployment or field acceptance.

- vuoro-service 0.1.102 candidate pins released Sprintctl 0.27.0 and
  vuoro-workspace 0.1.1. It requires explicit work schema 30 migration;
  knowledge schema remains 1. It exposes the owner principal receipt and
  workspace identity operations without claiming session delivery, source
  verification, work-to-workspace provenance, or field deployment.

- vuoro-client 0.1.7 adds a thin invocation for a publisher-principal
  continuation-packet receipt, with matching compiled TypeSpec request/result
  models. The operation requires an explicitly advertising schema-30 owner.
  The owner chooses session routing metadata; a receipt proves neither native
  session consumption nor wake and grants no effect authority. Existing
  continuation reads keep their v1 shape and semantics.

- vuoro-service 0.1.99 / vuoro-mcp-edge 0.1.9: pin Sprintctl 0.24.0 for
  the bounded session-note write and predecessor-context contracts. PostgreSQL
  schema 28 is unchanged; no migration is required.

- Sprintctl 0.24.0 caps new session notes at 16,384 Unicode characters and
  caps predecessor-context results at 1 MiB of compact UTF-8 JSON. The record
  edge publishes and validates the matching write bound, accepts byte-limited
  short pages with progressing per-list cursors, and preserves explicit
  failure for a historical row that cannot fit. No edge-held credential or
  database access is introduced.

- vuoro-service 0.1.97 / vuoro-mcp-edge 0.1.8: E4 records a rejected
  rate-limit citation, forwards the owner parking disposition, and observes
  a later explicit release/reclaim through bounded work facts. Exact owned
  evidence reads never substitute the tail. Read-only refillability uses
  the owner clock; reclaim recording uses existing caller scopes and cannot
  undo a successful claim. Declared model families label observations only;
  unknown family comparisons stay unknown. No model selection, scheduled
  release or new credential is introduced. Sprintctl 0.22.0 provides the
  additive reads on unchanged schema27; rollout needs no migration.

- vuoro-service 0.1.96 candidate: composes the released vuoro-workspace 0.1.0
  knowledge owner (`vuoro-workspace-v0.1.0`, SHA-256
  `b563f5bfdda15d97ae1e89533fe9b0e906c5d2cd50edee371b1d3fc336e7b22f`) as a
  third required domain, `knowledge`. Its 18 `knowledge.*-v1` operations are
  added, giving a 120-operation catalog, revision `270c8e6c…`. Every work and
  audit descriptor is unchanged.
  - Startup requires `VUORO_KNOWLEDGE_RUNTIME_DSN`,
    `VUORO_KNOWLEDGE_RUNTIME_ROLE` and `VUORO_KNOWLEDGE_OBJECT_STORE`, and
    gates the knowledge schema read-only. It never migrates. A deployment
    must first run `vuoro-workspace migrate` as the knowledge migration role
    (appservice P1c).
  - The image adds the vuoro-workspace wheel `--no-deps` from the lock, plus
    `boto3` for the S3 object store.
  - Sprintctl 0.19.0, Auditctl 0.1.9, adapter-kit 0.2.2 and schema-runtime
    0.1.0 stay pinned.

- vuoro-mcp-edge: `list_ready_work` and `describe_work` accept an optional
  per-call `repo_id`. Calls default to the sole authorized repository and
  require an explicit authorized selection when the assertion covers multiple
  repositories; the gateway assertion and grant model are unchanged.

- vuoro-service 0.1.95 candidate: composes the released Sprintctl 0.19.0
  owner (work schemas 23 to 25) with its adapter-kit 0.2.2 dependency.
  Ten agent directory and inbox operations, `work.agent.*` and
  `work.message.*`, are added, along with run invocation receipts and
  acceptance/basis reads. The result is a 102-operation catalog in which
  every previous descriptor is unchanged. Composition now records the work
  schema version that its read-only startup handshake observed, so the owner
  serves its schema-gated operations. Startup still runs no DDL. The 0.1.93
  closure at schema 22 must be migrated explicitly with
  `sprintctl remote-schema migrate`, and CI qualifies that path from the
  actual old wheels. The inbox conformance suite runs against the released
  owner in CI. Auditctl 0.1.9, schema-runtime 0.1.0 and client 0.1.2 stay
  pinned. Rollout is separate deployment work. vuoro-shared stays the
  authoritative inbox store until Q1(b).

- vuoro-service 0.1.94 / vuoro-mcp-edge 0.1.7 candidate: adds caller-bound
  `explain_acceptance` using the pinned operator-projection 0.2.5 release.
  The tool requires both work-read and effect-read authorities, checks read
  semantics against the exact catalog revision and redacts private owner
  records. Its result reports P1 link consistency and unavailable sources;
  currentness and current authorization remain unknown. Owner adapter and
  client release pins stay unchanged. Cloud rollout and real-client acceptance
  remain separately qualified deployment work.

- vuoro-service 0.1.93 candidate: packages the already merged MCP edge
  `preview_acceptance` and `read_work_delta` reads with the service, and adds
  Git to the service image so the pinned Sprintctl preview parser can report
  declared diff paths. The reads remain advisory and authority-scoped; they
  do not accept an EffectIntent or write owner state. Client 0.1.2 and the
  immutable Sprintctl 0.18.0, auditctl 0.1.9, adapter-kit 0.2.0 and
  schema-runtime 0.1.0 dependencies stay pinned. Runtime activation and an
  entitled live preview require separate rollout verification.

- vuoro-service 0.1.85 release candidate: mounted native identities may carry an
  explicit issuer-controlled workspace partition. Omitted bindings remain
  unbound; invalid metadata and caller-supplied headers cannot mint a binding.
  No capability, repository scope or migration change. Native commissioning
  and runtime rollout remain separately verified deployment-owner work.

- docs: market integration milestone MI-1 plan (reconstruction view, provider
  evidence ingestion, conformance coverage matrix, evidence completeness) and a
  README status table that states what is proven, what is not, and where current
  truth lives. Documentation only; no behaviour change.
- vuoro-knowledge 0.1.0 (new, proposed): documentation resolution and provenance
  over Git-authored knowledge. Adds the `vuoro-knowledge/v1` metadata contract
  (frontmatter or `knowledge.toml` sidecar), a validator, a rebuildable
  catalog, `search`/`get`/`resolve_context`, and reproducible context manifests
  bound through Sprintctl's existing evidence refs. No served catalog operation
  is added (docs/architecture/knowledge-resolution.md).

- vuoro-service 0.1.83: pins the verified attested Sprintctl 0.12.0 owner wheel
  and enables accepted-effect restart proof against that published owner. Remote
  schema remains 20; Cloud OAuth mapping and deployment are separate prerequisites.


- Effect proposals now use sprintctl's atomic served owner through caller-only
  assertions, bound to an item and run. Trusted reconciliation checks the
  revision and canonical content digest against acceptance before effects,
  and reports the signed commit/PR through mark-applied. Accepted discovery
  uses its separate owner capability; deployment awaits the released consumer runtime
  and Cloud mapping (agentops#2567, #2598, #2600).

- Provider-neutral lease conformance: seven safety/workflow scenarios bind the
  reference LeaseStore and pinned sprintctl owner on disposable PostgreSQL; an
  INV-L1 mutant detects false success on a superseded report.

- vuoro-service: the reference LeaseStore models same-holder Case B reactivation
  in place, preserving an expired current lease's identity, issue time and TTL;
  superseded lease ids remain permanently dead (agentops#2570).

- vuoro-service 0.1.82: the work adapter is repinned from sprintctl 0.10.1 to
  0.11.0 (tag commit 2c61b36b, wheel sha256 f7664efa...7e398), which adds
  remote work schemas 19 (`work.effect.*` effect-intent store) and 20 (run
  continuation: `work.run.register-v1` accepts `predecessor_run_id`, the
  paged `work.run.predecessor-context-v1` read, serialized note inserts). The
  work catalog grows from 63 to 70 operations (six `work.effect.*`, one
  `work.run.predecessor-context-v1`); the two-domain catalog is 75. With this
  runtime the edge's run continuation is live (its capability detection finds
  the operation); the effect-intent operations are served by the owner, but
  the edge's E3 effect tools stay hidden until a durable intent store is wired
  (`_production_intent_store()` still returns None).
  **Upgrade order:** sprintctl 0.11.0 refuses a remote schema below 20
  (`MINIMUM_SCHEMA_VERSION = 20`), so the shared authority database must be
  migrated to schema 20 with the 0.11.0 migrator *before* this runtime starts;
  0.1.81 (schema 18) will not run against a schema-20 database either.
  **Rollback:** restore the pre-migration database backup and redeploy 0.1.81.

- vuoro-mcp-edge: `read_predecessor_context` is paged (follows sprintctl#114's
  bounded `work.run.predecessor-context-v1`): optional `limit` (1-500),
  `after_note_id` and `after_chain_seq` are forwarded, and the owner's
  `next_after_note_id` / `next_after_chain_seq` cursors are returned (null
  when a list is exhausted). A malformed cursor from the owner fails closed
  as `record-shell-unavailable`.

- vuoro-mcp-edge: run continuation over the sprintctl record store
  (agentops#2525). `SprintctlRecordStore` serves `read_predecessor_context`
  and `register_run`'s `predecessor_run_id` when the runtime shell's catalog
  advertises `work.run.predecessor-context-v1` (sprintctl 0.11.0, work schema
  20), detected at request time; against sprintctl 0.10.x neither is listed,
  as before. A toolset tool may now carry a `describe` hook that decides at
  request time whether and how it is listed. Takes effect once vuoro-service
  repins the work adapter to sprintctl 0.11.0.

- vuoro-service 0.1.81: main's next release after the 0.1.80 hotfix tag. The
  work adapter is repinned from sprintctl 0.10.0 to 0.10.1, which carries the
  sprintctl#2110 served-runtime reconnect fix that 0.1.80 shipped on the
  0.1.72 line (via 0.7.5). The served PostgreSQL connection now survives
  database restarts: a missing, closed or broken connection is replaced before
  dispatch; after a connection loss only pure reads and durably keyed commands
  replay once, others return `postgres-runtime-unavailable` (503, outcome
  unknown); `/health/ready` reconnects and probes the database (bounded by the
  connect timeout) instead of latching false; TCP keepalives and
  `tcp_user_timeout` bound in-flight hangs. 0.10.0 had only the earlier
  quarantine, under which readiness stayed false after a restart until the
  process was restarted. Work schema stays 18 (the 17/18 migrations are
  identical in 0.10.0 and 0.10.1), so no tenant migration beyond what 0.1.79
  needs. vuoro-mcp-edge is unchanged (its claim tools need sprintctl 0.10.0 or
  later).

- vuoro-service 0.1.80 was released from the 0.1.72 hotfix line
  (`maint/vuoro-service-0.1.72`, vuoro#154), not from main: it repins the
  deployed line's work adapter to sprintctl 0.7.5 (sprintctl#2110, served
  runtime connection recovery) for vuoro-shared, which stays on work schema
  16. The tag `vuoro-service-v0.1.80` is taken, so main's next vuoro-service
  release is 0.1.81.

- vuoro-service 0.1.79 / vuoro-mcp-edge 0.1.6: the coordinate bucket ships
  (agentops#2520, E2b).
  `claim_tools.build_toolset` now serves `claim_work`, `heartbeat` and
  `report_outcome` (bucket `coordinate`, authority `work:claim`) over
  sprintctl 0.10.0's durable lease: `work.lease.acquire-v1`,
  `work.lease.heartbeat-v1` and `work.lease.report-outcome-v1` (never the
  deprecated `work.lease.complete-v1` alias). The outcome tool is
  `report_outcome`, not `complete_work`, per the contract's agentops#2540
  amendment. Each tool resolves the caller's run first, then makes exactly one
  owner call through the record store's shell client
  (`SprintctlRecordStore.shell_client`, new) with the caller's assertion; the
  edge holds no lease state and never schedules, expires or retries.
  `claim_work` refuses `ttl_seconds` (`invalid-arguments`), and a same-key
  retry is re-evaluated by the owner (`resumed: true`), not replayed.
  `heartbeat` takes no `idempotency_key`. A lease without
  `heartbeat_interval_seconds`, or an adapter without the operations, is
  `claim-owner-incompatible`. Owner refusal codes and messages pass through
  unchanged (`claim-superseded` carries its generations in the message only,
  because vuoro-service's `OperationRejectedError` has no details). The tools
  are listed wherever the durable record store is composed; they stay
  uncallable through the gateway until vuoro-cloud grants `vuoro:work.claim`
  and adds their `MCP_TOOL_SCOPES` rows. The edge and the tenant runtime must
  be pinned together: these tools need a runtime whose work adapter is
  sprintctl 0.10.0 or later. `tools/list` and `server/discover` now list only
  the tools whose bucket authority the caller's assertion carries (built-in
  read tools and every toolset alike), and `tools/call` checks that authority
  before it validates arguments. vuoro-service 0.1.79 carries no service
  code change; it bumps because vuoro-mcp-edge ships in the vuoro-service
  image, so the tenant runtime image pins edge 0.1.6 with the 0.10.0 work
  adapter (remote schema stays 18). (agentops#2520, #150)

- vuoro-service 0.1.78 / vuoro-mcp-edge 0.1.5: the work adapter is pinned to
  sprintctl 0.10.0
  (56bfbc4, wheel sha256 `d8cc3515…4270`; remote schema stays 18, so no
  tenant migration). The 0.10.0 adapter catalog makes lease verification
  profiles requirement sets (`verification.profile` enum -> pattern,
  `requirements` required, agentops#2539) and adopts the operator's lease
  contract (600 s authority TTL, the `ttl_seconds` acquire input removed,
  120 s heartbeat, derived generation, `claim-superseded`, agentops#2540).
  It adds `work.lease.report-outcome-v1` and keeps `work.lease.complete-v1`
  as a deprecated alias (work operations 62 -> 63). No Vuoro code calls
  the sprintctl lease operations yet: the claim toolset stays unserved and
  `vuoro:work.claim` is still reserved. The released-adapter validators
  expect the 0.10.0 catalog. (agentops#2539, agentops#2540, #148)

- vuoro-service 0.1.78: `lease.py`'s in-memory `LeaseStore` conforms to INV-L1
  (the operator's lease contract, agentops#2540). A late completion under an
  expired or superseded lease is still refused with `LeaseNotCurrentError`,
  but when it comes from the lease's own holder, it and its optional
  `result` are now retained as a non-settling outcome
  (`RetainedOutcome`, `disposition="stale"`, `settlement_effect="none"`,
  read through `LeaseStore.retained_outcomes(subject)`) instead of being
  discarded. `complete` takes an optional keyword `result`. An unknown lease
  id, another holder's completion, or a retry of a completion that already
  succeeded still leaves nothing, and the refusal looks the same either
  way. The retained result is a copy. The E2/E3 contract
  §6 records the sprintctl lease changes from agentops#2539 and #2540.
  (agentops#2540, #147)

- vuoro-mcp-edge 0.1.5: `/mcp` conforms to the published MCP 2026-07-28 schema
  where the `mcp-strict-client` job found it did not (agentops#2526). Wire
  changes: `ping` answers `{"resultType": "complete"}` (was `{}`); an error
  answered before the request id is known (parse error, batch, non-object
  body, invalid id, and the 401/400/413/415/503/405 refusals) omits `id`
  instead of sending `"id": null`; a header/body mismatch (`-32020`) is
  HTTP 400 (was 200); an unsupported `MCP-Protocol-Version` is `-32022` with
  `data.requested` and `data.supported` (was `-32600` without data), still
  HTTP 400. The strict-client job's known-deviation list is now empty and it
  checks assertion replay refusal and upstream edge proofs (#134).
  (agentops#2526, #146)

- vuoro-mcp-edge 0.1.5 (breaking for `RunRegistry` implementers): run continuation
  across identities (TS-8 second route). `register` takes an optional
  `predecessor_run_id`. The registry refuses it with
  `predecessor-not-eligible` unless the predecessor shares the caller's
  workspace and repository. The edge first requires `work:read`. The new
  read-bucket tool `read_predecessor_context` returns the predecessor's
  session notes and evidence through the successor's own run. The successor
  inherits no authority: the predecessor's run still resolves only to its own
  binding. Neither is advertised against `SprintctlRecordStore` until sprintctl
  records predecessors, so the served tool list is unchanged. The E2/E3
  contract §4 records the rules. (agentops#2525, #145)

- vuoro-service 0.1.78 / vuoro-mcp-edge 0.1.5: replay hardening from the #134 review (agentops#2530). The
  shell's startup watermark now applies to the edge-proof route as well as
  the direct route, so a shell-only restart no longer resets the per-jti
  proofed-use cap (7): an assertion issued more than 2 s before the shell
  started is refused with 401 `identity-replayed` (edge: `-32003`) on
  either route. A tool call whose shell calls span a shell restart now fails
  as a tool error carrying `identity-replayed` (the edge does not turn it
  into `-32003`), and the client calls the tool again. The assertion lifetime bound
  (`exp - iat` at most 30 s, which the 50,000-entry replay cache is sized
  for) is a named constant and is tested to refuse long-lived assertions
  before they reach the cache. vuoro-mcp-edge tests: the ledger behaviour
  test compares winners by value, says its gathered writers are not a race
  for the in-memory ledgers, and records that sprintctl's ledger key also
  carries the repo. `IdempotencyLedger` is unchanged. (agentops#2530, #144)

- vuoro-service 0.1.77 / vuoro-mcp-edge 0.1.4: the work adapter is pinned to
  sprintctl 0.9.0
  (711ccb2, wheel sha256 `9ad68e09…2e7a`; remote schema 18, adding the
  exclusive durable work lease and outcome reports, agentops#2520). The
  0.9.0 adapter refuses a schema-17 tenant until that tenant's
  `vuoro-migrate` job has run the 17 -> 18 migration on roll-out. The adapter
  registers four new `work.lease.*-v1` operations. The claim toolset stays
  unserved: `vuoro:work.claim` is still reserved and `claim_tools` still
  lists nothing. (agentops#2520, #142)

- vuoro-service 0.1.77 / vuoro-mcp-edge 0.1.4: gateway assertions are accepted
  once (agentops#2519). The first verifier (the shell for direct gateway
  traffic, the MCP edge for `/mcp`) consumes `(subject, jti)` in a bounded,
  expiring in-memory cache; a replay is 401 `identity-replayed` (edge:
  JSON-RPC `-32003`), a full cache refuses new assertions with 503
  `identity-replay-capacity` (edge: `-32004`). `jti` no longer has to equal
  `request_id`, and its format is not checked. Edge -> shell calls carry a
  one-use, body-bound `X-Vuoro-Edge-Proof` under a pod-local key, so
  multi-call tools keep working and a captured call cannot be replayed. The
  shell records which route claimed each jti and refuses it on the other,
  and accepts at most 7 proofed uses per assertion. While `/mcp` and the
  shell share an audience, the edge requires `client_id` and `grant_id`.
  Deployment: both containers need a
  memory-backed `emptyDir` at `/run/vuoro/edge-proof` and
  `VUORO_EDGE_PROOF_KEY_FILE=/run/vuoro/edge-proof/key` (the edge refuses to
  start without it). `VUORO_EDGE_GATEWAY_ASSERTION_AUDIENCE` is new and
  optional. See `docs/architecture/gateway-identity.md`. (agentops#2519, #134)

- vuoro-mcp-edge 0.1.4 (breaking for ledger implementers): the shared
  `IdempotencyLedger` protocol takes `(workspace_id, principal_id, tool, key)`;
  `InMemoryIdempotencyLedger` and the effect intent store use it directly (the
  intent store no longer folds the principal into the workspace argument), and
  one behaviour test covers every ledger. The E2/E3 contract records the claim
  lease owner's decisions (sprintctl 0.9.0 `work.lease.*-v1`); the claim
  toolset stays unserved until every tenant runtime serves it and
  `vuoro:work.claim` is granted. (agentops#2520, #141)

- vuoro-service 0.1.76 / vuoro-mcp-edge 0.1.3: the work adapter is pinned to
  sprintctl 0.8.0 (remote schema 17; its migration runs in each tenant's
  `vuoro-migrate` job on roll-out). The edge serves E2's record bucket
  (`register_run`, `append_evidence`, `write_session_note`; agentops#2466)
  over the durable `SprintctlRecordStore`. They are listed, but not callable
  through the hosted gateway until vuoro-cloud grants `vuoro:evidence.record`
  and adds these tools to `MCP_TOOL_SCOPES` (until then the gateway answers
  403 `insufficient_scope`); a call reaching the edge without `work:evidence`
  answers `authority-required`. E3's propose bucket (`propose_effect`, `get_effect`;
  agentops#2467) lists nothing until a durable intent store exists; its
  trusted-side reconciler, `packages/vuoro-reconciler` 0.1.0, is not part of
  the service image. The shared toolset seam and E2/E3 contract (#129) are
  amended: `RunRegistry` takes the forwarded identity, and idempotency is
  keyed by (workspace, principal, tool, key). The image now installs the
  workspace package `vuoro-evidence` from the repository instead of
  resolving it from an index. (#129, #131, #130, #132)

- vuoro-client 0.1.1: authenticate `GET /api/meta/v1/handshake` and
  `GET /api/catalog/v1` whenever the profile has a credential (hosted
  vuoro.cloud answered 401 to served sprintctl), and send a named
  `User-Agent: vuoro-client/<version>` on every request (Cloudflare refuses
  generic ones). (#125)
- vuoro-service 0.1.75 / vuoro-mcp-edge 0.1.2: `describe_work` for a missing
  item is an ordinary `item-not-found` tool error logged at INFO, no longer a
  "work source failed" warning; real unavailability is unchanged. (#126)
- vuoro-worker: the internal MCP server answers with 2026-07-28
  `resultType: "complete"` (the domain kind moves to `kind`) and
  `cacheScope` public/private. (#127)

- vuoro-service 0.1.74 / vuoro-mcp-edge 0.1.1: MCP results carry
  `resultType: "complete"` and list results `cacheScope: "private"`, as
  revision 2026-07-28 requires. The per-method names before this made Claude
  Code and hosted Routines drop every Vuoro tool.

- Add `vuoro-service mcp-serve` and restore `packages/vuoro-mcp-edge`: the MCP
  protocol server (`list_ready_work`, `describe_work`) over gateway identity
  assertions, reading sprintctl's `work.public.*-v1` contract through the
  runtime shell. Remove the static-bearer `vuoro_service.mcp_surface` module.

- Bootstrap the public repository and independent `vuoro-client` and
  `vuoro-service` package boundaries.
- Add protocol-v1 handshake, ETag catalog, safe JSON Schema registration,
  identity-derived generic invocation, and dynamic operation discovery.
