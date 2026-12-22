# Trusted publisher boundary

Status: declared and measured, 2026-12-22 (vuoro#2051). This record names the
identity that [Repository integration topology](integration-topology.md)
calls the trusted publisher, for this repository on GitHub.

## The identity

The publisher is the GitHub App `bayleafwalker-cred-broker`, used only through
a short-lived installation token vended by cred-broker for one repository and
one capability. A caller holds the capability for minutes and never holds the
App key. It is not a runner, a worker or a Vuoro service identity.

| Step | Capability | Token can | Token cannot (measured) |
|---|---|---|---|
| Publish `integration/<plan-id>/<integration-id>` | `repo.write` | push to this repository | open a pull request (403), push to another repository (denied), create or update a workflow file (rejected) |
| Open the pull request | `pr.manage` | create and edit pull requests here | push (denied) |
| Read | `repo.read` | fetch | push (denied), open a pull request (403) |

Push results came from `git push --dry-run`, where GitHub decides the
authorization and nothing is written. `repo.write` passed the same probe, so a
denial is not a broken probe. The workflow rejection came from a real push. A
candidate that changes `.github/workflows/` therefore cannot be published by
this identity and needs the maintainer.

Release assets and images are published by tag-triggered or manually started
workflows with GitHub's per-run token. No workflow that runs on a pull request
has write permission or uses a secret.

## Who is excluded

| Component | Why it cannot publish | Check |
|---|---|---|
| Vuoro service, MCP edge, client and the other packages | contain no push, pull-request creation or write-capability call and do not bring in `vuoro-reconciler`; no image contains it | `tests/test_publisher_boundary.py` |
| `vuoro-worker` | both processes refuse to start when a named forge token variable is set | `packages/vuoro-worker/tests/test_credential_refusal.py` |
| Verification profiles, which run candidate code | refuse to start when a named forge token variable is set; ambient git, gh and SSH agent routes are removed from steps | `tests/test_verification_profiles.py` |
| Pull request CI | `contents: read`, no secret | `tests/test_publisher_boundary.py` |

The source check is a lint against accidental use, not a proof: it does not
follow indirection and does not read the pinned adapter wheels. The service
has no startup refusal; its exclusion rests on that check and on not being
given a credential. The environment refusals catch a token handed to the
process. They are not a sandbox: a process running as the operator's user can
still read that user's files.

## The reconciler is a separate publisher

`vuoro-reconciler` ships here as source and does push. It is a trusted-side
process for accepted effect intents, not the path that publishes integration
candidates. Its installed provider targets Forgejo with a broker `repo.write`
credential, creates its own signed commits and uses its own branch names. No
image contains it, and composing the service does not bring it along.

## Publication and evidence

For an integration candidate the publisher pushes the candidate's exact commit
and creates none of its own. Republishing the same candidate therefore yields
the same commit, and deleting the branch loses nothing that the candidate
bundle and receipts hold.

## Accepted limit

`main` is unprotected by operator decision (2026-12-22). A `repo.write` token
is therefore not restricted to `integration/` branches; the publication
procedure keeps the publisher off `main`, not GitHub.

## Open gaps

- The maintainer account can also push. Interactive coordinator sessions use
  it, including for every workflow change.
- The package release workflows hold `contents: write`, which also permits
  pushing refs. `publish-python-packages.yaml` holds it while it runs the test
  suite of the tagged commit; separating build from release would narrow that.
