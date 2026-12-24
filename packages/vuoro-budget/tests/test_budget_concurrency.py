"""Atomic reservation on PostgreSQL, with separate operating-system processes and connections."""

from __future__ import annotations

import multiprocessing
import threading
import time
from decimal import Decimal

import psycopg
import pytest

from budget_fixtures import CALLER, attempt, bench, pg_conn, pg_dsn, schema  # noqa: F401  (fixtures)
from vuoro_budget import BudgetError, BudgetStore


def _worker(dsn, schema, budget, n, amount, key, isolation, barrier, results):
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(f"SET default_transaction_isolation = '{isolation}'")
            store = BudgetStore(conn, schema=schema)
            barrier.wait(90)
            answer = store.reserve(CALLER, budget, attempt_id=attempt(n), provider="anthropic", route="messages-api",
                                   amount=Decimal(amount), idempotency_key=key)
            results.put(("ok", answer["reservation_id"], answer["replayed"]))
    except BudgetError as exc:
        results.put((exc.code, None, None))
    except Exception as exc:  # a crash must fail the test, not hang it
        results.put((repr(exc), None, None))


def race(bench, budget, amount, count, key=None, isolation="read committed"):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(count), ctx.Queue()
    workers = [ctx.Process(target=_worker, args=(bench.dsn, bench.schema, budget, 1 if key else n, amount,
                                                 key or f"race-key-{n}", isolation, barrier, results))
               for n in range(count)]
    for worker in workers:
        worker.start()
    answers = [results.get(timeout=120) for _ in workers]
    for worker in workers:
        worker.join(30)
    return answers


def test_concurrent_attempts_do_not_each_get_the_full_budget(bench):
    budget = bench.budget("100")
    answers = race(bench, budget, "100", 8)
    assert sorted(code for code, *_ in answers) == ["insufficient-headroom"] * 7 + ["ok"]
    status = bench.new_store().status(CALLER, budget)
    assert (status["committed"], status["available"], len(status["reservations"])) == ("100", "0", 1)


@pytest.mark.parametrize("isolation", ["read committed", "repeatable read", "serializable"])
def test_concurrent_partial_reservations_never_exceed_the_limit(bench, isolation):
    """Whatever the session default is, exactly as many holds fit as the limit allows."""
    budget = bench.budget("100")
    answers = race(bench, budget, "30", 10, isolation=isolation)
    assert sorted(code for code, *_ in answers) == ["insufficient-headroom"] * 7 + ["ok"] * 3
    assert bench.new_store().status(CALLER, budget)["available"] == "10"


def test_concurrent_retries_with_one_key_hold_the_money_once(bench):
    budget = bench.budget("100")
    answers = race(bench, budget, "40", 6, key="same-key-1")
    assert {code for code, *_ in answers} == {"ok"}
    assert len({reservation for _, reservation, _ in answers}) == 1
    assert sorted(replayed for *_, replayed in answers) == [False] + [True] * 5
    assert bench.new_store().status(CALLER, budget)["committed"] == "40"


def _blocked(bench, call):
    """Run ``call`` while another transaction holds the budget row, and prove it waits for it."""
    outcome = []

    def run():
        try:
            outcome.append(call())
        except BudgetError as exc:
            outcome.append(exc)

    with psycopg.connect(bench.dsn) as other:
        other.execute(f'SELECT 1 FROM "{bench.schema}".budget FOR UPDATE')
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(0.5)
        assert thread.is_alive(), "the operation did not wait for the budget lock"
        yield other
    thread.join(30)
    yield outcome[0]


def test_a_dispatch_that_waited_sees_the_cancellation_that_won(bench):
    budget = bench.budget()
    held = bench.reserve(budget)
    steps = _blocked(bench, lambda: bench.store.mark_dispatched(CALLER, held, idempotency_key=bench.key()))
    winner = next(steps)
    winner.execute(f"UPDATE \"{bench.schema}\".reservation SET phase='released', cancel_state='before_dispatch', "
                   "cancel_requested_at=now()")
    winner.commit()
    refused = next(steps)
    assert isinstance(refused, BudgetError) and refused.details["phase"] == "released"


def test_a_cancellation_that_waited_sees_the_dispatch_that_won(bench):
    budget = bench.budget()
    held = bench.reserve(budget)
    steps = _blocked(bench, lambda: bench.cancel(held))
    winner = next(steps)
    winner.execute(f"UPDATE \"{bench.schema}\".reservation SET phase='dispatched', dispatched_at=now()")
    winner.commit()
    answer = next(steps)
    assert answer["cancellation"]["state"] == "in_flight" and answer["committed"] == "10"


def test_expiry_is_judged_after_the_wait_for_the_lock_not_before(bench):
    budget = bench.budget()
    store = bench.new_store()  # the database clock
    held = store.reserve(CALLER, budget, attempt_id=attempt(1), provider="anthropic", route="messages-api",
                         amount=Decimal(10), hold_seconds=2, idempotency_key=bench.key())["reservation_id"]
    steps = _blocked(bench, lambda: store.mark_dispatched(CALLER, held, idempotency_key=bench.key()))
    winner = next(steps)
    time.sleep(2.5)  # the hold lapses while the dispatch waits
    winner.commit()
    refused = next(steps)
    assert isinstance(refused, BudgetError) and refused.details["phase"] == "expired"


def test_one_provider_report_cannot_be_recorded_in_two_budgets_at_once(bench):
    first, second = bench.budget(work_item_id=1), bench.budget(work_item_id=2)
    outcomes = {}

    def record(name, budget, revision):
        store = bench.new_store()
        try:
            outcomes[name] = store.record_cost(
                CALLER, budget, provider="anthropic", report_ref="bill-1", basis="billed", amount=Decimal(5),
                currency="USD", final=True, evidence_ref="synthetic", revision=revision,
                idempotency_key=f"report-{name}")
        except BudgetError as exc:
            outcomes[name] = exc

    with psycopg.connect(bench.dsn) as other:
        other.execute(f'SELECT 1 FROM "{bench.schema}".budget WHERE budget_id=%s FOR UPDATE', (first,))
        one = threading.Thread(target=record, args=("first", first, 1))
        two = threading.Thread(target=record, args=("second", second, 2))
        one.start()
        one.join(0.7)
        two.start()
        two.join(0.7)
        # The second budget is free: only the report itself can hold this up.
        waited = two.is_alive()
        other.commit()
        one.join(30)
        two.join(30)
    assert waited
    assert outcomes["first"]["duplicate"] is False
    assert outcomes["second"].code == "cost-report-conflict"


def test_two_attempts_cannot_open_two_budgets_for_one_commitment(bench):
    first = bench.budget("100")
    with pytest.raises(BudgetError) as refused:
        bench.budget("100")
    assert refused.value.code == "budget-exists" and refused.value.details["budget_id"] == first
