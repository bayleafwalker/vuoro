---
doc_id: vuoro-independent-task-storage-2026-12-21
title: Independent task storage experiment
purpose: proposal
lifecycle: proposed
effective: 2026-12-21
subjects: [product-direction]
related: [vuoro-product-direction-2026-10-15, vuoro-agent-substrate-integration-2026-10-30]
---

# Independent task storage experiment

Status: **operator-requested proposal; not an accepted protocol, implemented service,
release, or qualification.** This does not amend the product direction, disposition
register, cloud admission status, catalog, grant, deployment or any accepted work
record. The names and limits below are candidate test choices.

## Question and boundary

Could an externally operated agent obtain durable, portable task state from a
storage provider independent of its model and execution provider, and is that
continuity worth purchasing? A read-only crawler visit is not a request for
storage. The first client is a cooperative research/workflow agent with an
authenticated operator who chooses to allocate a capsule. A site may advertise
the service; neither a page, crawler identity, nor a payment grants write
authority or content-licensing rights.

The portable state is separate from task execution and from settlement. A
storage receipt proves an operation on storage, not that any claimed observation
is true, the client's task is authorized, an effect occurred, or a work item
completed. The storage provider does not choose the objective, assign agents,
execute effects, validate outcomes, fetch source URLs, retain credentials or
grant access to repositories/workspaces.

The [product direction](../direction/2026-10-15-product-direction.md) owns work
identity, evidence, authority and learning contracts, not provider sessions or
arbitrary hosted memory. The experiment is a bounded test of portable
work-state custody in support of those contracts, **not** a fifth contract
domain or a new authoritative work ledger. It does not revive historical
session-capsule/v1 transcripts or session mechanization described in the
[substrate plan](2026-10-30-agent-substrate-integration.md). Existing native
capture, work and predecessor context semantics remain intact.

- Vuoro owns the versioned interchange proposal and contract conformance,
  including an independent local reader/writer.
- An optional isolated hosting service owns allocation, storage access, quota
  and retention receipts, not Sprintctl work, Vuoro Workspace review, or Sovite
  execution. It MUST NOT expose any existing service or administrative API or
  derive internal project grants.
- AgentOps may supply opt-in client examples and experiment evidence. Sites
  remain read-only, advertise the verified service description, and record
  aggregate discovery—not clients' private tasks.
- Actual business decisions, accepted outcomes, authority and external effects
  remain with their current owner. Later adoption of a capsule into a work
  repository is a separate, explicitly authorized data import of selected
  content with newly checked membership and binding.

Provision the identity and storage foundation rather than invent a new system
of record. Compare an ordinary blob/object store plus a manifest and
conditional-write contract against the candidate service; implement only the
additional semantics necessary for the replacement test. Reuse interfaces or
patterns from [vuoro-workspace](../../packages/vuoro-workspace/README.md) where
useful, not its database, review semantics, identities or grants. No new
adapter or production catalog entry follows from this proposal.

## Candidate portable record: vuoro-task-capsule/v1

A logical capsule ID is an independently generated opaque, high-entropy UUID.
It denotes a record, not a credential, URL identity, repository or lease. The
storage instance separately addresses the capsule in its owner-scoped namespace.
A local import preserves the original logical ID and revision history but
creates a fresh storage incarnation and authorization domain. A conflicting
history MUST be rejected or explicitly imported as a separate branch; neither
overwriting an existing capsule nor synchronizing diverged histories is implicit.

Storage records a monotonic revision sequence starting at 0 (unwritten).
A client checkpoint at revision 1+ is UTF-8 JSON, stored as exact accepted bytes.
A minimal example (all content is client-supplied, not independently verified):

~~~json
{
  "schema": "vuoro-task-capsule/v1",
  "objective": "Compare two public technical references for a research note",
  "completion_criteria": ["Identify primary evidence for each finding"],
  "checkpoint": {"next": "Check the second reference"},
  "sources": [
    {
      "uri": "https://example.com/reference",
      "retrieved_at": "2026-12-21T12:00:00Z",
      "sha256": "sha256:<64 lowercase hex characters>"
    }
  ],
  "pending": ["Verify second source"],
  "findings": [],
  "producer": {"harness": "example-client-a"},
  "assertion_scope": "client-reported"
}
~~~

Schema revision is mandatory. Source digests are optional if the bytes were not
available, never fabricated, and describe source bytes rather than the
checkpoint. Unknown schema versions fail closed. Define a finite nesting,
string/list counts, and request-byte limit. Do not fetch any reference URI.
Treat all client text as untrusted data, not executable instructions or
privileged owner findings. Do not store raw sessions, API keys, payment
credentials, or personal/sensitive data in the pilot; use public research
references and synthetic tasks. A terms flag or scanner cannot prove that
arbitrary text contains no secrets; the bounded invitation model, minimization,
isolated storage and deletion path remain essential.

For each committed checkpoint the storage owner records its logical ID,
revision, parent revision and previous content digest, exact checkpoint-byte
length and SHA-256 digest, acceptance time, and storage receipt ID. Concurrent
writes use the conditional head, not a client-supplied timestamp. Chain
verification proves consistency with a known export, not source truth,
completeness of an unobserved tail, or the identity of a producer asserted in
the checkpoint. Authenticated actor identity may be retained separately in a
restricted audit record; public/export provenance is selected by the owner.

Export profile **vuoro-task-capsule-export/v1**: one self-describing JSON
manifest, optionally compressed only in a later reviewed profile, containing
logical ID, schema version, source storage incarnation ID (non-secret), head,
revision sequence, parent pointers, byte lengths, content digests, receipt
references and exact UTF-8 bytes encoded as base64 for each included checkpoint.
It declares coverage and retained history; v1 requires the full retained
revision sequence from revision 1, contiguous through its head, and does not
silently omit revisions. Never export tokens, grants or server-side payment
credentials. The recipient validates schema, size, sequence, parent links,
content digests and head before importing, without contacting the source.
The download may separately publish a SHA-256 of the entire exact export
bytes; this detects changes relative to that known digest, not author identity.
No signing or canonical JSON claim is made by this profile. Verify an export
with a standalone reference client which does not require the hosted API.

## Illustrative HTTP profile

All endpoint names below are proposed, not currently supported routes. Authentication
is independent from HTTP content and payment. Each request requires current
capsule-specific authorization; discovery is read-only and public.

| Method and route | Scope and behavior |
| --- | --- |
| POST /v1/capsules | Authenticated invitation/allocation role; explicit offer ID and acknowledgement; creates revision 0 with quota and expiry fixed by offer. |
| GET /v1/capsules/{id} | capsule:read; returns metadata, current head, quota usage and expiry, not grants; returns opaque strong ETag. |
| GET /v1/capsules/{id}/checkpoint | capsule:read; returns exact head checkpoint bytes, matching ETag and content digest; absent at revision 0. |
| PUT /v1/capsules/{id}/checkpoint | capsule:write, required If-Match, Idempotency-Key; bounded JSON bytes; atomically appends exactly one revision and returns new ETag and receipt. |
| GET /v1/capsules/{id}/export | capsule:export; snapshot of one authorized live revision, complete export per profile. |
| POST /v1/capsules/{id}/grants | capsule owner plus current grant-admin scope; names authenticated successor, explicit read/write/export scope and bounded expiry; records a grant handle, not a bearer token in the response. |
| DELETE /v1/capsules/{id}/grants/{grant} | Owner grant-admin scope; immediately invalidates that grant and bumps its authority generation. |
| DELETE /v1/capsules/{id} | Owner delete scope; closes all further reads/writes/exports and begins content deletion; returns deletion receipt, not content. |

The hosting admission mechanism issues a fresh short-lived, audience-bound
credential for an authenticated subject under a current grant. No write scope
is implicit in read, export, offer acceptance, task identity, discovering the
site, or having an old checkpoint. Credential material is never part of a
checkpoint, receipt, export or query-string parameter. This proposal selects
no new identity provider. The API, OpenAPI/JSON schemas and actual offer
manifest must be versioned and pinned at qualification; a marketing document
does not participate in authentication.

Mutation transactions check current principal, resource owner, storage
incarnation, grant generation, scope, expiry and resource head. Revocation,
expiry, deletion and commits have an explicit serialization order at the
resource owner; in-flight work cannot commit after a revocation that wins that
order. Reads and exports authorize the selected live snapshot before serving.
Any cache is private/no-store so revoked material cannot be obtained from a
service cache. Previously exported copies cannot actually be revoked; state
this to the owner.

Use RFC 9110 conditional requests: an absent write precondition is 428;
a mismatching strong ETag is 412 with no mutation. ETag is opaque and binds
the resource incarnation and revision, so importing bytes does not revive an
old writer's precondition. Bound mutation idempotency records by principal,
operation/resource and key; bind the exact normalized operation and payload
bytes (including If-Match) to the key. After fresh authentication,
authorization, and live-resource checks, exact retry replays the prior
receipt without another commit, even if the successful write advanced the
head. Reuse with different input is 409. Never replay a revoked grant's
response or a deleted resource's content. Persist idempotency/receipt records
atomically with the operation; duplicate requests cannot allocate a second
capsule or debit a second unit of capacity.

Missing/invalid authentication is 401; cross-tenant resource lookups use an
indistinguishable not-found response and disclose no metadata; an authenticated
subject that legitimately knows the object but lacks scope receives 403 under
a documented non-leaking policy. Over-limit requests return 413 or 429,
depending on whether byte, allocation, or rate limit was exceeded; offer
capacity exhaustion cannot fall through to a billable action. Expired and
deleted objects return 404, or 410 only for a currently authorized owner who
may see their non-content tombstone. No concurrent retries bypass these
guards.

## Retention and containment

Initial free pilot: invitation only, 64 KiB maximum cumulative retained
checkpoint bytes, 24-hour retention from committed allocation, max 16
revisions, max 32 KiB request body. Set an additional hard cap on number of
capsules per owner and globally, grant count, metadata/idempotency bytes,
requests/sec and export egress. Test these limits at concurrency and set
global ceilings before admitting clients. Inability to enforce a limit is
failure, not warning/soft overage. No automatic renewals. Whole-retention
quota counts prior retained revisions, not just the head. No cross-tenant
deduplication or existence oracle.

A later offer may test 256 KiB for 7 days for EUR 0.01 equivalent, with
prepaid or batched settlement, not per-request card charges. These are
illustrative parameters only. Charge only for an explicitly accepted,
committed allocation/renewal, with separately reconcilable storage and
payment receipts, reserved-credit release on failed commit, and replay
resistance/reconciliation across interrupted transactions. Payment is neither
identity nor a grant, and grants cannot increase spend unless allocation
authority independently admits it. Seller costs and actual demand must be
measured; an offer is not an entitlement to operate a service or proof of a
business. No monetary transactions in the initial technical test.

At expiration or owner deletion close reads, writes, grants and exports
immediately. A content-pruning job follows documented retention and backup
expiry bounds. State those bounds and verify them before publishing any
offer or availability promise. Retain only the minimum non-content receipt,
quota/reconciliation and tombstone state under a separate documented
retention policy. The tombstone/revocation authority must be independent of
the restored task snapshot; a rollback may not resurrect deleted content,
expired or revoked authority, or a paid/committed capacity allocation.
Restore fails closed unless current revocation epochs/tombstones and
allocation ledger can be reconciled, then prune before admitting reads.
Disclose backup purge horizons; a promise of immediate erasure from
historical backups is not made.

Run hostile-client tests against a separately deployed storage service with
a different audience, namespace, credentials and database/roles, preferably
a different failure domain before public writes. No paths to existing MCP
workspaces, internal services, operator control, workers, dispatch queues or
protected horizon. Explicit ingress only; default-deny egress, no outbound
URL resolution/fetch, no executing or rendering active payloads, bounded
parsing and no payloads/auth headers in logs. Deny an existing internal
credential on the public store and the public credential at all internal
surfaces. Startup must not automatically migrate; migration credentials
cannot serve requests. A read-only/off switch closes new allocations and
writes, retains explicitly eligible exports during grace, and removes
discovery. A kill switch does not imply data deletion; run the documented
retirement/purge path.

## Falsifiable acceptance and delivery

The cross-repository work belongs in the AgentOps project backlog, not
duplicated in each owner's tracker. Candidate slices, to be admitted through
the ordinary project work authority:

| Slice | Owner / dependency | Evidence required to advance |
| --- | --- | --- |
| TC-01 — freeze contract | Vuoro; none | Agree schema, limits, HTTP profile, error and version semantics, owner boundaries; schema, precise export examples and negative test vectors committed as versioned artifacts, not deployed-catalog claims. |
| TC-02 — independent reader | Vuoro and two client harnesses; TC-01 | Reference local writer/export/import and standalone reader. Validate full history, bytes and digest; restart, corrupt digest/sequence, unsupported schema, divergent import, stale storage incarnation. A second implementation, not a renamed wrapper, can import without contacting the origin. Compare generic object store + manifest baseline. |
| TC-03 — isolated service | Hosted storage operator; TC-01/02 | Owner-scoped admission and separate store, migrations/runtime roles, quota/retention, atomic retry/CAS and grants, no outbound effect/fetch path. No new existing workspace scopes or internal route exposure. Exercise destructive test matrix and restore in isolated acceptance lab; no ordinary production changes merely because code exists. |
| TC-04 — replacement proof | AgentOps + authorized operator; TC-02/03 | Provider/harness A creates a task and commits checkpoint, then terminate it and revoke its grant. Unrelated provider/harness B gets freshly authorized scope, reads the exact committed revision, continues and exports. A's stale writer fails. Verify B's state at independent store via local restore; no original provider/harness/session/credential required. Keep objective/acceptance labels client assertions, not storage-certified results. |
| TC-05 — verified discovery | Site owner; TC-03/04 and explicit admission approval | Only after release qualification, deploy GET-only service description + human experiment note, optional HTTP Link relation (RFC 8631 service-desc), no automatic storage writes, content training-policy change, account creation on site or fake endpoint. Validate availability, version, terms, privacy, removal/grace. |
| TC-06 — voluntary economics | Service operator; TC-05 | Limited real test with consent and offer caps, payment optional and gated on verified settlement. Measure eligible discovery→voluntary allocation→checkpoint→resume→repeat/paid retention; report denominators, capacity, abuse/refusals and operating burden. Zero paid demand is a valid negative result. Do not count ordinary crawler hits as agents or customers. |

TC-03/04 conformance matrix, in addition to the portable schema cases:

1. Successful create/append and identical retry (including after a lost
   response and advanced head) produce one resource/revision/receipt; key
   collision with changed input fails unchanged; use concurrent creates and
   writes from multiple independent clients.
2. Missing If-Match and two writes at the same head: one valid write commits,
   the stale one fails; no last-writer-wins and no unrecorded revision.
3. Wrong tenant, resource, audience, role, expired grant, revoked instance,
   leaked ID and export-as-credential are denied; owner gives B a fresh grant;
   revoke racing with commit or reads demonstrates the documented order.
4. Every byte/revision/allocation/rate limit is enforced under concurrency,
   pathological JSON is rejected, a URL claim or markup cannot trigger fetch,
   DNS, execution, or privileged rendering. Logs and errors leak no content,
   tokens, foreign resource existence or payment secrets.
5. Owner deletion/expiry invalidates credentials; restore a prior backup
   containing the old bytes and grant, reconcile against current deletion/
   revocation state, demonstrate no resurrected reads/writes, then prune.
   Recover a live valid capsule from a tested backup, without restoring stale
   authority. Verify the advertised retention and restore limits.
6. If an economic adapter is ever enabled, kill the client/service between
   payment authorization, allocation and receipt; retry settles at most
   once and accounts for failed allocations/credits. Fake receipts and
   untrusted callbacks cannot create capacity, scope or storage records.
7. Disable the service gate, discovery and new admission; exercise export
   grace/read-only and retirement without affecting internal Vuoro.

Qualification has explicit boundaries: local contract proof, separate hosting
isolation/recovery proof, cross-harness proof, and a real voluntary demand
observation. Each is a separate result and none can be inferred from another.
No promotion or public write invitation before the owning operator verifies
isolation, restore, deletion and bounded cost. Record the exact source
revisions, artifact digests, harness identities, observed result and test
denominator; failures remain evidence. Revisit the proposal after a bounded
cohort and sunset if continuity provides no additional value over
generic storage plus the same portable manifest.

## References

- [HTTP conditional requests, RFC 9110 section 13](https://www.rfc-editor.org/rfc/rfc9110.html#section-13).
- [HTTP 428, RFC 6585 section 3](https://www.rfc-editor.org/rfc/rfc6585.html#section-3).
- [Link relation types for web services, RFC 8631](https://www.rfc-editor.org/rfc/rfc8631.html).
