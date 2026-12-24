"""Exact committed owner-key lookups; absence cannot prove refusal."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event

import pytest
from vuoro_budget import BudgetError, Caller
from budget_fixtures import CALLER, attempt, bench, pg_conn, pg_dsn, schema  # noqa: F401

RUN = "run_00000000000000000000000001"


def selectors(budget):
    return {"budget_id": budget, "repo_id": "repo-1", "work_item_id": 7,
            "attempt_id": attempt(1), "run_id": RUN}


def reserve(store, budget, key):
    return store.reserve(CALLER, budget, attempt_id=attempt(1), run_id=RUN,
                         provider="anthropic", route="messages-api", amount=Decimal("12.50"),
                         idempotency_key=key)


def receipt(store, budget, key, *, operation="reserve", reservation_id=None, caller=CALLER, **changes):
    args = {**selectors(budget), "operation": operation, "operation_key": key,
            "reservation_id": reservation_id, **changes}
    return store.operation_receipt(caller, **args)


def not_found(call):
    with pytest.raises(BudgetError) as raised:
        call()
    assert raised.value.code == "not-found"
    assert raised.value.message == "no exact committed budget operation receipt"


def test_exact_receipts_confirm_original_reserve_and_mark_without_mutation(bench):
    budget = bench.budget(work_item_id=7)
    store = bench.store
    key, mark_key = "receipt-reserve-key", "receipt-dispatch-key"
    not_found(lambda: receipt(store, budget, key))
    held = reserve(store, budget, key)
    reservation = held["reservation_id"]
    assert reserve(store, budget, key)["reservation_id"] == reservation
    before = store.status(CALLER, budget)
    for _ in range(2):
        assert receipt(store, budget, key) == {"state": "confirmed", "operation": "reserve", "reservation_id": reservation,
                                                    "current_phase": "held", "cancel_requested": False}
    assert store.status(CALLER, budget) == before
    not_found(lambda: receipt(store, budget, mark_key, operation="mark-dispatched", reservation_id=reservation))
    store.mark_dispatched(CALLER, reservation, idempotency_key=mark_key)
    before = store.status(CALLER, budget)
    assert receipt(store, budget, mark_key, operation="mark-dispatched", reservation_id=reservation) == {
        "state": "confirmed", "operation": "mark-dispatched", "reservation_id": reservation,
        "current_phase": "dispatched", "cancel_requested": False}
    assert store.status(CALLER, budget) == before
    store.mark_finished(CALLER, reservation, provider_end="completed", idempotency_key="receipt-finish-key")
    # The committed mark remains observable after a distinct owner transition.
    finished = receipt(store, budget, mark_key, operation="mark-dispatched", reservation_id=reservation)
    assert finished["state"] == "confirmed" and finished["current_phase"] == "finished"


def test_wrong_scope_operation_key_and_reservation_are_uniformly_unknown(bench):
    budget = bench.budget(work_item_id=7)
    store = bench.store
    key, mark_key = "receipt-reserve-key", "receipt-dispatch-key"
    first = reserve(store, budget, key)["reservation_id"]
    second = reserve(store, budget, "receipt-other-key")["reservation_id"]
    store.mark_dispatched(CALLER, first, idempotency_key=mark_key)
    for changes in ({"repo_id": "repo-other"}, {"work_item_id": 8}, {"run_id": "run_00000000000000000000000002"},
                    {"attempt_id": attempt(2)}, {"reservation_id": second}, {"caller": Caller("ws-2", "agent-1")},
                    {"caller": Caller("ws-1", "other-agent")}, {"operation": "mark-dispatched", "reservation_id": first}):
        not_found(lambda: receipt(store, budget, key, **changes))
    not_found(lambda: receipt(store, "some-other-budget", key))
    not_found(lambda: receipt(store, budget, "receipt-unknown-key"))
    not_found(lambda: receipt(store, budget, mark_key, operation="mark-dispatched", reservation_id=second))
    not_found(lambda: receipt(store, budget, mark_key))
    with pytest.raises(BudgetError) as denied:
        receipt(store, budget, mark_key, operation="mark-dispatched")
    assert denied.value.code == "invalid-argument"
    with pytest.raises(BudgetError) as ambiguous:
        receipt(store, budget, "vk1:" + "a" * 64)
    assert ambiguous.value.code == "invalid-argument"


def test_uncommitted_reservation_journal_is_unknown_then_exactly_confirmed(bench):
    budget = bench.budget(work_item_id=7)
    key = "receipt-in-flight-key"
    writer = bench.new_store(clock=bench.clock)
    entered, release = Event(), Event()
    original = writer._exec

    def pause_after_journal(cur, sql, args):
        original(cur, sql, args)
        if "INSERT INTO {s}.operation" in sql:
            entered.set()
            assert release.wait(5)

    writer._exec = pause_after_journal
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reserve, writer, budget, key)
        try:
            assert entered.wait(5)
            # MVCC observation returns no proof while the writer is running.
            not_found(lambda: receipt(bench.store, budget, key))
        finally:
            release.set()
        original_result = future.result(5)
    assert receipt(bench.store, budget, key)["reservation_id"] == original_result["reservation_id"]
    assert len(bench.store.status(CALLER, budget)["reservations"]) == 1


def test_original_receipt_reports_current_expiry_and_cancellation(bench):
    budget = bench.budget(work_item_id=7)
    store = bench.store
    key = "receipt-expired-reserve"
    reserve(store, budget, key)
    before_revision = store.status(CALLER, budget)["revision"]
    bench.clock.advance(901)
    expired = receipt(store, budget, key)
    assert expired["state"] == "confirmed" and expired["current_phase"] == "expired"
    assert expired["cancel_requested"] is False
    assert store.status(CALLER, budget)["revision"] == before_revision
    second = reserve(store, budget, "receipt-cancel-reserve")["reservation_id"]
    store.mark_dispatched(CALLER, second, idempotency_key="receipt-cancel-mark")
    store.cancel(CALLER, second, idempotency_key="receipt-cancel-op")
    cancelled = receipt(store, budget, "receipt-cancel-mark", operation="mark-dispatched", reservation_id=second)
    assert cancelled["state"] == "confirmed" and cancelled["current_phase"] == "dispatched"
    assert cancelled["cancel_requested"] is True


def test_direct_envelope_key_is_stable_and_transformed_namespace_is_ambiguous(bench):
    from hashlib import sha256
    from types import SimpleNamespace
    from vuoro_budget.vuoro_adapter import store_idempotency_key
    key = "dispatch_" + "a" * 64 + "_reserve"
    assert store_idempotency_key(SimpleNamespace(idempotency_key=key)) == key
    noncanonical = "original key with spaces"
    transformed = "vk1:" + sha256(noncanonical.encode("utf-8")).hexdigest()
    assert store_idempotency_key(SimpleNamespace(idempotency_key=noncanonical)) == transformed
    assert store_idempotency_key(SimpleNamespace(idempotency_key=transformed)) == transformed
    for original in (noncanonical, transformed):
        with pytest.raises(BudgetError) as rejected:
            receipt(bench.store, bench.budget(work_item_id=7 if original == noncanonical else 8), original)
        assert rejected.value.code == "invalid-argument"


def test_receipt_against_real_sprintctl_owner_work_application(bench, pg_dsn):
    """Use the pinned Sprintctl release when present in the integration environment."""
    import os
    import uuid
    from dataclasses import replace
    from psycopg.rows import dict_row
    import psycopg
    try:
        from sprintctl import pg, pg_migrations
        from sprintctl.application import WorkApplication
    except ImportError:
        if os.environ.get("VUORO_BUDGET_REQUIRE_SPRINTCTL") == "1":
            pytest.fail("the pinned Sprintctl owner source or wheel is required for this integration check")
        pytest.skip("pinned Sprintctl adapter is not installed for the cross-owner integration check")
    from vuoro_budget.vuoro_adapter import BudgetApplication, SprintctlOwnerResolver
    from vuoro_service.identity import Identity, InvocationContext

    owner_schema = "budget_receipt_owner_" + uuid.uuid4().hex[:12]
    with psycopg.connect(pg_dsn, row_factory=dict_row) as connection:
        with connection.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{owner_schema}"')
            cur.execute(f'SET search_path TO "{owner_schema}"')
        connection.commit()
        try:
            work_store = pg.PgStore(conn=connection, repo_id="repo-1")
            pg_migrations.migrate_schema(work_store)
            sprint = pg.create_sprint(work_store, "Receipt fixture", "Goal", "2026-01-01", "2026-12-31", "active")
            track = pg.get_or_create_track(work_store, sprint, "receipt-test")
            item = pg.create_work_item(work_store, sprint, track, "Fixture item")
            work = WorkApplication.postgres(work_store)
            identity = Identity(actor="receipt-test", environment="test", repo_ids=frozenset({"repo-1"}),
                workspace_id="ws-1", principal_id="issuer:subject:0", principal_epoch=0,
                invocation_id="inv_00000000000000000000000001", attempt_id=attempt(1),
                client_id="client-1", grant_id="grant-1", authorities=frozenset({
                    "work:read", "work:evidence", "work:claim", "budget:read", "budget:reserve", "budget:limit-set"}))
            def context(key=None, identity=identity):
                return InvocationContext(identity=identity, request_id="receipt-fixture", basis_revision=None,
                    catalog_revision="fixture", idempotency_requirement="required" if key else "not-allowed",
                    idempotency_key=key, repo_id="repo-1")
            registration = work.invoke("work.run.register-correlated-v1", {
                "harness_id": "test-harness", "harness_build": "build-1", "model_id": "model-1", "recipe_id": "recipe-1",
                "observed_profile": {"instruction_digest": "sha256:" + "a" * 64, "skill_digests": []},
                "idempotency_key": "work-run-receipt-fixture"}, context("work-run-receipt-fixture"))
            run_id = registration["run"]["run_id"]
            work.invoke("work.lease.acquire-v1", {"item_id": item, "run_id": run_id,
                "idempotency_key": "work-lease-receipt-fixture"}, context("work-lease-receipt-fixture"))
            app = BudgetApplication(lambda: bench.new_store(clock=bench.clock), SprintctlOwnerResolver(work))
            work_args = {"repo_id": "repo-1", "work_item_id": str(item)}
            created = app._invoke("create", {**work_args, "currency": "USD", "limit": "100"}, context("budget-create-receipt"))
            args = {**work_args, "budget_id": created["budget_id"], "attempt_id": identity.attempt_id, "run_id": run_id}
            key = "dispatch_" + "a" * 64 + "_reserve"
            mark_key = "dispatch_" + "b" * 64 + "_dispatch"
            receipt_args = {**args, "operation": "reserve", "operation_key": key}
            not_found(lambda: app._invoke("operation-receipt", receipt_args, context()))
            held = app._invoke("reserve", {**args, "provider": "anthropic", "route": "messages-api", "amount": "10"}, context(key))
            reservation = held["reservation_id"]
            assert app._invoke("operation-receipt", receipt_args, context()) == {
                "state": "confirmed", "operation": "reserve", "reservation_id": reservation,
                "current_phase": "held", "cancel_requested": False}
            mark_args = {**work_args, "attempt_id": identity.attempt_id, "run_id": run_id, "reservation_id": reservation}
            app._invoke("mark-dispatched", mark_args, context(mark_key))
            dispatch_args = {**args, "operation": "mark-dispatched", "operation_key": mark_key, "reservation_id": reservation}
            assert app._invoke("operation-receipt", dispatch_args, context()) == {
                "state": "confirmed", "operation": "mark-dispatched", "reservation_id": reservation,
                "current_phase": "dispatched", "cancel_requested": False}
            not_found(lambda: app._invoke("operation-receipt", {**receipt_args, "operation_key": "unknown-receipt-key"}, context()))
            with pytest.raises(PermissionError):
                app._invoke("operation-receipt", {**receipt_args, "run_id": "run_00000000000000000000000000"}, context())
            with pytest.raises(PermissionError):
                app._invoke("operation-receipt", receipt_args, context(identity=replace(identity, attempt_id=attempt(2))))
            with pytest.raises(PermissionError):
                app._invoke("operation-receipt", receipt_args, context(identity=replace(identity, principal_id="issuer:other:0")))
            current = work.invoke("work.lease.read-v1", {"item_id": item}, context())
            lease_id = current["current_lease"]["lease_id"]
            work.invoke("work.lease.complete-v1", {"lease_id": lease_id, "run_id": run_id, "outcome": "succeeded",
                "summary": "fixture complete", "payload": {}, "checks": [{"name": "fixture", "status": "passed"}],
                "idempotency_key": "work-lease-receipt-completed"}, context("work-lease-receipt-completed"))
            with pytest.raises(PermissionError):
                app._invoke("operation-receipt", dispatch_args, context())
        finally:
            connection.rollback()
            with connection.cursor() as cur:
                cur.execute("SET search_path TO public")
                cur.execute(f'DROP SCHEMA IF EXISTS "{owner_schema}" CASCADE')
            connection.commit()
