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
has write permission.

## Who is excluded

| Component | Why it cannot publish | Check |
|---|---|---|
| Vuoro service, MCP edge, client and the other packages | contain no push or write-capability call and do not import or depend on `vuoro-reconciler`; no image copies it | `tests/test_publisher_boundary.py` |
| `vuoro-worker` | both processes refuse to start when a repository credential is in the environment | `packages/vuoro-worker/tests/test_credential_refusal.py` |
| Verification profiles, which run candidate code | refuse to start when a repository credential is in the environment; ambient git, gh and SSH agent routes are removed from steps | `tests/test_verification_profiles.py` |
| Pull request CI | `contents: read` | `tests/test_publisher_boundary.py` |

`vuoro-reconciler` is publisher software that this repository ships as
source. It runs as a separate trusted process, receives its credential from
the broker, and is not part of any image. Composing the service does not
bring it along.

The environment refusals catch a credential handed to the process. They are
not a sandbox: a process running as the operator's user can still read that
user's files.

## Publication and evidence

The publisher pushes the exact commit of an accepted integration candidate and
creates no commit of its own. Republishing the same candidate therefore yields
the same commit, and deleting the branch loses nothing that the candidate
bundle and receipts hold.

## Open gaps

- `main` has no branch protection or ruleset, although the topology contract
  requires it. A `repo.write` token is not restricted to `integration/`
  branches, so today only procedure keeps the publisher off `main`.
- The maintainer account can also push. Interactive coordinator sessions use
  it, including for every workflow change, so the publisher is not yet the
  only identity with write access.
