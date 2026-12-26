---
doc_id: vuoro-commitment-budget
title: Shared commitment budget, reservations and residual exposure
purpose: explanation
lifecycle: draft
effective: 2026-12-23
subjects: [estate-enablement]
related: [vuoro-accepted-outcome-learning]
---

# Commitment budget

`packages/vuoro-budget` implements the budget rule in the
[product direction](../direction/2026-10-15-product-direction.md#authority-delegation-and-review-boundaries):
concurrent attempts draw on one budget, Vuoro reserves against it and accounts
reported spend, and unreported cost is unknown. The controls each provider
offers are listed in [spend controls](../operations/spend-controls.md).

The default service does not serve it. The optional
[budget composition](#composing-it-into-the-service) does, as the `budget.*-v1`
operations. No attempt is required to use a budget, and nothing here stops a
provider.

## The budget

A commitment is one sprintctl work item in one workspace. It has at most one
budget per currency, so a second attempt cannot open a budget of its own. A
commitment with budgets in two currencies can spend both.

The repository identifier must be the canonical one, in one spelling: lowercase
letters, digits and `. _ : / -`. Other spellings are refused. The store cannot
know that a name and a UUID mean the same repository, so the composing service
must resolve that first.

Amounts are exact Decimals. Currencies are never converted.

An attempt reserves an amount before it starts. The transaction locks the
budget row, reads what is already committed and then grants or refuses. Two
requests at the same moment are answered in turn, from any process or host.

`available` is the limit minus everything committed. A reservation larger than
`available` is refused.

## What a reservation commits

| Situation | Committed |
| --- | --- |
| Held, not dispatched | The reserved amount |
| Cancelled or expired before dispatch, no cost report | Nothing |
| Dispatched or finished, no final bill | The largest of the reserved amount, bills so far and estimates |
| Finished, final bill in the budget currency | The billed amount, also when it exceeds the reservation |
| Any report of unknown cost or in another currency, or an estimate or bill that is not final | Treated as no final bill, also beside another report that is final |
| A report arrives for a hold that was cancelled or expired | The hold comes back until the bill is final |

A missing bill therefore stays unknown for as long as it is missing, and its
hold stays with it. Nothing times it out. If a bill never comes, someone has to
record a final amount with evidence, or raise the limit.

Spend that no reservation covers is recorded without a reservation and charged
in full. If its cost is unknown, new reservations are refused until it is
resolved, because no hold stands in for it. If its cost is an estimate or a
partial bill, `admission` is `open-bills-missing` and
`unsettled_unreserved_reports` counts it: new reservations are granted, but
`available` may be too high. `known_totals` is what has been billed so far, not
the final cost, while any report or reservation is unsettled.

If a reservation turns out to cover such a report, record its final bill as a
higher revision that names the reservation. Until then the report and the hold
both count. An estimate, a partial bill, an unknown cost or a bill in another
currency cannot be linked, because the hold would then stand in for a cost it
was not sized for. A linked bill cannot be revised to one of these either. If
the provider reopens it, record a new report on the same reservation: the hold
comes back until that one is final.

A report of unknown cost recorded directly against a reservation does not block
new ones: the hold stands in for it, however small the hold is. Recording such
spend against a tiny or cancelled hold therefore understates the risk. Record it
without a reservation when the hold was not meant to cover it.
A report cannot be moved from one reservation to another or cut loose again.

A provider report is identified by provider and report reference. The same
report again changes nothing. A correction is a higher revision, and the
highest revision counts in whatever order they arrive. A reservation settles
only when every report on it is final. To settle one that has an estimate,
record the bill as a higher revision of that same report. If the bill has a
reference of its own, also revise the estimate to a final amount of zero.

## Expiry and retries

A hold has a deadline, 15 minutes by default. If the work was not dispatched by
then, the hold lapses and cannot be used. `mark_dispatched` must be called
before the provider is contacted; after it, the hold never lapses by time.

Every change takes an idempotency key. A retry returns the first answer with
`replayed: true`. A replayed `mark_dispatched` means the provider may already
have been contacted, so check before sending again. Refusals are not
remembered.

## Cancellation

`cancel` records the request and says what follows. It does not contact the
provider.

| When | Work in flight | The hold |
| --- | --- | --- |
| Before dispatch | No | Returned |
| In flight | Possible, until the provider reports the end | Kept until the end is recorded and the final bill has arrived |
| After the provider finished | No; the cancellation stopped nothing | Kept until the final bill |

## Residual exposure

`status` reports what the budget does not control:

- `unbilled_holds`: reserved money with no bill yet.
- `beyond_reservation`: possible spend above the reservation. Without an
  enforced cap on the attempt this is unknown. With one, it depends on how the
  cap overshoots. Where the inventory says only by time, it is the enforcement
  delay times the declared maximum spend rate; if either is missing it is
  unknown. Where requests already admitted can finish past the cap, or the
  overshoot is not documented, it is unknown whatever delay is given. Both
  packaged caps are of those kinds, so today it is never a number.
- `overdue_bills`: finished work whose bill is later than the route's
  documented reporting delay. Where that delay is unknown, so is lateness.

The known part of `beyond_reservation` is reported and not reserved. A caller
who wants it inside the budget reserves a larger amount.

## Hard caps

Only a control of type `enforced_cap` is worded as a hard cap. An alert, a
quota and an unknown control have their own words, produced in one function. The
inventory loader refuses a cap unless evidence about that same control shows
enforcement: evidence for a monthly limit does not support a cap on an attempt.
The database refuses an enforced limit on any other control type.

An attempt counts as capped when the route has a known per-attempt cap and the
caller names the limit it set and the record showing that. The store does not
check the provider. A cap must not exceed the reservation.

A monthly provider limit is not a cap on an attempt.

## Composing it into the service

The owner adapter source is in `packages/vuoro-budget/src/vuoro_budget/vuoro_adapter.py`.
It declares the versioned `budget.*-v1` operations and four authorities:
`budget:limit-set`, `budget:cost-report`, `budget:reserve`, and `budget:read`.
The service can compose this catalog only when an immutable composition manifest
selects the released `vuoro-budget` adapter and exact companion dependency locks.
The canonical `adapter-pins.json` remains the three-domain default. The separate
`packages/vuoro-service/composition/budget-adapter-pins.json` variant adds exactly
one released owner lock and descriptor to that same closure. It pins the
published [vuoro-budget 0.1.2 wheel](https://github.com/bayleafwalker/vuoro/releases/tag/vuoro-budget-v0.1.2),
source commit `39f48a132f528ca4c5d848b982661da5dd252d56`, and SHA-256
`0a3ad84aec3a1c39ea73646e074ea6159ff835abd9053ff4a85da3b14bcc72ef`.
The release asset digest matches the downloaded wheel and its verified
repository attestation, bound to the release tag, exact source revision and canonical package-publish workflow. Runtime environment settings cannot add the domain. `packages/vuoro-budget/contracts` defines its generated owner
operation schema and CI plus wheel release checks compile it with the pinned
contract toolchain. The schema includes owner rejection statuses 403, 404, 409,
and 422. Generic service invocation decoding and input validation may return 400;
that transport failure is separate from the budget owner's operation response.
The contract represents positive PostgreSQL `BIGINT` work item IDs as canonical
decimal strings so JavaScript clients retain exact values. `BudgetApplication`
converts the string to a Python integer only at the owner boundary.

The adapter requires an injected `OwnerResolver`. `SprintctlOwnerResolver`
uses the owner application's `work.read.item`,
`work.run.invocation-receipt-get-v1`, and `work.lease.read-v1` APIs. It passes
the authenticated invocation context to Sprintctl, checks the receipt's
principal, workspace, client, grant, epoch, invocation, attempt, and selected
run, then checks the exact item/run/principal/workspace lease association.
Reserve and pre-dispatch require a current non-stale active lease. End and cost
reports require the historical owner association and do not regain effect
authority. A caller-supplied run or attempt is only a selector; the receipt and
the budget reservation's immutable run/attempt binding are the proof. A missing
resolver fails closed.

Contract 1.1.0 adds `budget.reservation.operation-receipt-v1` as a read-only
owner observation under `budget:read` and the current Sprintctl lease proof.
It accepts the original direct idempotency key, operation (`reserve` or
`mark-dispatched`), budget, repository, decimal-string work item, run and
attempt. The exact reservation ID is required for a dispatch mark and may be
specified for a reserve receipt. A confirmed receipt reports the reservation
ID, operation, effective current phase and whether cancellation was requested.
The receipt verifies committed journal results and their immutable reservation
binding in one read-only database snapshot. It does not create, renew, mark or
release a hold. Missing and mismatched receipts both return 404, leaving the
original effect unknown rather than positively refused.

Only canonical direct keys matching the store's 8–128 character grammar,
excluding its reserved `vk1:` hash namespace, are eligible for exact lookup.
Existing write compatibility continues to hash other envelope keys into that
namespace, where the stored key alone cannot distinguish an explicit alias.
The receipt is an observation of the original committed operation, so a mark
remains confirmed after finish or cancellation. A coordinator advancing work
requires a held, noncancelled reserve or a dispatched, noncancelled mark and
must still recheck current owner authority before provider entry.

The budget package accepts injected operation-definition and rejection
factories from the service composition root, preserving the acyclic owner
dependency graph. Its wheel publication has a PostgreSQL release gate and
validates the selected immutable artifact. Service source qualification uses a
synthetic source-only descriptor that cannot pass installed-wheel attestation
and is never written to a deployable manifest. The service injects its real
`OperationDefinition` and `OperationRejectedError`, connects with
`VUORO_BUDGET_RUNTIME_DSN`, requires `VUORO_BUDGET_RUNTIME_ROLE`, and requires
`VUORO_BUDGET_SCHEMA` (normally `commitment`). Compatibility is a read-only
owner check for `vuoro-budget/v1` and `commitment-budget-schema/v1`; an
unavailable or mismatched schema/role prevents startup.
Invocations need the matching budget authority plus `work:read` for the
owner-scoped item, receipt and lease observations.

For deployment after the released wheel is available:

1. Run `VUORO_BUDGET_DSN="$VUORO_BUDGET_MIGRATION_DSN" vuoro-budget migrate` using a
   dedicated migration login with database `CONNECT` and `CREATE`, plus schema
   ownership/DDL rights for `commitment`. This command is the only budget path
   that runs DDL.
2. With the migration role, apply the exact SQL printed by
   `vuoro-budget runtime-grants --role vuoro_budget_runtime --schema commitment`
   for a separate, non-owner runtime login, and grant that login `CONNECT` on
   the budget database. The runtime login needs schema `USAGE` and the
   table/sequence privileges emitted by that command. It must not inherit the
   migration role or own the schema/tables.
3. Set `VUORO_BUDGET_RUNTIME_DSN`, `VUORO_BUDGET_RUNTIME_ROLE`, and
   `VUORO_BUDGET_SCHEMA=commitment` for the service, then roll the service.
   Startup checks budget API/schema and configured runtime role; it never
   migrates.
4. Build the explicitly selected budget composition using the existing
   composition-file build argument, with the verified released owner wheel.
   This produces a separate candidate image. Preserve the canonical
   three-domain composition and normal release path.

   ```sh
   docker build --build-arg VUORO_COMPOSITION_FILE=packages/vuoro-service/composition/budget-adapter-pins.json \
     -t vuoro-service:budget-candidate .
   ```

   The supported local equivalent installs the exact image requirements and
   local service/evidence/edge source, then fetches, verifies, installs and
   attests the six release pins using the same scripts as the Dockerfile.

   ```sh
   # Run inside a fresh isolated Python 3.12 environment, from the repository root.
   python -m pip install --require-hashes --no-deps -r deploy/image/requirements.txt
   python -m pip install --no-deps ./packages/vuoro-service ./packages/vuoro-evidence ./packages/vuoro-mcp-edge
   python scripts/fetch_pinned_adapters.py packages/vuoro-service/composition/budget-adapter-pins.json /private/fixture/wheels
   python scripts/install_pinned_adapters.py packages/vuoro-service/composition/budget-adapter-pins.json /private/fixture/wheels
   python -m pip check
   python scripts/attest_installed_composition.py packages/vuoro-service/composition/budget-adapter-pins.json /private/fixture/wheels /private/fixture/installed-composition.json
   ```

   Configure the selected manifest, wheel directory and installed attestation
   in `VUORO_COMPOSITION_MANIFEST`, `VUORO_ADAPTER_WHEEL_DIR` and
   `VUORO_INSTALLED_COMPOSITION_PATH` alongside the existing Work, Audit and
   Knowledge configuration. Qualify against a fresh PostgreSQL 16 fixture
   using all four owners' explicit migration entrypoints, separate runtime
   logins and actual Work owner registration/lease state. Before publishing
   a budget-enabled service release, assign a new service version and add its
   tenant runtime schema map row for the unchanged pinned Sprintctl work
   schema. That map tracks Work schema compatibility; the budget startup
   separately checks its API, schema and non-DDL runtime role.
5. Enroll the actual dispatching component under a current, independently
   verified run/attempt/lease capability with the exact budget, work item,
   provider route and owner grant. It may reserve before starting an attempt
   and mark dispatched before contacting the provider. The budget limits
   callers that use that path; enrollment and recipient qualification still
   govern protected provider entry.

## Dispatch authority enrollment

The existing gateway assertion verifier validates a signed invocation/attempt
pair, authenticated principal, epoch, workspace, repository, OAuth client and
grant, and request-bound replay protection. The owner adapter independently
checks the actual Sprintctl run-invocation receipt and current associated
lease before reserve, mark and receipt. Plain static identity files cannot
supply that verified correlation. The existing released run-delegation
authority only exposes its bounded Work operations.

A dispatch-only capability requires its gateway or owner credential issuer
to explicitly enroll the exact budget ID, repository, work item, run,
attempt, invocation, current lease ID and generation, and immutable principal,
workspace, client and grant binding. Restrict its operation set to reserve,
mark-dispatched and operation-receipt, with independently verified owner
currentness and request integrity. Generic `budget:read` also authorizes
commitment status and generic `budget:reserve` also covers finish/cancel;
granting those authorities alone would exceed a dispatch-only credential.
Limit changes and cost reporting remain separately enrolled owner duties.
The published 0.1.0 owner composition does not enroll any such credentials or widen
the existing gateway, static or delegated authority vocabularies.

## Independent local qualification

The six actual pinned wheels were installed and attested using the supported
local path above. The default five-wheel composition was independently
attested before adding the optional owner. The default manifest later
started with the optional wheel installed and budget runtime variables
present and still served only three domains and 164 operations. The selected installed factory
started against fresh PostgreSQL 16 with explicit owner migrations Work 35,
Audit 3, Knowledge 1 and CommitmentBudget 1 and distinct non-DDL runtime
roles. A mismatched configured budget runtime role refused startup. The
actual four-domain handshake was compatible, with a 173-operation catalog
including all nine budget operations. Actual Sprintctl 0.34.0 created a
correlated work run and current lease. A local static bearer could create
and inspect its owner budget but reserve was refused.

The actual signed-gateway verifier was independently exercised against the
same composed registry using synthetic issuer keys and correlated owner
state. Reserve, mark and receipt succeeded; wrong attempt, wrong grant and
closed current lease were refused. Signed generic read/reserve authorities
could read commitment status while limit change and cost report were
refused, demonstrating the need for the separate narrow issuance and
operation-enrollment contract described above. The fixture used the actual
released owner and service registry, local ASGI HTTP requests and a private
disposable PostgreSQL socket. It did not qualify an external gateway issuer,
network/TLS, deployed credential enrollment or an image publication. All
fixture databases were stopped and removed.

## Dedicated budget dispatch identity

The optional dispatch composition introduces the reserved `budget:dispatch`
authority for three exact catalog operations:

- `budget.reservation.reserve-v1`
- `budget.reservation.mark-dispatched-v1`
- `budget.reservation.operation-receipt-v1`

This is a distinct gateway-signed identity type. Its closed
`budget-dispatch-scope/v1` document contains `enrollment_id`, `principal_id`,
`workspace_id`, canonical `repo_id`, decimal-string `work_item_id`, `run_id`,
`attempt_id`, `invocation_id`, `client_id`, `grant_id`, `lease_id`, positive
`lease_generation` and `budget_id`. The signed `budget-dispatch-assertion/v1`
claim includes that exact scope, a fresh nonce, exact operation,
`phase` (`check` or `dispatch` for catalog effects), and SHA-256 of the precise invocation body.
The ordinary gateway issuer, subject epoch, workspace, audience, request
correlation, signature and replay rules still apply. The generic service
shell never grants `budget:read`, `budget:reserve`, or general work authority
through this identity. Legacy explicitly entrusted budget authorities retain
their operation contracts.

An owner-managed, atomically replaced, read-only enrollment file is explicitly
selected by `VUORO_BUDGET_DISPATCH_ENROLLMENTS_FILE` only in the hosted gateway
composition with a released budget-owner pin that supports this protocol. Its
closed `budget-dispatch-enrollments/v1` document contains an `enrollments`
array, each row containing the exact `scope`, Boolean `active`, and Unix
seconds `expires_at`. The owner rereads it on every preflight and operation;
removal, deactivation, expiration, malformed file or missing scope refuses.
No external caller creates or modifies enrollment through this endpoint. The
owner must establish the exact scope from its approved work and budget
records before supplying the file. The file is the explicit entitlement;
OAuth membership and a caller-provided selector alone cannot establish one.
This initial composition has no automatic enrollment writer.

The service shell installs the closed scope verifier from the version-checked
optional owner adapter only when the hosted budget dispatch composition is
explicitly enabled. Both a selected owner contract and that explicit verifier
are required for the reserved identity. The independently deployed protocol
edge, default three-domain shell and released non-dispatch budget owner remain
outside this enablement. The owner adapter also evaluates the exact scope at
each authorization and effect boundary.

The private `/internal/budget-dispatch/v1/authorize` route accepts only a
fresh direct signed check assertion and the identical invocation envelope
that the gateway intends to forward. It reads the explicit enrollment, work
item, actual correlated run receipt and current active non-stale lease under
the owner APIs, including the exact lease ID and generation. The fixed internal
receipt reader carries only the read capability required by Sprintctl for
those owner reads; the external dispatcher never receives it. It then
checks the actual budget commitment and, for an existing reservation, the
immutable reservation's budget, item, run and attempt. The closed response
binds the scope digest, request ID, body digest, operation, nonce and short
validity. A failed or absent preflight is not entitlement. The gateway may
send one exact dispatch assertion only after a successful current owner read.
The budget adapter repeats owner/enrollment checks on every operation,
including after the gateway preflight. Existing `operation-receipt` journal
absence continues to be ambiguous and never authorizes or confirms an effect.

This is an application-invariant boundary: the budget transaction remains its
own owner commit. The Sprintctl lease observation and budget transaction are
separate owner operations, so no atomic cross-owner revocation guarantee is
claimed. The dispatcher must still revalidate work ownership at its provider
effect boundary, use canonical idempotency keys, and reconcile a lost response
through the exact owner receipt before deciding whether to contact a provider.
The narrow identity does not authorize commitment status, limit changes,
cost reports, cancellation or finishing a hold. Those remain explicitly
entrusted owner operations.

Composition startup is unchanged when the enrollment path is absent, and the
public catalog and migration schema remain unchanged. The optional service 0.1.119 composition pins the released `vuoro-budget` 0.1.1
adapter and retains the existing Work schema target 35 and supported range 32–35.
Budget schema 1 remains current. Production enablement requires a published
service release, the separate immutable budget-enabled image, actual owner-managed
enrollment and the matching explicitly enabled Cloud gateway release. The dispatcher must
use the dedicated authenticated Cloud adjunct with its exact enrollment rather
than an ordinary bearer assigned generic budget authorities. The owner-private
route and authenticated runtime routing need operational qualification before
real spend.

## Attested optional budget image publication

`publish-budget-service-image.yaml` publishes a separate budget-enabled
registry index after verifying the exact service release wheel and its
GitHub publisher attestation. A manually selected existing service tag
uses the clean canonical tagged source while the attestation identifies
the reviewed publication workflow. The image embeds the selected optional
composition and is checked by digest, including all installed owner wheels,
service version, source labels, attached SBOM and provenance. Qualified
`budget-vuoro-service-v*` and `budget-sha-*` aliases are distinct and an
existing conflicting alias refuses publication. Use the qualified immutable
digest in the reviewed owner deployment. The default and lane publishers
continue to select their existing composition.


### Exact Work proof read for an enrolled dispatcher

The optional owner composition can expose a separate fixed read-only adjunct
only when `VUORO_BUDGET_DISPATCH_WORK_PROOF_ENABLED=true` is explicitly set with
its existing hosted gateway and enrollment file. The default composition and
older budget owner releases do not support this endpoint. Publish and pin a
successor budget owner and service release before commissioning it. Existing
released composition manifests remain immutable until the successor artifacts
are actually published and attested.

The gateway sends an authenticated `budget:dispatch` assertion with the
existing closed scope, `phase=proof`, exact `operation=work.proof.read-v1`,
request body digest and nonce. This phase is accepted exclusively at
`POST /internal/budget-dispatch/v1/work-proof`; it is unavailable in the
catalog, the generic invocation endpoint and the independently deployed edge.
It requires the verified OAuth `vuoro:work.claim` scope. The body is a closed
`budget-dispatch-work-proof-request/v1` document containing the exact scope,
request ID, current catalog revision and nonce. The owner rereads its current
explicit enrollment, verifies the exact commitment/item binding, and resolves
the actual immutable invocation receipt and current active lease through
Sprintctl. A final `work.run.resolve-v2` read also refuses a superseded run,
even if its old lease is still active. The strict budget effect path performs
this same current run check.

The reply `budget-dispatch-work-proof/v1` contains `scope_digest`, `request_id`,
`body_sha256`, `nonce`, epoch-second `checked_at` and `expires_at`, the exact
closed `run` and `receipt` owner facts, and a narrow `lease` projection with
`repo_id`, integer `item_id`, `evaluated_at` and `current_lease`. The current
lease contains `lease_id`, integer `generation`, integer `item_id`, `run_id`,
`principal_id`, `workspace_id`, `state`, Boolean `stale`, nullable `ended_at`
and `superseded_by`, and `expires_at`. Run and lease timestamps retain the
owner wire format. No item body, outcome report or lease history is released.
Expiry is bounded by the current owner enrollment, signed assertion, lease
expiry and five seconds after the observation. The reads are current
observations across owner calls; the actual effect must independently
revalidate its current run, lease and enrollment. This endpoint neither
creates a correlation receipt nor renews a lease, reserves or dispatches a
budget, or gives the caller arbitrary Work authority.
