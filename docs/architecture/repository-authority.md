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
      "authority_repo_uuid": "7155f083-7902-4522-88fa-ac0a3703ece3",
      "owner_repo_id": "example",
      "names": ["example"]
    }
  ]
}
```

- `authority_repo_uuid` is permanent. Grants name it.
- `owner_repo_id` is the key the owner's existing rows use. It never changes, and
  no two authorities may share one.
- `names` are what callers currently send. A name routes to one authority.

With a map mounted, every identity uses `repository_authorities` (a list of UUIDs)
in place of `repo_ids`. The service refuses to start if a grant is a name, `*`, or a
UUID the map does not contain. Callers may send a name or the UUID. The service
turns either into the storage key before the first repository check. An unissued
repository and one the caller may not use get the same `repo-unauthorized` answer.

To rename a repository, change `names`. To retire one, remove its grants and its
row. To give an old name to a new repository, add a row with a new UUID and a new
`owner_repo_id`. Changes take effect at the next service start.

## Adopting the UUIDs repositories already assert

Dispatch manifests carry UUIDs that nobody issued. Build a proposal from them,
review it, and mount it; mounting is what issues them:

```bash
uv run python scripts/adopt_repository_authorities.py \
  --environment example-shared ../*/*.dispatch.json > authorities.json
```

Two worktrees of one repository assert the same pair and become one row. One name
with two UUIDs, or one UUID on two repositories, is refused. With `--issued
authorities.json` the same command reports manifests that disagree with the map and
exits with status 2. It repairs neither side.

Rolling back means unsetting the variable and restoring `repo_ids` in the registry.
Stored work is not touched in either direction.

## What this does not cover

- **Hosted deployments.** A gateway assertion signs repository names, so a map cannot
  be combined with gateway identity. Hosted scope stays bounded by the signed
  workspace, the mounted project binding and a database per tenant. Issuing UUIDs
  there needs the Cloud control plane to sign them.
- **Audit operations** are deployment-wide. Anyone with audit read authority sees
  receipts for every repository in that ledger.
- **Knowledge workspace operations** are authorized by collection membership, not by
  repository.
- The service passes no envelope `repo_id` to an owner on these operations, because
  nothing has authorized it.
