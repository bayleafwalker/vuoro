# vuoro-budget

One shared spending budget per commitment. Concurrent attempts reserve against
it before they start, and reported cost is charged to it afterwards. Behaviour
and limits: [`docs/architecture/commitment-budget.md`](../../docs/architecture/commitment-budget.md).

## Boundary

- **Owns** the PostgreSQL `commitment` schema and its migrations: budgets,
  reservations, cost reports and the idempotency record. It also owns the
  spend-control inventory (`src/vuoro_budget/spend-controls.json`).
- **Does not own** attempts, runs, claims or work items. It stores their
  sprintctl identifiers and nothing about their state.
- **Does not contact a provider.** It neither stops work nor fetches bills.
- **Service composition is release gated.** The owner is served only when an
  immutable Vuoro service manifest pins the released adapter wheel; runtime
  environment overlays cannot add catalog operations.

## Use

```python
import psycopg
from decimal import Decimal
from vuoro_budget import BudgetStore, Caller

store = BudgetStore(psycopg.connect(dsn, autocommit=True))
me = Caller(workspace_id, principal_id)
budget = store.create_budget(me, repo_id=repo, work_item_id=2678, currency="USD",
                             limit=Decimal("20"), idempotency_key="budget-2678")["budget_id"]
hold = store.reserve(me, budget, attempt_id=attempt_id, provider="anthropic", route="messages-api",
                     amount=Decimal("5"), idempotency_key=f"{attempt_id}:hold")["reservation_id"]
store.mark_dispatched(me, hold, idempotency_key=f"{attempt_id}:dispatch")   # before calling the provider
store.mark_finished(me, hold, provider_end="completed", idempotency_key=f"{attempt_id}:end")
store.record_cost(me, budget, reservation_id=hold, provider="anthropic", report_ref=bill_id, basis="billed",
                  amount=Decimal("3.12"), currency="USD", final=True, evidence_ref=source,
                  idempotency_key=f"{bill_id}:1")
store.status(me, budget)
```

## Operate

```bash
VUORO_BUDGET_DSN="$MIGRATION_DSN" vuoro-budget migrate   # migration role; the only command that runs DDL
vuoro-budget runtime-grants --role vuoro_runtime          # prints GRANTs for the migration role to run
VUORO_BUDGET_DSN="$RUNTIME_DSN" vuoro-budget check        # read-only; exits 2 when incompatible
vuoro-budget inventory                                    # validates the inventory and prints it as Markdown
```

## Test

Run from the repository root with the locked workspace and the released work
owner verified against the canonical composition lock. Keep the owner on a
separate test import path so workspace synchronization preserves the source
packages used by these tests.

```bash
uv sync --all-packages --all-extras --locked
budget_test_dir=$(mktemp -d)
python scripts/fetch_pinned_adapters.py packages/vuoro-service/composition/adapter-pins.json "$budget_test_dir/wheels"
uv pip install --no-config --no-deps --target "$budget_test_dir/owner" "$budget_test_dir/wheels"/sprintctl-*.whl
VUORO_BUDGET_REQUIRE_PG=1 VUORO_BUDGET_REQUIRE_SPRINTCTL=1 VUORO_BUDGET_TEST_PG_BIN=/usr/lib/postgresql/16/bin \
  PYTHONPATH="$budget_test_dir/owner${PYTHONPATH:+:$PYTHONPATH}" \
  uv run --package vuoro-budget --extra test pytest packages/vuoro-budget/tests
```
# Vuoro commitment budget

This distribution owns the commitment budget schema, transactional reservation
and cost ledger, and residual exposure accounting. The owner adapter module
`vuoro_budget.vuoro_adapter` is an unpinned candidate source: service
composition is not enabled until the budget wheel is released, the owner
resolver is commissioned, and the service catalog contract is qualified.

The adapter fails closed without an injected owner resolver. It requires the
resolver to establish authenticated workspace/principal scope and authoritative
repository/work/attempt ownership. See
[`commitment-budget.md`](../../docs/architecture/commitment-budget.md) for the
composition and migration prerequisites.

The operation receipt cross-owner qualification also runs against the pinned
Sprintctl adapter source or installed release. Set
`VUORO_BUDGET_REQUIRE_SPRINTCTL=1` with that adapter on the Python import path
when running the budget test suite to require the actual owner integration.
