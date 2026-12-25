# Grant and identity enforcement

What stops an effect, a delegate or a caller today, with the error code each
case returns and the exposure that remains. Covers VU-K06 (vuoro#2235) and
VU-K07 (vuoro#2677) against Sprintctl 0.37.0, the pinned work owner. The
designs are in [effect attempts](effect-attempt-composition.md),
[run delegation](run-scoped-delegation.md),
[gateway identity](gateway-identity.md) and
[identity and policy sourcing](workload-identity-and-policy-sourcing.md).
These are source and disposable-database results, not a deployment check.

The owner enforces the four parts of the VU-K06 acceptance. The second covers
only callers that use a grant with an end:

- "Public proposal cannot authorize its own effect." Separate capabilities, and
  since Sprintctl 0.36.0 the owner also refuses the proposer as acceptor, and a
  run's principal as its approver, under any principal epoch.
- "A late/expired grant fails and is retained as evidence." Run delegations and,
  since 0.36.0, attempt authorizations expire on the owner's clock and stay
  readable. This binds a caller that redeems its authorization before it acts.
  No package here opens or redeems one: the ordinary path publishes from the
  public acceptance, which does not expire. An expired approval is kept and
  reported as expired. Nothing in Vuoro consumes approvals, so a consumer has to
  read `expired` itself.
- Changed content needs a new evaluation, and a delegation is never wider than
  its parent (see the results below).

## Who is responsible

| Concern | Owner | Vuoro's part |
| --- | --- | --- |
| Proposal, acceptance, attempt and approval records | Sprintctl | Checks the operation's authority before calling the owner |
| Protected acceptance | The private broker and its signed operator challenge | `vuoro-reconciler` checks the copy's internal bindings and current work; it does not re-verify the signature |
| Publication, ordinary path | `vuoro-reconciler`, with the forge credential | Refuses a self-accepted, stale or out-of-scope intent before any forge write |
| Publication, protected path | The protected executor in `vuoro-reconciler` | Refuses a changed basis before each mutation. It never compares the operator with the proposer; the copy carries the proposer only as a source assertion |
| Run delegation records, clock and revocation | Sprintctl | Resolves the token on every request and limits operation and run |
| External tokens, principal epochs, assertion signing | Vuoro Cloud gateway | Verifies each assertion and accepts it once |
| ServiceAccount tokens | Kubernetes API server | Asks it on every request (`TokenReview`) |

## What a grant is bound to

| Grant | Bound to | Ends by | Passing it on |
| --- | --- | --- | --- |
| Public acceptance | Intent, revision, content digest, Release digest, acceptor | A changed Release makes it unusable. It does not expire | No |
| Protected acceptance | The same content, plus the operator identity, keyring and policy revisions | The challenge lasts at most 300 s; the acceptance has no later expiry, but the work basis is re-read before each mutation | No |
| Attempt authorization | One provider operation, target, Release, and principal/workspace/client/grant | One redemption, sealing, a changed basis, or `expires_at`: 1 s to 24 h after opening, 24 h by default. One opened before Sprintctl 0.36.0 has no expiry | No |
| Approval | One run and transition, approver | `expires_at` on the owner's clock; no revocation | No |
| Run delegation | One run, a closed operation list, the parent binding | TTL of at most 4 h, never past a known parent expiry; revocation; run settlement; creator retirement | No: a delegate cannot mint |
| Auto-accept policy | Workspace, repository, effect kinds, paths, version, file digest | Any edit that leaves a valid file; deleting the file only suspends it | No |

Policy revision means three separate values: the check revisions frozen in a
Release (`effect_check_revisions`), the broker's operator policy revision
carried in the protected copy, and the auto-accept file's version and digest.
Only the first and third are compared with a current value here.

Budgets: these grants limit count (one attempt per intent revision and
operation, one live delegation per run) and time. None carries a spend limit.

An approval is a record. Nothing in Vuoro consumes one, so its expiry stops an
effect only in a consumer that reads `expired`.

## Results: grants

`G` is `conformance/test_grant_qualification_http.py`, `E` is
`conformance/test_effect_attempt_http.py`, `R` is the reconciler's tests.

| Case | Result | Decided by | Test |
| --- | --- | --- | --- |
| Proposer accepts, opens an attempt, marks applied or approves | 403 `authority-required` | shell, then owner | G `public_proposer_is_refused` |
| Acceptance without the required verification | 409 `effect-verification-required` | owner | G `protected_acceptance_does_not_rest` |
| Verification taken from the proposer's own run | 409 `effect-verification-refused` | owner | same |
| Principal with both rights accepts its own proposal, in the same or a new epoch | 409 `effect-self-acceptance-refused`; reconciler `acceptor-is-proposer` | owner, then reconciler | G `never_accepts_its_own`, R `reissued_proposer`, `never_published` |
| Old verification or digest used for changed content | 409 `effect-verification-refused`, `effect-digest-mismatch` | owner | G `changed_content` |
| Check ran at another revision than the Release froze | 409 `effect-verification-refused` | owner | same |
| Work edited after acceptance | 409 `effect-release-mismatch` | owner | same |
| Protected copy against a changed proposal or work | `REFUSED` / `effect-basis-changed` | reconciler | R `test_protected_currentness_pg` |
| Redemption after a changed basis, or repeated | 409 `effect-release-mismatch`, `effect-attempt-already-consumed`; history unchanged | owner | E |
| Redemption after `expires_at` | 409 `effect-attempt-expired`; recorded on the item, and the authorization stays readable and sealable | owner | G `late_attempt_redemption` |
| Attempt lifetime over 24 h | 422 `schema-validation-failed` | shell | G `owner_maximum` |
| Approval of one's own run, same epoch | 403 `self-approval-refused` | owner | G `approval_is_never` |
| Approval of one's own run after a principal reissue | 403 `self-approval-refused` | owner | G `reissued_principal_does_not_approve` |
| Expired approval | still readable, `expired: true` | the consumer | same |
| Auto-accept policy removed, disabled or changed in a valid file | `failed`, `policy-acceptor-stale: <reason>` | reconciler | R `stale_policy_acceptor`, `withdrawn_on_disk` |
| Auto-accept file missing, empty or not valid | `deferred`, `policy-config-unreadable`, without a time limit | reconciler | R `unreadable_policy_file` |
| Proposer starts protected verification of its own proposal | `invalid-proposed-intent` | reconciler | R `proposer_cannot_preflight` |
| Delegating an operation the parent lacks | 403 `authority-required` | owner | G `minted_wider` |
| Delegating an operation outside the list | 422 `schema-validation-failed` | shell | same |
| Delegating from an expired parent | 403 `identity-expired` | owner | same |
| Delegate uses another operation or run, or mints | 403 `delegation-operation-not-allowed` | shell | G `reach_beyond` |
| Edge presents a wider scope than was granted | 401 `credential-invalid` | owner | same |
| Expired delegation | 401 `credential-invalid`; record kept as `expired` | shell and owner | G `expired_delegation` |

## Results: identity

`I` is `test_identity_enforcement_results.py`, `K` is
`test_kubernetes_identity.py`, `P` is `test_replay_protection.py`.

| Case | Gateway assertion | Run credential | Kubernetes token |
| --- | --- | --- | --- |
| Spoofed | 401 `identity-required` (I) | 401 `credential-invalid` (G) | 401 `identity-required` (K) |
| Expired | 401 `identity-required` (I) | 401 `credential-invalid` (G) | 401 `identity-required` (K) |
| Revoked | Not visible here; the gateway stops minting | 401 `credential-invalid` on the next request (G) | 401 `identity-required` on the next request (K) |
| Copied, used again | 401 `identity-replayed` (I, P) | **works** until revoked or expired (G) | **works** until Kubernetes rejects it |
| Copied, used first | **works once**; the holder is then refused (I) | works | works |
| Outside its scope | 403 `repo-unauthorized`, `authority-required` (I) | 403 `delegation-operation-not-allowed` (G) | 403 `workload-operation-not-allowed` (K) |
| Authority unreachable | n/a, verified locally | 401 `credential-invalid` | 503 `identity-review-unavailable` (K) |

At the MCP edge a spoofed assertion is JSON-RPC `-32001` and a replayed one
`-32003`. Static bearer tokens have no expiry, epoch or replay check, and
removing one needs a restart.

## Independent checks

A Release with the verification profile `identity-separated` is accepted only
after a principal other than the worker has checked the exact report, with
`work.outcome.verify-v1`. The owner compares issuer and subject, so a reissued
worker is still the worker, and so is everyone who ever held a lease on the item.

- The authority `work.outcome.verify` is in no default set. An operator adds it to
  the `authorities` of a principal that does not do the work. The verifier also
  needs `work:read` and `work:evidence`.
- A worker with that authority gets 403 `independent-verifier-required`. A browser
  reviewer's accept (409 `review-verification-unsatisfied`) and a plain decision
  (409 `invalid-transition`) do not replace the verdict.
- Do not combine this with effect proposals. The published export and basis
  results cannot carry the profile, so the owner refuses them for such a Release
  (409 `proposal-export-unsupported-contract` and `effect-basis-invalid`). It still
  takes and accepts the proposal itself. The reconciler therefore stops it:
  - The ordinary path reads the current Release before each push and pull request
    and fails the effect with `independent-checks-unsupported`. A reconciler from
    before this change publishes it.
  - A branch or pull request that already exists when the requirement arrives stays.
    Close it by hand. The owner keeps the effect accepted, so each poll fails it
    again.
  - The protected path reads the basis before each new publication, so it publishes
    nothing. If a publication was interrupted before its result was confirmed, it
    stays open while the basis is refused.
  - Both look at the current Release only. After a `revise` the work still needs a
    verdict, but a new proposal for it can be published. So can an accepted effect
    that was proposed without a Release, unless a new Release needs independent
    checks or effect verification.
- Sprintctl 0.36.0 and older do not enforce the requirement. Settle, withdraw or
  reject such work before a rollback, and do not run both on one database. This
  finds it, in the schema of the work tables:

```sql
SELECT DISTINCT i.repo_id, i.id, i.status
FROM work_item i
JOIN work_release r ON r.repo_id = i.repo_id AND r.work_item_id = i.id
WHERE r.acceptance_contract->>'verification_profile' = 'identity-separated'
  AND i.status <> 'done';
```

Two principals can still belong to one person, and the owner does not check that
the evidence is true.

## Remaining exposure

- **Reissuing or removing a parent does not revoke its run delegation.** The
  copy keeps working for up to 4 h, and the reissued principal gets
  `delegation-not-found` when it tries to revoke it. Revoke first, then reissue.
- A gateway assertion minted just before a principal is revoked is good for one
  use within its 30 s lifetime. The runtime cannot see the current epoch.
- An unredeemed attempt authorization stays usable for up to 24 h while its basis
  is current. One opened before Sprintctl 0.36.0 has no expiry: redeem or seal it.
- **Attempt expiry stops a redemption, not a report.** After a redemption was
  refused as expired, `work.effect.mark-applied-v1` on the same intent still
  returns `applied`: it records what the caller says it did.
- An intent revision has one authorization for each provider operation. After it
  expired or was sealed, opening another returns 409
  `effect-attempt-already-authorized`. Submit a new proposal.
- Sprintctl 0.35.0 ignores the expiry. A runtime with it on the same database
  redeems an expired authorization, so upgrade all of them together.
- The protected path relies on the broker's operator challenge for separation. If
  the operator is also the proposer, nothing in this repository notices.
- An auto-accept policy withdrawn while an intent is being published does not
  stop that intent.

## Reported model and runtime identity

`model_id`, `harness_id`, `harness_build` and `observed_profile` are what the
caller says about itself. They change no authority or binding, directory
observations carry `source: self-reported`, no run or agent contract has a field
that claims attestation, and extra runtime claims in a signed assertion do not
reach the identity (G `labels_not_attestation`, I `reported_runtime`).
Kubernetes review proves a ServiceAccount and a live Pod, not which binary or
model runs in it.

## Component decision: none added

| Requirement | Met by | Would a component change it? |
| --- | --- | --- |
| Refuse with a stable reason | The codes above | OPA or Cedar would return allow or deny; the codes still have to be mapped |
| Explain a decision later | Acceptor, digests, check revisions and policy id/version/digest stored with the record | They log the inputs they are given; the owner still has to record the facts |
| Decide on current state | Owner row locks in the action's transaction | An external evaluator sees a snapshot, so the owner check stays |
| Stop a copied credential | One-use assertions; short TTL and revocation elsewhere | SPIFFE would bind identity to a workload key; no decision here depends on that yet |

There is one auto-accept file with four match fields. Reconsider a policy engine
when a rule cannot be written that way, or when two enforcement points must
share one policy. Reconsider workload identity when a decision depends on which
runtime acted, or when a copied run credential inside its TTL is unacceptable.

## Swap limits

- **Work owner.** A replacement has to keep the content digest, the atomic
  recheck in the acting transaction, one-time redemption, owner-clock expiry and
  retained records. Existing acceptances and attempts do not carry over: their
  digests name this owner's schemas and Release revisions.
- **Identity issuer.** Any OIDC issuer can replace the current one if the gateway
  still signs `iss`, `subject` and `principal_epoch`. A new `iss` makes every
  principal new: earlier runs, delegations and attempts become unreachable to
  their owners. The separation check also stops matching across the change.
- **Kubernetes review.** Specific to `TokenReview` and one ServiceAccount UID.
  Another platform needs its own resolver and its own qualification.
- **Policy evaluator.** Could replace `AutoAcceptConfig.evaluate`. It cannot
  replace the owner's checks or the reconciler's re-check before a forge write.
- **Model or harness.** Free to change: no identity or grant names one.
