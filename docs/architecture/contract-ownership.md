---
doc_id: vuoro-contract-ownership
title: Contract ownership and import directions
purpose: explanation
lifecycle: proposed
effective: 2026-12-23
subjects: [estate-enablement]
---
# Contract ownership and import directions

`tests/test_contract_ownership.py` holds the full map and fails on an undeclared
package, an undeclared import (also inside a function or through
`import_module`) or a cycle. Three files may import a module by a computed name;
the test lists them.

| Responsibility | Owner | Shared contract |
|---|---|---|
| Work items, runs, operator requests | Sprintctl | `contracts/operator-requests`, work references in `contracts/domain` |
| Evidence | Auditctl, `vuoro-evidence` | `auditctl-event` and artifact references |
| Commitment budgets and reservations | `vuoro-budget` | `packages/vuoro-budget/contracts`; it stores authoritative Sprintctl identifiers through the composed owner resolver |
| Protected effects | `vuoro-reconciler`, target owners | none; no shared type grants authority |
| Knowledge | `vuoro-workspace`, `vuoro-knowledge` | none yet |
| Tool and UI surfaces | `vuoro-mcp-edge`, Vuoro Cloud | they read the contracts above |
| Strict transport: discovery and invocation | `vuoro-service` | `packages/vuoro-service/contracts`; see [strict-transport.md](strict-transport.md) |
| Types every domain needs | `vuoro-contracts` | `contracts/domain`, `contracts/primitives`, `contracts/http` |

- `vuoro-contracts` imports no other Vuoro package.
- A domain package does not import another domain. They meet in a composition
  root, a tool surface or a worker.
- `vuoro-service` counts as two units. Adapters register with the shell. The
  composition root (`composition.py`, `cli.py`, `ops/`) loads adapters. The
  shell never imports the composition root, so an adapter and the service do
  not form a cycle.
- No shared type carries a free operation name next to a free payload. The
  invocation envelope looks like one, but the service refuses an operation that
  is not in the catalog and validates arguments against that operation's schema.
