import asyncio
from dataclasses import dataclass, field, replace
from decimal import Decimal

import pytest

from vuoro_budget import Caller
from vuoro_budget.vuoro_adapter import (
    BudgetApplication,
    OwnerScope,
    SprintctlOwnerResolver,
    catalog_operation_specs,
    register_budget_catalog,
)
from budget_fixtures import bench, pg_conn, pg_dsn, schema  # noqa: F401


def awaitable(coro):
    return asyncio.run(coro)


@dataclass
class Identity:
    workspace_id: str = "ws-1"
    principal_id: str = "agent-1"
    authorities: frozenset[str] = frozenset()
    invocation_id: str | None = None
    attempt_id: str | None = None
    principal_epoch: int | None = None
    client_id: str | None = None
    grant_id: str | None = None


@dataclass
class Context:
    identity: Identity = field(default_factory=Identity)
    repo_id: str = "repo-1"


def test_sprintctl_owner_resolver_uses_receipt_and_current_lease_proofs():
    identity = Identity(workspace_id="ws-1", principal_id="issuer:subject:4",
                        invocation_id="inv_00000000000000000000000001",
                        attempt_id="att_00000000000000000000000002", principal_epoch=4,
                        client_id="client-1", grant_id="grant-1")
    context = Context(identity=identity)
    run_id = "run_00000000000000000000000003"
    calls = []

    class Owner:
        def invoke(self, operation, arguments, owner_context):
            calls.append((operation, arguments, owner_context))
            if operation == "work.read.item":
                return {"repo_id": "repo-1", "item_id": 7}
            if operation == "work.run.invocation-receipt-get-v1":
                return {"repo_id": "repo-1", "invocation_id": identity.invocation_id,
                        "owner_record_kind": "run", "owner_record_id": run_id,
                        "attempt_id": identity.attempt_id,
                        "owner_binding": {"repo_id": "repo-1", "workspace_id": identity.workspace_id,
                            "principal_id": identity.principal_id, "principal_epoch": 4,
                            "client_id": identity.client_id, "grant_id": identity.grant_id}}
            return {"repo_id": "repo-1", "item_id": 7,
                    "leases": [{"lease_id": "lease-1", "item_id": 7, "run_id": run_id,
                                "principal_id": identity.principal_id,
                                "workspace_id": identity.workspace_id, "state": "active"}],
                    "current_lease": {"lease_id": "lease-1", "item_id": 7, "run_id": run_id,
                        "principal_id": identity.principal_id, "workspace_id": identity.workspace_id,
                        "state": "active", "stale": False}}

    result = SprintctlOwnerResolver(Owner())(context=context, repo_id="repo-1", work_item_id=7,
        workspace_id=identity.workspace_id, principal_id=identity.principal_id,
        attempt_id=identity.attempt_id, run_id=run_id, require_active_lease=True)
    assert result == OwnerScope("ws-1", "issuer:subject:4", "repo-1", 7, identity.attempt_id)
    assert [operation for operation, _, _ in calls] == [
        "work.read.item", "work.run.invocation-receipt-get-v1", "work.lease.read-v1"]
    assert all(owner_context.repo_id == "repo-1" for _, _, owner_context in calls)
    # Exercise the exact keyword contract BudgetApplication uses for an
    # injected owner resolver, in addition to the direct owner API call.
    application = BudgetApplication(lambda: None, SprintctlOwnerResolver(Owner()))
    application._resolve(Caller("ws-1", identity.principal_id), "repo-1", 7,
                         identity.attempt_id, context=context, run_id=run_id,
                         require_active_lease=True)


class Store:
    runtime_role = "budget_runtime"

    def __init__(self):
        self.calls = []
        self._conn = None

    def commitment_scope(self, caller, budget_id):
        return "repo-1", 7

    def reservation_scope(self, caller, reservation_id):
        return "repo-1", 7, "att_00000000000000000000000001", "run_00000000000000000000000001"

    def create_budget(self, caller, **kwargs):
        self.calls.append((caller, kwargs))
        return {"budget_id": "bud-1", "revision": 1, "replayed": False}


def resolver(**claims):
    return OwnerScope(**{key: claims[key] for key in ("workspace_id", "principal_id", "repo_id", "work_item_id", "attempt_id")})


def test_authenticated_same_scope_create_preserves_exact_decimal_and_caller():
    store = Store()
    app = BudgetApplication(lambda: store, resolver)
    context = Context(identity=Identity(authorities=frozenset({"budget:limit-set"})))
    result = app._invoke("create", {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD",
                                     "limit": "10.250000000001", "idempotency_key": "budget-key-1"}, context)
    caller, values = store.calls[0]
    assert (caller.workspace_id, caller.principal_id) == ("ws-1", "agent-1")
    assert values["limit"] == Decimal("10.250000000001")
    assert result["budget_id"] == "bud-1"


@pytest.mark.parametrize("context,args", [
    (Context(identity=Identity(workspace_id="ws-other")), {"repo_id": "repo-1", "work_item_id": "7"}),
    (Context(identity=Identity(principal_id="agent-other")), {"repo_id": "repo-1", "work_item_id": "7"}),
    (Context(repo_id="repo-other"), {"repo_id": "repo-1", "work_item_id": "7"}),
])
def test_resolver_cannot_authorize_claims_from_another_authenticated_scope(context, args):
    def wrong_scope(**claims):
        return OwnerScope(**{key: ("ws-1" if key == "workspace_id" else "agent-1" if key == "principal_id" else claims[key])
                              for key in ("workspace_id", "principal_id", "repo_id", "work_item_id", "attempt_id")})
    app = BudgetApplication(Store, wrong_scope)
    with pytest.raises(PermissionError):
        app._scope(context, args)


def test_missing_owner_resolver_fails_closed():
    app = BudgetApplication(Store, None)
    with pytest.raises(PermissionError, match="resolver is not configured"):
        app._scope(Context(), {"repo_id": "repo-1", "work_item_id": "7"})


def test_attempt_must_be_resolved_by_owner_not_claimed_identity():
    def owner(**claims):
        return OwnerScope(**{key: ("att_00000000000000000000000001" if key == "attempt_id" else claims[key])
                              for key in ("workspace_id", "principal_id", "repo_id", "work_item_id", "attempt_id")})
    app = BudgetApplication(Store, owner)
    args = {"repo_id": "repo-1", "work_item_id": "7", "attempt_id": "att_00000000000000000000000002"}
    with pytest.raises(PermissionError, match="not owned"):
        app._scope(Context(), args, attempt=True)


def test_budget_id_is_bound_to_resolved_repository_and_work():
    store = Store()
    app = BudgetApplication(lambda: store, resolver)
    context = Context(identity=Identity(authorities=frozenset({"budget:read"})))
    with pytest.raises(PermissionError, match="does not belong"):
        app._invoke("status", {"repo_id": "repo-1", "work_item_id": "8", "budget_id": "bud-1"}, context)


def test_wrong_authority_is_rejected_at_owner_boundary():
    app = BudgetApplication(Store, resolver)
    context = Context(identity=Identity(authorities=frozenset({"budget:read"})))
    with pytest.raises(PermissionError, match="budget:limit-set"):
        app._invoke("create", {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD",
                                "limit": "1", "idempotency_key": "budget-key-1"}, context)


def test_catalog_uses_distinct_authorities_and_versioned_owner_names():
    specs = {row["name"]: row for row in catalog_operation_specs()}
    assert len(specs) == 9
    assert specs["budget.commitment.create-v1"]["required_authority"] == "budget:limit-set"
    assert specs["budget.cost.record-cost-v1"]["required_authority"] == "budget:cost-report"
    assert specs["budget.reservation.reserve-v1"]["required_authority"] == "budget:reserve"
    assert specs["budget.reservation.mark-finished-v1"]["required_authority"] == "budget:reserve"
    assert specs["budget.commitment.status-v1"]["required_authority"] == "budget:read"
    receipt = specs["budget.reservation.operation-receipt-v1"]
    assert (receipt["required_authority"], receipt["execution_semantics"], receipt["idempotency"]) == (
        "budget:read", "read", "not-allowed")


def test_dsn_application_defaults_to_the_budget_migration_schema():
    import inspect
    assert inspect.signature(BudgetApplication.from_dsn).parameters["schema"].default == "commitment"


def test_real_catalog_registration_and_invocation_validates_inputs_outputs_and_context_key(bench):
    from vuoro_service.catalog import CatalogRegistry, InvocationInputValidationError, OperationRejectedError
    from vuoro_service.identity import Identity, InvocationContext
    from vuoro_service.contracts import OperationDefinition

    def owner(**claims):
        return OwnerScope(**{key: claims[key] for key in ("workspace_id", "principal_id", "repo_id", "work_item_id", "attempt_id")})

    app = BudgetApplication(lambda: bench.new_store(), owner)
    registry = CatalogRegistry()
    register_budget_catalog(registry, app, operation_definition_factory=OperationDefinition,
                            operation_rejected_factory=OperationRejectedError)
    assert len(registry.catalog().operations) == 9
    create_name = "budget.commitment.create-v1"
    spec = next(row for row in registry.catalog().operations if row.name == create_name)
    assert "idempotency_key" not in spec.input_schema["properties"]
    identity = Identity(actor="agent-1", environment="test", authorities=frozenset({"budget:limit-set", "budget:read"}),
                        repo_ids=frozenset({"repo-1"}), workspace_id="ws-1", principal_id="test:agent:1")
    def context(key, authority="budget:limit-set"):
        return InvocationContext(identity=replace(identity, authorities=frozenset({authority})),
            request_id="request-1", basis_revision=None, catalog_revision=registry.revision,
            idempotency_requirement="required" if key else "not-allowed", idempotency_key=key, repo_id="repo-1")

    created = awaitable(registry.invoke(registry.get(create_name),
        {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD", "limit": "100"}, context("envelope-key-1")))
    assert created["budget_id"] and created["replayed"] is False
    replay = awaitable(registry.invoke(registry.get(create_name),
        {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD", "limit": "100"}, context("envelope-key-1")))
    assert replay["budget_id"] == created["budget_id"] and replay["replayed"] is True
    with pytest.raises(InvocationInputValidationError):
        awaitable(registry.invoke(registry.get(create_name),
            {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD", "limit": "100", "idempotency_key": "other-key"}, context("envelope-key-1")))
    from budget_fixtures import attempt
    with pytest.raises(InvocationInputValidationError):
        awaitable(registry.invoke(registry.get("budget.reservation.reserve-v1"),
            {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"], "attempt_id": attempt(1),
             "provider": "anthropic", "route": "messages-api", "amount": "80", "run_id": "run_claimed"},
            context("reserve-key-1", "budget:reserve")))
    held = awaitable(registry.invoke(registry.get("budget.reservation.reserve-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"], "attempt_id": attempt(1),
         "run_id": "run_00000000000000000000000001", "provider": "anthropic", "route": "messages-api", "amount": "80"}, context("reserve-key-1", "budget:reserve")))
    receipt_name = "budget.reservation.operation-receipt-v1"
    receipt_args = {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"],
                    "attempt_id": attempt(1), "run_id": "run_00000000000000000000000001",
                    "operation": "reserve", "operation_key": "reserve-key-1"}
    assert awaitable(registry.invoke(registry.get(receipt_name), receipt_args, context(None, "budget:read"))) == {
        "state": "confirmed", "operation": "reserve", "reservation_id": held["reservation_id"],
        "current_phase": "held", "cancel_requested": False}
    with pytest.raises(OperationRejectedError) as unknown:
        awaitable(registry.invoke(registry.get(receipt_name), {**receipt_args, "operation_key": "missing-key"}, context(None, "budget:read")))
    assert unknown.value.http_status == 404
    awaitable(registry.invoke(registry.get("budget.commitment.set-limit-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"], "limit": "50", "expected_revision": "2"},
        context("lower-limit-key-1")))
    status = awaitable(registry.invoke(registry.get("budget.commitment.status-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"]}, context(None, "budget:read")))
    assert status["available"] == "-30" and status["over_limit"] == "30"
    assert status["reservations"][0]["reservation_id"] == held["reservation_id"]
    assert status["commitment"] == {"repo_id": "repo-1", "work_item_id": "7"}
    assert set(status["residual_exposure"]) == {"unbilled_holds", "beyond_reservations_known", "beyond_reservations_unknown", "overdue_bills"}
    awaitable(registry.invoke(registry.get("budget.reservation.mark-dispatched-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "attempt_id": attempt(1), "run_id": "run_00000000000000000000000001", "reservation_id": held["reservation_id"]},
        context("dispatch-key-1", "budget:reserve")))
    dispatch_receipt_args = {**receipt_args, "operation": "mark-dispatched", "operation_key": "dispatch-key-1",
                             "reservation_id": held["reservation_id"]}
    assert awaitable(registry.invoke(registry.get(receipt_name), dispatch_receipt_args, context(None, "budget:read"))) == {
        "state": "confirmed", "operation": "mark-dispatched", "reservation_id": held["reservation_id"],
        "current_phase": "dispatched", "cancel_requested": False}
    awaitable(registry.invoke(registry.get("budget.reservation.mark-finished-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "attempt_id": attempt(1), "run_id": "run_00000000000000000000000001", "reservation_id": held["reservation_id"], "provider_end": "completed"},
        context("finish-key-1", "budget:reserve")))
    awaitable(registry.invoke(registry.get("budget.cost.record-cost-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"], "attempt_id": attempt(1),
         "provider": "anthropic", "report_ref": "report-1", "basis": "billed", "amount": "75", "currency": "USD",
         "final": True, "evidence_ref": "evidence-1", "revision": 1, "reservation_id": held["reservation_id"]},
        context("cost-key-1", "budget:cost-report")))
    awaitable(registry.invoke(registry.get("budget.reservation.cancel-v1"),
        {"repo_id": "repo-1", "work_item_id": "7", "attempt_id": attempt(1), "run_id": "run_00000000000000000000000001", "reservation_id": held["reservation_id"]},
        context("cancel-key-1", "budget:reserve")))
    with pytest.raises(OperationRejectedError) as denied:
        awaitable(registry.invoke(registry.get("budget.commitment.status-v1"),
            {"repo_id": "repo-1", "work_item_id": "7", "budget_id": created["budget_id"]}, context(None, "budget:cost-report")))
    assert denied.value.http_status == 403

    async def post_service_invocation():
        import httpx
        from vuoro_service.app import ServiceSettings, create_app
        from vuoro_service.identity import StaticBearerIdentityResolver

        service = create_app(
            settings=ServiceSettings(environment_name="test", environment_class="development",
                                     compatibility_state="compatible"),
            registry=registry,
            identity_resolver=StaticBearerIdentityResolver({"budget-token": identity}),
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url="http://test") as client:
            response = await client.post("/api/invoke/v1",
                headers={"Authorization": "Bearer budget-token", "X-Vuoro-Client-Protocol": "1"},
                json={"schema_version": "invocation/v1", "request_id": "http-budget-create",
                      "operation": create_name, "catalog_revision": registry.revision,
                      "idempotency_key": "http-envelope-key-1", "repo_id": "repo-1",
                      "arguments": {"repo_id": "repo-1", "work_item_id": "8", "currency": "USD", "limit": "7"}})
            observed = await client.post("/api/invoke/v1",
                headers={"Authorization": "Bearer budget-token", "X-Vuoro-Client-Protocol": "1"},
                json={"schema_version": "invocation/v1", "request_id": "http-budget-receipt",
                      "operation": receipt_name, "catalog_revision": registry.revision, "repo_id": "repo-1",
                      "arguments": dispatch_receipt_args})
            assert observed.status_code == 200
            assert observed.json()["result"]["current_phase"] == "finished"
            assert observed.json()["result"]["cancel_requested"] is True
        assert response.status_code == 200
        assert response.json()["status"] == "accepted"
        assert response.json()["result"]["revision"] == "1"

    awaitable(post_service_invocation())
