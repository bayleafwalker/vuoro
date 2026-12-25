# Neutral Kustomize base

This base deliberately contains no usable endpoint, credential, identity, or
image digest. Appservice overlays must replace the all-zero digest with the
immutable release candidate digest, supply `vuoro-runtime-dsns`,
`vuoro-migration-dsns`, migration/runtime role secrets, and the mounted
`vuoro-identities` registry.

The four migration Jobs are intentionally `suspend: true`. An overlay enables
each job only with its migration-role DSN, waits for owner compatibility
evidence, then deploys the runtime role. The deployment never receives a
migration DSN. A job passes its DSN to the owner command by environment, not as
an argument, where other processes could read it; keep that in overlays. No job
should be enabled automatically as part of a service rollout.

The base has no namespace, CNPG resource, ingress, backup policy, or concrete
network destination. Those are deployment-owned appservice concerns.


## Optional budget composition

The base and existing images retain the default Work/Audit/Knowledge
composition. A separately built budget-enabled candidate uses
`packages/vuoro-service/composition/budget-adapter-pins.json` through the
Dockerfile's composition-file argument. Its deployment owner must provision
a separately owned CommitmentBudget PostgreSQL schema using the released
owner migration CLI, record its coherent backup/restore and runtime grant
verification, and supply `VUORO_BUDGET_RUNTIME_DSN` from the scoped runtime
Secret plus `VUORO_BUDGET_RUNTIME_ROLE` and `VUORO_BUDGET_SCHEMA`. Keep the
migration credential outside the serving workload. A budget-enabled image
requires explicit runtime configuration and refuses incompatible state.
No budget owner schema, credentials or runtime flags are added by this
base. See [the budget owner composition and enrollment procedure](../../../docs/architecture/commitment-budget.md).
