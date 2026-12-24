"""Startup only reads, DDL is explicit, and the runtime role can do its job and nothing more."""

from __future__ import annotations

import json
from decimal import Decimal

import psycopg
import pytest
from vuoro_schema_runtime import SchemaCompatibilityError

from budget_fixtures import CALLER, attempt, pg_conn, pg_dsn, schema  # noqa: F401  (fixtures)
from vuoro_budget import migrations, BudgetStore, compatibility, migrate_schema, runtime_grants
from vuoro_budget.cli import main


def test_startup_refuses_an_unmigrated_schema_and_creates_nothing(pg_conn, schema):
    with pytest.raises(SchemaCompatibilityError):
        BudgetStore(pg_conn, schema=schema)
    assert pg_conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0] is None


def test_migrate_is_explicit_idempotent_and_detects_drift(pg_dsn, pg_conn, schema, capsys):
    argv = ["--dsn", pg_dsn, "--schema", schema]
    assert main(["check", *argv]) == 2
    assert main(["migrate", *argv]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["applied_versions"] == [1]
    assert migrate_schema(pg_conn, schema).applied_versions == ()
    assert main(["check", *argv]) == 0
    pg_conn.execute(f"UPDATE \"{schema}\".schema_migration SET sha256 = 'x'")
    assert "migration_ledger_drift" in compatibility(pg_conn, schema).reasons
    with pytest.raises(SchemaCompatibilityError):
        BudgetStore(pg_conn, schema=schema)


def test_a_migration_whose_connection_dies_leaves_nothing_and_can_be_repeated(pg_dsn, pg_conn, schema, monkeypatch):
    render = migrations.render_schema_sql
    monkeypatch.setattr(migrations, "render_schema_sql",
                        lambda sql, name: render(sql, name) + "\nSELECT pg_terminate_backend(pg_backend_pid());")
    with psycopg.connect(pg_dsn, autocommit=True) as doomed, pytest.raises(psycopg.OperationalError):
        migrate_schema(doomed, schema)
    assert pg_conn.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0] is None
    monkeypatch.undo()
    assert migrate_schema(pg_conn, schema).applied_versions == (1,)


def test_runtime_role_runs_every_operation_without_ddl_or_rewriting_history(pg_dsn, pg_conn, schema):
    role = f"{schema}_rt"
    migrate_schema(pg_conn, schema)
    pg_conn.execute(f'CREATE ROLE "{role}" LOGIN')
    for statement in runtime_grants(role, schema):
        pg_conn.execute(statement)
    try:
        with psycopg.connect(pg_dsn, user=role, autocommit=True) as conn:
            store = BudgetStore(conn, schema=schema, runtime_role=role)
            budget = store.create_budget(CALLER, repo_id="r", work_item_id=1, currency="USD", limit=Decimal(5),
                                         idempotency_key="runtime-1")["budget_id"]
            store.set_limit(CALLER, budget, limit=Decimal(6), expected_revision=1, idempotency_key="runtime-2")
            held = store.reserve(CALLER, budget, attempt_id=attempt(1), provider="anthropic", route="messages-api",
                                 amount=Decimal(1), run_id="run_00000000000000000000000001", idempotency_key="runtime-3")["reservation_id"]
            store.mark_dispatched(CALLER, held, idempotency_key="runtime-4")
            observed = store.operation_receipt(CALLER, operation="mark-dispatched", operation_key="runtime-4",
                budget_id=budget, repo_id="r", work_item_id=1, run_id="run_00000000000000000000000001",
                attempt_id=attempt(1), reservation_id=held)
            assert observed == {"state": "confirmed", "operation": "mark-dispatched", "reservation_id": held,
                                "current_phase": "dispatched", "cancel_requested": False}
            store.cancel(CALLER, held, idempotency_key="runtime-5")
            store.mark_finished(CALLER, held, provider_end="cancelled", idempotency_key="runtime-6")
            store.record_cost(CALLER, budget, provider="anthropic", report_ref="b", basis="billed", currency="USD",
                              amount=Decimal(1), final=True, evidence_ref="e", idempotency_key="runtime-7",
                              reservation_id=held)
            assert store.status(CALLER, budget)["available"] == "5"
            for forbidden in ("CREATE TABLE {s}.x (a int)", "ALTER TABLE {s}.budget ADD COLUMN a int",
                              "DELETE FROM {s}.reservation", "UPDATE {s}.cost_report SET amount = 0",
                              "DELETE FROM {s}.cost_report", "UPDATE {s}.operation SET result = '{{}}'",
                              "UPDATE {s}.schema_version SET version = 2"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(forbidden.format(s=f'"{schema}"'))
    finally:
        pg_conn.execute(f'DROP OWNED BY "{role}"')
        pg_conn.execute(f'DROP ROLE "{role}"')


def test_configured_runtime_role_is_rejected_when_it_can_run_ddl(pg_conn, schema):
    migrate_schema(pg_conn, schema)
    report = compatibility(pg_conn, schema, runtime_role="postgres")
    assert not report.compatible
    assert "runtime_role_has_ddl_capability" in report.reasons
