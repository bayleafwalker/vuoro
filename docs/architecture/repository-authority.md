---
doc_id: vuoro-repository-authority
title: Repository authority and per-request scope
purpose: explanation
lifecycle: draft
effective: 2026-12-23
subjects: [estate-enablement]
related: [vuoro-product-delivery-plan-2026-10-17]
---

# Repository authority and per-request scope

One service process serves many repositories. Each request names its repository
in the envelope `repo_id`, the resolved identity must be granted that repository,
and the work owner runs the operation on a copy of its store scoped to it.
`VUORO_WORK_REPOSITORY_ID` only seeds the template store; no served
repository operation uses it.

By default a grant is a repository name. Names move: after a rename the old
grants stop matching, and a different repository that takes the old name inherits
both the grants and the stored work. An authority UUID removes that.

## The authority map

The operator who issues principals for a deployment also issues repository
authorities, by mounting a map beside the identity registry and setting
`VUORO_REPOSITORY_AUTHORITIES_FILE` to its absolute path:

```json
{
  "schema_version": "vuoro-repository-authorities/v1",
  "environment": "example-shared",
  "repositories": [
    {
      "authority_repo_uuid": "00000000-0000-4000-8000-000000000001",
      "owner_repo_id": "example",
      "names": ["example"]
    }
  ]
}
```

- `authority_repo_uuid` is permanent. Grants name it.
- `owner_repo_id` is the key the owner's existing rows use. It never changes, and
  no two authorities may share one.
- `names` are what callers currently send. A name routes to one authority. An empty
  list means the repository is retired.

With a map mounted, every identity uses `repository_authorities` (a list of UUIDs)
in place of `repo_ids`. The service refuses to start if a grant is a name, `*`, or a
UUID the map does not contain. Callers may send a name or the UUID. The service
turns either into the storage key before the first repository check. An unissued
repository and one the caller may not use get the same `repo-unauthorized` answer.

The same rule covers the other mounted files:

- A Kubernetes identity binding puts an issued UUID in `repo_id`.
- Project bindings and the work resource observer policy keep using storage keys
  (`owner_repo_id`), which do not move. Startup refuses a key the map does not contain,
  so every member of the mounted project binding needs a row.
- An identity with audit read authority must be granted every authority in the map,
  retired ones included, because audit reads are not filtered by repository.
  Submitting an observation does not need this.

To rename a repository, change `names`. To retire one, empty its `names` and remove
its grants, but keep the row: the row is what stops its UUID and its stored work from
being issued to another repository. Changes take effect at the next service start.

Results show the storage key as `repo_id`, which differs from the current name after a
rename. Callers send a current name or the UUID. The old name works as an alias while it
stays in `names`, and is refused after that. Startup refuses a row whose `owner_repo_id`
is another row's name or UUID, because a caller that sent such a result's
`repo_id` back would write to the wrong repository. So a new repository can take an old
name only if no row uses it as its storage key. Otherwise serve it under another name or
by UUID.

Removing a grant does not revoke run tokens already issued under it. They work until they
expire, or until the run delegation is revoked.

## Adopting the UUIDs repositories already assert

Dispatch manifests carry UUIDs that nobody issued. Build a proposal from them,
review it, and mount it; mounting is what issues them:

```bash
uv run python scripts/adopt_repository_authorities.py \
  --environment example-shared ../*/*.dispatch.json > authorities.json
```

Two worktrees of one repository assert the same pair and become one row. One name
with two UUIDs, or one UUID on two repositories, is refused. A manifest without a UUID
is reported on stderr and left out; the issuer mints one if the repository is served.
The proposal uses the current name as `owner_repo_id`. For a repository renamed before
adoption that is wrong: compare the keys with the stored rows before mounting.
With `--issued
authorities.json` the same command reports manifests that disagree with the map and
exits with status 2. It repairs neither side.

Rolling back means unsetting the variable and restoring `repo_ids` in the registry.
Stored work is not touched in either direction.

## What this does not cover

- **Hosted deployments.** A gateway assertion signs repository names, so a map cannot
  be combined with gateway identity. Hosted scope stays bounded by the signed
  workspace, the mounted project binding and a database per tenant. Issuing UUIDs
  there needs the Cloud control plane to sign them.
- **Audit operations** are deployment-wide. Without a map, anyone with audit read
  authority sees receipts for every repository in that ledger. With or without one, the
  ledger does not tie an `origin_stream_id` to a repository or a principal: anyone with
  submit authority who knows a stream's identifier can append to it, which makes the real
  producer's next sequence conflict. Give submit authority only to trusted producers.
- **Knowledge workspace operations** are authorized by collection membership, not by
  repository.
- The service passes no envelope `repo_id` to an owner on these operations, because
  nothing has authorized it.
