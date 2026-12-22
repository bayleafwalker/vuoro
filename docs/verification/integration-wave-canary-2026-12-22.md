# Integration wave canary, 2026-12-22

Evidence for vuoro#2052: one wave from independent candidates to a protected
pull request, merged to `main`, with no persistent integration branch, following
[Repository integration topology](../architecture/integration-topology.md).
Actionq is retired, so a coordinator session performed the integration action
by hand. This run does not test dispatch, leases or settlement.

## Wave

Three workers each had an isolated clone with no remote, on base `d213b16`.
Accepted candidates were frozen as Git bundles before integration.

| Candidate | Commit | `candidate-review` |
|---|---|---|
| subjects (first) | `a51962e` | not run; rejected on review because guessed component lists would have changed retrieval |
| subjects-r2 | `436429b` | passed; a new candidate, not an edit of the first |
| dates | `f50d525` | first run failed, retry on the same tree passed (see below) |
| packaging | `cfe3d1d` | passed |

| Integration | Base | Commit | Tree | Outcome |
|---|---|---|---|---|
| `i1` | `d213b16` | `acf1645` | `3763458` | rejected as stale: `main` advanced to `dea6153` before promotion |
| `i2` | `d24e20f` | `048c3a8` | `2d034a4` | passed `integration-broad`; published as pull request 371 |

Pull request 371 passed all 14 checks and merged with the tree that had been
verified. The hosted `integration-broad` run (Actions run 51020412280) passed
on the same tree. A `worker-focused` request on `main` (run 51019324214) was
raised to `repository-full` and passed.

`i2` was a fresh integration of the same candidate commits in a new clone, not
a rebase of `i1`. Two independent builds of `i2` gave the same commit.

## Failure histories observed

| History | Result |
|---|---|
| `main` advances between integration and promotion | happened for real when pull requests 369 and 370 merged; the profile runner reported `stale_base: true` for `i1` |
| Branch name collision | a push of `i1` to the `i2` branch was refused as non-fast-forward; the branch did not move |
| Published branch deleted | the bundle still verified; republishing gave the same commit |
| Infrastructure-only failure, then retry | `dates` failed one reconciler test; the same tree passed when rerun |
| Rejected candidate | kept as a bundle; its replacement is a separate commit |

Not exercised: pull request creation failing after publication, delayed
settlement, and candidates that pass alone but fail in combination. Two
candidates did edit `knowledge.toml` and merged without conflict.

## The infrastructure failure

`test_real_loaded_package_origin_outside_admitted_root_refuses` in
`packages/vuoro-reconciler` fails when another process writes to the shared
temporary directory while it runs. On an unrelated tree it failed 8 of 8 runs
under such writes and 0 of 8 when quiet. The test's file passed 4 of 4 runs
under the same writes with a private `/tmp`. The first `dates` run shared
`/tmp` with two other suites. The profile runner reported this as a candidate failure:
it cannot tell the two apart when a test step fails. Run parallel local
profiles with a private `/tmp` on revisions without the fix listed below.

## Publisher

The cred-broker GitHub App pushed the branch with a `repo.write` token and
opened the pull request with a `pr.manage` token
([Trusted publisher boundary](../architecture/publisher-boundary.md)). `main`
has no branch protection, so the promotion gate was procedural.

## Follow-ups

- Resolved the same day: the installation admission tests now use a private root
  inside the checkout, so writes to the shared temporary directory no longer
  affect them.
- Resolved the same day: `main` stays unprotected by operator decision, and the
  topology rule that called it protected was corrected.
- Integrate by merge commit, not squash: that keeps candidate commits
  reachable from `main` after their branch and bundles are gone.
