# Vuoro service

Modular HTTP and process shell that composes immutable, released owner
adapters. Domain state machines and migrations remain in their owner packages.

Service 0.1.123 carries MCP edge 0.1.14 and Sprintctl 0.39.0. Bots and agents can
list, update and comment on tasks; `work:task.update` is given to nobody by
default. No migration from 0.1.122.

Service 0.1.122 carries MCP edge 0.1.13. An MCP client can create a task without
knowing a sprint id, sees the sprint of each work item, and can choose among
several repositories in every tool. No migration and no owner change from 0.1.121.

Service 0.1.121 includes Sprintctl 0.37.0. A Release can require checks by a
principal other than the worker; the authority for that verdict,
`work.outcome.verify`, is given to nobody by default. Settle, withdraw or reject
such work before a rollback. Attempt authorizations expire, 24 hours
after opening at most. Sprintctl refuses a principal that accepts its own effect
proposal or approves its own run, whatever its epoch. Work stays at schema 38.
Upgrade every runtime on the database together, because Sprintctl 0.35.0 ignores
the expiry. The changelog has the steps. It also includes auditctl 0.4.0, which
stores the lines that `auditctl add` writes; earlier services refused them.

Service 0.1.120 includes Sprintctl 0.35.0, auditctl 0.3.1 and vuoro-workspace
0.1.4, and moves Work from schema 35 to 38. The budget variant alone pins
vuoro-budget 0.1.2. Upgrade in this order: pin Sprintctl 0.35.0 in every
runtime that shares the database (it runs on schemas 32 to 38, and 0.34.0
refuses 36 and later); set default privileges for the migration role, so that
the runtime role gets `SELECT`, `INSERT` and `UPDATE` on the new table
`project_dep`; stop writers and back up; migrate with
`sprintctl remote-schema migrate`, with the URL in `SPRINTCTL_URL`; restart every service on the database; then
check with a `work.read.next-work` read, because the compatibility check passes
without the grant. After the migration, rollback means restoring the backup and
the old pin. The changelog has the exact steps, the new refusals and the changed
payloads.

Service 0.1.119 stages the independently selected four-domain budget composition
with the published, attested vuoro-budget 0.1.1 owner wheel. It supports the
explicitly enrolled signed budget dispatch authority and its private preflight
route when the hosted budget variant is selected. The default and Lane adapter
manifests retain their existing owner pins. Work schema 35, accepted Work schemas
32–35, Workspace schema 1 and Budget schema 1 remain current. An existing
three-domain installation needs no Work migration on upgrade. A first budget
installation requires the separate owner migration and runtime role as documented
in [commitment budget composition](../../docs/architecture/commitment-budget.md).

Service 0.1.118 includes vuoro-workspace 0.1.3. Two new reads,
`knowledge.workspace.context-v1` and `knowledge.workspace.affected-v1`, need
`knowledge:read`. Drafts accept an optional `context`, and search hits, item
reads and artifact downloads report `in_force`. Sprintctl 0.34.0, Work schemas
32–35 and Workspace schema 1 are unchanged. Upgrading from 0.1.117 requires no
migration. After rollback, declared context stays stored but is not checked.

Service 0.1.117 includes Sprintctl 0.34.0 and vuoro-workspace 0.1.2. A
dependency on a withdrawn or rejected item no longer counts as resolved, so
open items that depend on one leave ready work and can no longer be claimed,
started or settled by an outcome report. This applies to existing data when the
new image starts. Artifact downloads return the version's relations, and each
relation reports `target_changed`. The catalog revision changes; the operation
set does not. Work schemas 32–35 and Workspace schema 1 remain compatible.
Upgrading from 0.1.110 or later requires no migration.

Service 0.1.116 includes Sprintctl 0.32.0 with operator attention, deferral,
caller-relative procedure progress and exclusive step starts. New clients
must discover the steps read and use progress-v2 for writes. After rollback,
keep progress disabled and reconcile unfinished effects with their owner.
Work schemas 32–35 remain compatible. Upgrading from 0.1.115 requires no
migration.

Service 0.1.115 starts the private operator-request delivery listener with
routers included by FastAPI. The listener checks the three owner POST routes
before binding to loopback. The release includes MCP Edge 0.1.12 and Sprintctl
0.31.4 with Work schemas 32–35. Upgrading from 0.1.114 requires no schema migration.

Service 0.1.114 includes MCP Edge 0.1.12. Clients with multi-repository grants
can select an authorized repository in `register_run`. Cloud deployments
with invocation journal admission need a gateway that accepts this tool
argument. The existing gateway request format remains supported. Sprintctl
0.31.4 serves Work schemas 32–35, and upgrading from 0.1.113 requires no
schema migration.

Service 0.1.113 includes MCP Edge 0.1.11. Clients with multi-repository grants
can select an authorized repository in `read_work_delta`. Sprintctl 0.31.4
still serves Work schemas 32–35, and upgrading from 0.1.112 requires no
schema migration.

Service 0.1.112 pins Sprintctl 0.31.4 to align the operator-request catalog
with the owner’s key validation. It uses the existing Work35 schema and
supports Work32–35.

Service 0.1.111 pins Sprintctl 0.31.2 for bounded hosted snapshot and private-delivery connections. Work35, accepted Work32–35, and the operation catalog remain unchanged; no schema migration is required from 0.1.110.

Service 0.1.110 pins Sprintctl 0.31.1 to preserve typed rejections across
PostgreSQL snapshot contexts. Work35, accepted Work32–35, and the operation
catalog are unchanged; no schema migration is required from 0.1.109.

Service 0.1.109 includes MCP Edge 0.1.10 in the runtime image. MCP clients
can select an authorized repository when creating a task, claiming work,
sending a heartbeat, or reporting an outcome. Work schema 35 remains the
target and upgrades from 0.1.108 require no Work schema migration.

Service 0.1.108 adds browser-administrator work archive export and restore
through Sprintctl 0.31.0. Restore requires work schema 35 and retains source
acceptance receipts as historical data.

Service 0.1.107 pins Sprintctl 0.30.0 and serves retry-safe task creation,
the independent outcome review queue and detail, and exact-report acceptance.
The browser review gateway grants a workspace- and repository-bound reviewer
identity. Task creation has its own authority for API and MCP clients.

Work schema 34 remains current, and schemas 32–34 remain compatible. The
schema target is unchanged from 0.1.106. See the
[Compose setup and recovery guide](../../deploy/compose/README.md) for a
disposable install and the backup, restore, upgrade and rollback procedures.

Service 0.1.106 composes the optional Lane owner and pins the published Sprintctl
0.28.1 artifact and vuoro-workspace
0.1.1. Sprintctl 0.28.1 migrates work schema 29 through 34, declares schemas 32–34 compatible,
and rejects schema 31; moving from the prior schema-31 owner requires the
explicit 31→34 migration. The workspace owner keeps knowledge schema 1. The published owner also exposes an outcome-report
write operation and read-only lease currentness; currentness reports
`authorizes_effect=false` and grants no execution authority. The composition
retains principal continuation receipt assertions and workspace identity reads. A receipt does not prove native session
delivery, source verification or work-to-workspace provenance. Startup checks
compatibility without migrating. Run the released owner's explicit migration
command with a migration role before starting the new composition; the serving
runtime role remains unable to execute DDL. No deployment or field acceptance
is established by this source candidate.

The work composition shares one owner connection across project members. The
hosted composition accounts for repeatable-read sibling snapshots (including
those from private stores) and private-delivery leases in one transient budget:
no more than two admitted transient connections per composed application,
with up to five seconds to acquire a slot. Snapshot capacity exhaustion
returns a retryable owner-unavailable refusal. The ordinary owner connection
and its replacement/recovery are separate from this transient budget. This
is a per-composition, in-process bound, not a database-role connection limit
or a guarantee across independently composed listeners or replicas. Hosted
startup requires the pinned Sprintctl owner to support snapshot admission.
Current private delivery/resolve/receipt handlers use their leased cursor for
all owner operations and do not require a nested snapshot. A future nested
snapshot consumes an additional slot and may time out under contention; it
never bypasses the bound even while the parent lease is held.

Compared with the released 0.1.102 catalog, the 0.28 owner adds
`work.lease.currentness-v1` and the mutating `work.lease.report-outcome-v2`.
The latter requires `work:claim` and an explicit continuation checkpoint;
a stale or expired outcome may be retained as a rejected report without
settlement. The descriptors of `work.run.delegate-v1`,
`work.run.delegation-get-v1` and `work.run.delegation-revoke-v1` add only
the currentness operation to their closed delegation enums. The descriptor of
`work.run.continuation-delta-v1` removes a nested `$schema` declaration and
requires a nonempty `repo_id` in its returned checkpoint: this is a wire-schema
narrowing. In a disposable comparison both released owners refused empty-repo
run registration and accepted the named `global` repository; this is not a
general compatibility proof. The other 144 prior descriptors are unchanged.

Schema 29 preserves existing leases with an unknown settlement basis. An
outcome reported for such a lease is retained as rejected with
`lease-basis-unavailable` and creates no decision. Drain active work before
upgrading and acquire new leases through the current owner after migration.
The upgrade gate exercises actual released service 0.1.97/schema 27 and
service 0.1.99/schema 28 closures, including runtime-role and old-binary refusals.
