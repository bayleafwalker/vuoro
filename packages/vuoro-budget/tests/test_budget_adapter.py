from dataclasses import dataclass, field
from decimal import Decimal

import pytest

from vuoro_budget.vuoro_adapter import BudgetApplication, OwnerScope, catalog_operation_specs


@dataclass
class Identity:
    workspace_id: str = "ws-1"
    principal_id: str = "agent-1"
    authorities: frozenset[str] = frozenset()


@dataclass
class Context:
    identity: Identity = field(default_factory=Identity)
    repo_id: str = "repo-1"


class Store:
    runtime_role = "budget_runtime"

    def __init__(self):
        self.calls = []
        self._conn = None

    def commitment_scope(self, caller, budget_id):
        return "repo-1", 7

    def reservation_scope(self, caller, reservation_id):
        return "repo-1", 7, "att_00000000000000000000000001"

    def create_budget(self, caller, **kwargs):
        self.calls.append((caller, kwargs))
        return {"budget_id": "bud-1", "revision": 1, "replayed": False}


def resolver(**claims):
    return OwnerScope(**claims)


def test_authenticated_same_scope_create_preserves_exact_decimal_and_caller():
    store = Store()
    app = BudgetApplication(lambda: store, resolver)
    context = Context(identity=Identity(authorities=frozenset({"budget:limit-set"})))
    result = app._invoke("create", {"repo_id": "repo-1", "work_item_id": 7, "currency": "USD",
                                     "limit": "10.250000000001", "idempotency_key": "budget-key-1"}, context)
    caller, values = store.calls[0]
    assert (caller.workspace_id, caller.principal_id) == ("ws-1", "agent-1")
    assert values["limit"] == Decimal("10.250000000001")
    assert result["budget_id"] == "bud-1"


@pytest.mark.parametrize("context,args", [
    (Context(identity=Identity(workspace_id="ws-other")), {"repo_id": "repo-1", "work_item_id": 7}),
    (Context(identity=Identity(principal_id="agent-other")), {"repo_id": "repo-1", "work_item_id": 7}),
    (Context(repo_id="repo-other"), {"repo_id": "repo-1", "work_item_id": 7}),
])
def test_resolver_cannot_authorize_claims_from_another_authenticated_scope(context, args):
    def wrong_scope(**claims):
        return OwnerScope(**{**claims, "workspace_id": "ws-1", "principal_id": "agent-1"})
    app = BudgetApplication(Store, wrong_scope)
    with pytest.raises(PermissionError):
        app._scope(context, args)


def test_missing_owner_resolver_fails_closed():
    app = BudgetApplication(Store, None)
    with pytest.raises(PermissionError, match="resolver is not configured"):
        app._scope(Context(), {"repo_id": "repo-1", "work_item_id": 7})


def test_attempt_must_be_resolved_by_owner_not_claimed_identity():
    def owner(**claims):
        return OwnerScope(**{**claims, "attempt_id": "att_00000000000000000000000001"})
    app = BudgetApplication(Store, owner)
    args = {"repo_id": "repo-1", "work_item_id": 7, "attempt_id": "att_00000000000000000000000002"}
    with pytest.raises(PermissionError, match="not owned"):
        app._scope(Context(), args, attempt=True)


def test_budget_id_is_bound_to_resolved_repository_and_work():
    store = Store()
    app = BudgetApplication(lambda: store, resolver)
    context = Context(identity=Identity(authorities=frozenset({"budget:read"})))
    with pytest.raises(PermissionError, match="does not belong"):
        app._invoke("status", {"repo_id": "repo-1", "work_item_id": 8, "budget_id": "bud-1"}, context)


def test_wrong_authority_is_rejected_at_owner_boundary():
    app = BudgetApplication(Store, resolver)
    context = Context(identity=Identity(authorities=frozenset({"budget:read"})))
    with pytest.raises(PermissionError, match="budget:limit-set"):
        app._invoke("create", {"repo_id": "repo-1", "work_item_id": 7, "currency": "USD",
                                "limit": "1", "idempotency_key": "budget-key-1"}, context)


def test_catalog_uses_distinct_authorities_and_versioned_owner_names():
    specs = {row["name"]: row for row in catalog_operation_specs()}
    assert len(specs) == 8
    assert specs["budget.create-v1"]["required_authority"] == "budget:limit-set"
    assert specs["budget.record-cost-v1"]["required_authority"] == "budget:cost-report"
    assert specs["budget.reserve-v1"]["required_authority"] == "budget:reserve"
    assert specs["budget.mark-finished-v1"]["required_authority"] == "budget:reserve"
    assert specs["budget.status-v1"]["required_authority"] == "budget:read"
