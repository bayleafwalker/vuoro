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

This is source only. No service operation serves it, no attempt is required to
use it, and nothing here stops a provider.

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
This catalog is owner source only; it is not yet a released service catalog or
composition pin. `packages/vuoro-budget/contracts` defines its generated owner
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

The budget package accepts injected operation-definition and rejection factories from the service composition root, preserving the acyclic owner dependency graph. Its wheel publication adds a required PostgreSQL release gate and validates the selected immutable artifact. This source class is not yet wired into deployable service composition. The
service still has no released budget adapter pin; its current Sprintctl pin
cannot be changed by adding a source-only catalog. The resolver was exercised
against Sprintctl's real `WorkApplication` and disposable PostgreSQL 16.16;
the receipt and lease implementations are unchanged between the checked-out
Sprintctl source and the current service pin. The budget package tests also
exercise the adapter and store, including the resolver's owner-call sequence.

Remaining composition steps:

1. Release and pin the generated budget adapter wheel through the service's
   production composition boundary. The adapter currently remains source until
   this is done.
2. Implement and commission the production `OwnerResolver` through the
   Sprintctl/service ownership boundary. Request IDs and identity attempt
   claims are not authoritative lookup results.
3. Pin the released wheel and descriptor in
   `packages/vuoro-service/composition/adapter-pins.json` and update the
   release catalog checks and served conformance tests.
4. In the deployment, run `vuoro-budget migrate` with the migration role, apply
   the statements from `vuoro-budget runtime-grants`, then roll the service. A
   service started before that refuses to serve this domain.
5. Make the dispatching component reserve before it starts an attempt and call
   `mark_dispatched` before it contacts the provider. Until then the budget
   limits only callers who use it.
