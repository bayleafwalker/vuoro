# Grant and identity enforcement

What stops an effect, a delegate or a caller today, with the error code each
case returns and the exposure that remains. Covers VU-K06 (vuoro#2235) and
VU-K07 (vuoro#2677) against Sprintctl 0.34.0, the pinned work owner. The
designs are in [effect attempts](effect-attempt-composition.md),
[run delegation](run-scoped-delegation.md),
[gateway identity](gateway-identity.md) and
[identity and policy sourcing](workload-identity-and-policy-sourcing.md).
These are source and disposable-database results, not a deployment check.

Two parts of the VU-K06 acceptance are only partly met, because the rest needs
the owner to change ([Needed from Sprintctl](#needed-from-sprintctl)):

- "Public proposal cannot authorize its own effect." Met by separate
  capabilities, and by the reconciler before it publishes. Not met at the owner:
  one principal holding both capabilities can accept its own proposal there, and
  a reissued principal can approve its own run.
- "A late/expired grant fails and is retained as evidence." Met for run
  delegations. An attempt authorization has no expiry, so a late one fails only
  if its basis changed. An expired approval is kept and reported as expired, but
  nothing in Vuoro refuses an effect because of it.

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
| Public acceptance | Intent, revision, content digest, Release digest, acceptor | A changed Release makes it unusable | No |
| Protected acceptance | The same content, plus the operator identity, keyring and policy revisions | The challenge lasts at most 300 s; the acceptance has no later expiry, but the work basis is re-read before each mutation | No |
| Attempt authorization | One provider operation, target, Release, and principal/workspace/client/grant | One redemption, sealing, or a changed basis. **No expiry** | No |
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
| Principal with both rights accepts its own proposal | **accepted by the owner**; reconciler `acceptor-is-proposer` | reconciler | G `test_gap_owner_lets`, R `never_published` |
| Same person after a principal reissue | reconciler `acceptor-is-proposer` | reconciler | R `reissued_proposer`, `never_published` |
| Old verification or digest used for changed content | 409 `effect-verification-refused`, `effect-digest-mismatch` | owner | G `changed_content` |
| Check ran at another revision than the Release froze | 409 `effect-verification-refused` | owner | same |
| Work edited after acceptance | 409 `effect-release-mismatch` | owner | same |
| Protected copy against a changed proposal or work | `REFUSED` / `effect-basis-changed` | reconciler | R `test_protected_currentness_pg` |
| Late or repeated redemption | 409 `effect-release-mismatch`, `effect-attempt-already-consumed`; history unchanged | owner | E |
| Approval of one's own run, same epoch | 403 `self-approval-refused` | owner | G `approval_is_never` |
| Approval of one's own run after a principal reissue | **accepted by the owner** | nobody | G `test_gap_a_reissued_principal` |
| Expired approval | still readable, `expired: true` | the consumer | same |
| Auto-accept policy removed, disabled or changed in a valid file | `failed`, `policy-acceptor-stale: <reason>` | reconciler | R `stale_policy_acceptor`, `withdrawn_on_disk` |
| Auto-accept file missing, empty or not parsable | `deferred`, `policy-config-unreadable`, without a time limit | reconciler | R `unreadable_policy_file` |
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

## Remaining exposure

- **Reissuing or removing a parent does not revoke its run delegation.** The
  copy keeps working for up to 4 h, and the reissued principal gets
  `delegation-not-found` when it tries to revoke it. Revoke first, then reissue.
- A gateway assertion minted just before a principal is revoked is good for one
  use within its 30 s lifetime. The runtime cannot see the current epoch.
- An unredeemed attempt authorization stays usable while its basis is current.
- The protected path relies on the broker's operator challenge for separation. If
  the operator is also the proposer, nothing in this repository notices.
- A reissued principal with `work:approve` can approve its own earlier run. A
  consumer of approvals has to compare issuer and subject itself.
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

## Needed from Sprintctl

All three are recorded as `conformance_gap` tests, which fail once the owner changes.

1. `work.effect.accept-v1` refuses an acceptor whose `<issuer>:<subject>` equals
   the proposer's, whatever the epoch: 409 `effect-self-acceptance-refused`, no
   state change. The existing `self-approval-refused` is not a model for this: it
   compares the whole principal id, epoch included (item 3).
2. `work.effect.attempt-open-v1` takes `expires_at` or a TTL within an owner
   maximum and includes it in the authorization digest. After it passes on the
   owner's clock, `attempt-redeem-v1` returns 409 `effect-attempt-expired`,
   records the refusal, and leaves the authorization readable and sealable.
3. `work.approval.record-v1` compares `<issuer>:<subject>` instead of the whole
   principal id: an approver that is the run's principal under another epoch gets
   the existing 403 `self-approval-refused`, and no approval is stored.
