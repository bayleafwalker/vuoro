# Durable operator request lifecycle v1

Status: OA-01/OA-04 source contract, reconciled 29 October 2026. Sprintctl's
schema-28 owner implements durable request records and lifecycle operations;
Vuoro supplies thin client calls and schema-28 composition conformance tests.
AgentOps supplies local CLI/stdio MCP publication, an offline publish outbox
and a read-only continuation-ready fallback. Source-observed completion,
per-dependant delivery acknowledgements, native wake/resume and the human pilot
remain open. Environment adoption is established separately by actual owner
readback. This contract grants no effect authority. Wire models are in
`contracts/operator-requests/main.tsp`.

## Ownership

Vuoro owns this versioned public contract and its provider-neutral conformance
requirements. Sprintctl owns the durable request records and revision
transactions, stored in tables separate from work items, work decisions, and
the v1 agent inbox. Vuoro composes a pinned Sprintctl owner API. AgentOps and
native runtimes publish requests through that contract. Cloud may project the
same owner records, but does not keep request lifecycle state of its own.

This matches Vuoro's existing agent directory/inbox provider boundary while
respecting Sprintctl's ownership of repository-scoped work identity. Request
state does not change work status, operation acceptance, or protected-effect
authority. Dependants point to existing work items and source sessions; they
do not create a second work ledger.

## Packet

`operator-request/v1` has one of four typed kinds: `perform`, `authorize`,
`decide`, or `provide-information`. A packet carries the desired outcome,
reason, exact host/directory/identity/target, secure input acquisition paths,
a complete versioned procedure, and the checked blocker with source revisions
and its freshness bound. It contains no actor, workspace, repository,
authority, token, credential, or transcript fields. The authenticated owner
supplies principal, workspace, and repository metadata. Instruction text is
untrusted content and grants no authority.

Secrets must be acquired through the named secure path and must not be copied
into the packet. Procedure links or commands must be self-contained enough to
execute without reopening a chat. Raw session logs are not an input to this
contract.

## Lifecycle

Every request has a stable `req_<ULID>` identifier and an integer revision.
Writes use an idempotency key and revision compare-and-swap. Publishing the
same request twice replays the first result; a reused key with different
arguments conflicts. A stale revision conflicts. Packet updates advance the
material revision and return the request to `open`; they never reuse an old
operator acceptance. Attaching or withdrawing one dependant advances the
request revision without changing the packet. Withdrawing one dependant leaves
the other dependants active. A source withdrawal is separate from a work item
status change.

Dead or silent sessions do not resolve a request. Freshness is computed from
the checked blocker timestamp and `fresh_until`; an elapsed bound marks the
packet `needs-refresh`, without claiming that the underlying need disappeared.
Missing or inaccessible source evidence is `unknown`. Only explicit
owner-observed completion or a separately labeled human attestation can
resolve a request. A `reported-performed` state is not verified completion.

The owner implements publication, lookup/list, revision, dependant attachment
and withdrawal, procedure progress, performed/partial/uncertain reports,
separately labeled human attestation, decline and supersession. Material
procedure updates to a live request return it to `open` and invalidate its
earlier report as a basis for attestation; terminal requests stay terminal.
Source-observed verification, resolution delivery and native wake remain
separate OA-04 work. Consumers must present unsupported continuation modes
explicitly. AgentOps' continuation-ready packet reads the owner resolution
event and current work links; it neither wakes a runtime nor acknowledges
delivery or authorizes a protected effect.

`work.request.continuation-v1` supplies that metadata-only successor packet in
one owner read. A schema29-capable owner may advertise this operation; the
schema number alone does not prove the operation is available. The request,
exact human-attestation event and active dependant work revisions share one
read-only repeatable-read snapshot. Expired blocker freshness or changed work
produces `needs-refresh`. Unresolved reports and unsupported completion bases
are refused. A consumer must report an unavailable capability instead of
assembling a claimed current packet from separate request and event reads.
Separate calls can observe later work changes, so this read does not authorize
the successor's effects. Release and environment adoption are separate gates.

The schema-30 owner candidate adds `work.request.continuation-receipt-v1`.
Client 0.1.7 forwards the request ID, exact resolution-event revision, work ID,
expected work-status revision and idempotency key. Only the authenticated
request publisher with `work:write` may record receipt. The owner derives the
active session routing metadata; the caller supplies no session identity.
The receipt lives in its own append-only relation and leaves v1 request and
resolution revisions unchanged. Same-key replay is a historical receipt,
not evidence that work remains current; a new key rechecks freshness and work.
Work revisions here are the owner's status-derived tokens. Returning to an
earlier status recreates its token, and description edits do not change it;
matching a token does not prove an unchanged work history or material content.
This is a principal's assertion of receipt, not independent observation that
the principal read the packet. It does not establish native-session
consumption, effect execution, source-observed completion or wake. Those OA-04
boundaries and the human pilot remain open. Deployment needs the explicit
schema-29 to schema-30 migration and a composition advertising the operation.

## Access and storage

Reads require the existing `work:read` grant; request publication and
maintenance require the existing `work:evidence` grant. No default grant is
expanded. Human attestation and decline require the separate existing
`work:approve` entitlement; it grants no protected-effect authority. All reads are scoped by the
authenticated workspace and repository. Outages are errors, never an empty
request list.

The Sprintctl migration is deployment-only. Runtime startup remains read-only
and rejects an owner that lacks the exact schema capability. The request
tables have no foreign-key cascade from a work item, so archival of source
work cannot erase the request history.

## Optional attention operations

The Sprintctl owner advertises attention separately from the original request
snapshot. Clients check the catalog before use. An absent capability leaves
deferral unknown. Read the request normally and keep it visible.

* `work.request.attention-v1` uses `work:read` and the request ID. Join the
  result only at the same request ID and revision. The review classification
  is one of `review`, `deferred`, `needs-refresh` or `closed`.
* `work.request.defer-v1` uses `work:evidence` and a UTC deadline or a
  change trigger naming a source and its observed revision from the current
  blocker. `work.request.defer-clear-v1` uses the same scope without a trigger.
  Both require the expected request revision and a distinct idempotency key.
  A lost reply can be retried with that exact key and payload. After a conflict
  reread the request before deciding whether to defer again.

Deferral controls attention only. It never grants authority or records completion.
The owner evaluates time and material changes on read. Stale work and expired
instructions require revalidation even during deferral. No scheduler or client
clock has to write a transition for a deadline to take effect. Older releases
can still read the original snapshot. They cannot infer attention state from it.

## Optional procedure step read

An owner advertising `work.request.steps-v1` accepts a `request_id` under
`work:read`. The client method `get_operator_request_steps` returns the
owner's request and material revisions, readiness and ordered steps. Each
step includes its ID, progress status, latest event revision (null before
any progress), and ownership relative to the authenticated principal
(`none`, `self`, `other` or `conflict`). The read exposes no operator
identifiers and acquires no ownership.

Join only to the same repository, workspace, principal, request and request revision.
Refresh the request on a mismatch. A missing capability leaves ownership
unknown. Do not infer an unstarted procedure from partial event pages.
The owner reports stale work as `needs-refresh` and distinguishes `open`,
`reported` and `closed` requests. A conflict or uncertain outcome requires
reconciliation before repeating an action. No result authorizes execution.

New progress submissions through `record_operator_request_progress` require
`work.request.progress-v2` with `work:evidence`. The inputs and acknowledgement
match v1. Older owners can accept v1 without enforcing exclusive starts, so
the client never retries against v1. Discover both operations before starting
a procedure. Match the same authenticated principal when refreshing ownership.
After response loss, reuse the exact key and arguments, then reread progress
and reconcile the target. An acknowledgement can be a historical replay.
