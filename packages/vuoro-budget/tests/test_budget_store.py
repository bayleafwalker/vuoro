"""Reservations, cost reports, cancellation and residual exposure on PostgreSQL."""

from __future__ import annotations

from decimal import Decimal

import copy
import json
from importlib.resources import files

import psycopg
import pytest

from budget_fixtures import CALLER, attempt, bench, pg_conn, pg_dsn, schema  # noqa: F401  (fixtures)
from vuoro_budget import BudgetError, BudgetStore, Caller, Enforcement
from vuoro_budget.inventory import parse_inventory
from vuoro_evidence.experiment import OutcomeObservation


def refused(code, call, *args, **kwargs):
    with pytest.raises(BudgetError) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code
    return caught.value


# -- reservations -----------------------------------------------------------


def test_over_reservation_is_refused_and_leaves_no_trace(bench):
    budget = bench.budget("100")
    bench.reserve(budget, "60", 1)
    before = bench.status(budget)
    error = refused("insufficient-headroom", bench.reserve, budget, "40.000000000001", 2)
    assert error.details == {"available": "40", "requested": "40.000000000001"}
    assert bench.status(budget) == before
    bench.reserve(budget, "40", 2)
    assert bench.status(budget)["admission"] == "exhausted"


def test_replay_after_a_lost_response_returns_the_same_hold(bench):
    budget = bench.budget("100")
    ask = {"attempt_id": attempt(1), "provider": "anthropic", "route": "messages-api",
           "idempotency_key": "lost-reply-1"}
    first = bench.store.reserve(CALLER, budget, amount=Decimal("60"), **ask)
    # The retry comes over a new connection, and 60.0 is the same amount.
    again = bench.new_store(clock=bench.clock).reserve(CALLER, budget, amount=Decimal("60.0"), **ask)
    assert again == {**first, "replayed": True}
    assert bench.status(budget)["committed"] == "60"
    refused("idempotency-conflict", bench.store.reserve, CALLER, budget, amount=Decimal("61"), **ask)


def test_a_refusal_is_not_replayed_once_headroom_returns(bench):
    budget = bench.budget("100")
    blocker = bench.reserve(budget, "100", 1)
    ask = {"attempt_id": attempt(2), "provider": "anthropic", "route": "messages-api", "amount": Decimal(10),
           "idempotency_key": "try-again-1"}
    refused("insufficient-headroom", bench.store.reserve, CALLER, budget, **ask)
    bench.cancel(blocker)
    assert bench.store.reserve(CALLER, budget, **ask)["replayed"] is False


def test_a_replayed_dispatch_is_marked_and_a_second_dispatch_is_refused(bench):
    held = bench.reserve(bench.budget())
    assert bench.store.mark_dispatched(CALLER, held, idempotency_key="dispatch-1")["replayed"] is False
    assert bench.store.mark_dispatched(CALLER, held, idempotency_key="dispatch-1")["replayed"] is True
    refused("state-conflict", bench.store.mark_dispatched, CALLER, held, idempotency_key="dispatch-2")


def test_an_undispatched_hold_expires_and_cannot_be_revived(bench):
    budget = bench.budget("100")
    held = bench.reserve(budget, "100", 1, hold_seconds=60)
    bench.clock.advance(59)
    refused("insufficient-headroom", bench.reserve, budget, "1", 2)
    bench.clock.advance(1)
    assert (bench.status(budget)["available"], bench.row(budget, held)["phase"]) == ("100", "expired")
    refused("state-conflict", bench.store.mark_dispatched, CALLER, held, idempotency_key=bench.key())
    bench.reserve(budget, "100", 2)
    # The money is promised to attempt 2 now; a clock step back must not return it to attempt 1.
    bench.clock.advance(-30)
    refused("state-conflict", bench.store.mark_dispatched, CALLER, held, idempotency_key=bench.key())
    assert bench.status(budget)["committed"] == "100"


def test_dispatched_work_never_expires(bench):
    budget = bench.budget("100")
    bench.dispatched(budget, "100", hold_seconds=60)
    bench.clock.advance(86_400 * 30)
    assert bench.status(budget)["available"] == "0"
    refused("insufficient-headroom", bench.reserve, budget, "1", 2)


def test_limit_changes_are_revision_checked_and_never_cut_holds(bench):
    budget = bench.budget("100")
    bench.dispatched(budget, "80")
    revision = bench.status(budget)["revision"]
    refused("stale-revision", bench.store.set_limit, CALLER, budget, limit=Decimal(50), expected_revision=1,
            idempotency_key=bench.key())
    bench.store.set_limit(CALLER, budget, limit=Decimal(50), expected_revision=revision, idempotency_key=bench.key())
    status = bench.status(budget)
    assert (status["committed"], status["available"], status["over_limit"]) == ("80", "-30", "30")


def test_another_workspace_cannot_see_or_use_the_budget(bench):
    budget = bench.budget()
    held = bench.reserve(budget)
    other = Caller("ws-2", "agent-1")
    refused("not-found", bench.store.status, other, budget)
    absent = "rsv_" + "0" * 32
    for call in (bench.store.cancel, bench.store.mark_dispatched):
        theirs = refused("not-found", call, other, held, idempotency_key=bench.key())
        nobodys = refused("not-found", call, other, absent, idempotency_key=bench.key())
        # The answer must not tell a stranger that the reservation exists.
        assert (str(theirs), theirs.details) == (str(nobodys), nobodys.details)


@pytest.mark.parametrize("spelling", ["repo-1 ", " repo-1", "repo-1\n", "repo-1\u00a0", "Repo-1", "repo\u20101",
                                      "repo-1\u200b"])
def test_another_spelling_of_a_repository_cannot_open_a_second_budget(bench, pg_conn, spelling):
    bench.budget()
    ask = {"work_item_id": 1, "currency": "USD", "limit": Decimal(100)}
    refused("invalid-argument", bench.store.create_budget, CALLER, repo_id=spelling, idempotency_key=bench.key(), **ask)
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(f'UPDATE "{bench.schema}".budget SET repo_id=%s', (spelling,))


def test_identifiers_with_surrounding_space_are_refused(bench):
    budget = bench.budget()
    refused("invalid-argument", bench.store.create_budget, Caller("ws-1 ", "agent-1"), repo_id="repo-1",
            work_item_id=1, currency="USD", limit=Decimal(1), idempotency_key=bench.key())
    bench.bill(budget, None, "5", "bill-1")
    refused("invalid-argument", bench.bill, budget, None, "5", "bill-1 ")


@pytest.mark.parametrize("change", [
    {"amount": Decimal("NaN")}, {"amount": Decimal("Infinity")}, {"amount": Decimal(0)}, {"amount": Decimal(-1)},
    {"amount": 1.5}, {"amount": Decimal("1e-13")}, {"attempt_id": "my-attempt"}, {"run_id": "run_1"},
    {"idempotency_key": "short"}, {"hold_seconds": 0},
])
def test_malformed_requests_are_refused(bench, change):
    budget = bench.budget()
    refused("invalid-argument", bench.reserve, budget, **change)


def test_a_route_missing_from_the_inventory_is_refused(bench):
    refused("unknown-route", bench.reserve, bench.budget(), provider="somebody", route="new")


def test_large_and_tiny_amounts_stay_exact(bench):
    budget = bench.budget("999999999999999999.000000000001")
    bench.reserve(budget, "999999999999999998")
    assert bench.status(budget)["available"] == "1.000000000001"
    ask = {"attempt_id": attempt(2), "provider": "anthropic", "route": "messages-api", "idempotency_key": "exact-key"}
    bench.store.reserve(CALLER, budget, amount=Decimal("0.000000000001"), **ask)
    refused("idempotency-conflict", bench.store.reserve, CALLER, budget, amount=Decimal("0.000000000002"), **ask)


def test_the_store_refuses_a_connection_it_cannot_commit_on(bench):
    with psycopg.connect(bench.dsn) as conn, pytest.raises(ValueError, match="autocommit"):
        BudgetStore(conn, schema=bench.schema)


# -- bills ------------------------------------------------------------------


def test_a_missing_bill_stays_unknown_and_keeps_the_hold(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    bench.clock.advance(86_400 * 60)
    status, row = bench.status(budget), bench.row(budget, done)
    assert (row["cost_state"], row["billed"], row["committed"], row["bill_overdue"]) == ("unknown", None, "30", True)
    assert status["billed_cost"] == {"known_totals": {}, "known_reservations": 0, "unknown_reservations": 1,
                                     "not_incurred_reservations": 0, "unknown_unreserved_reports": 0,
        "unsettled_unreserved_reports": 0}
    assert status["available"] == "70"
    assert status["attempts"] == [{"attempt_id": attempt(1), "committed": "30", "known_cost": None, "currency": None}]


@pytest.mark.parametrize(("report", "state"), [
    ({"amount": None}, "unknown"),
    ({"amount": "4", "final": False}, "partial"),
    ({"amount": "4", "final": False, "basis": "estimated"}, "estimated"),
    ({"amount": "4", "currency": "EUR"}, "partial"),
])
def test_only_a_final_bill_in_the_budget_currency_releases_headroom(bench, report, state):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    bench.bill(budget, done, **report)
    assert (bench.status(budget)["available"], bench.row(budget, done)["cost_state"]) == ("70", state)
    assert bench.status(budget)["attempts"][0]["known_cost"] is None
    bench.bill(budget, done, "5", revision=2)
    assert (bench.status(budget)["available"], bench.row(budget, done)["cost_state"]) == ("95", "known")


def test_a_final_bill_does_not_settle_work_still_in_flight(bench):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30")
    bench.bill(budget, running, "5")
    assert bench.status(budget)["available"] == "70"
    bench.store.mark_finished(CALLER, running, provider_end="completed", idempotency_key=bench.key())
    assert bench.status(budget)["available"] == "95"


def test_currencies_stay_separate(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    bench.bill(budget, done, "5", "usd-part")
    bench.bill(budget, done, "4", "eur-part", currency="EUR")
    status = bench.status(budget)
    assert status["billed_cost"]["known_totals"] == {"EUR": "4", "USD": "5"}
    assert (status["available"], status["billed_cost"]["unknown_reservations"]) == ("70", 1)


def test_duplicate_bills_count_once_and_conflicting_ones_are_refused(bench):
    budget = bench.budget("100")
    done, other = bench.finished(budget, "30", 1), bench.finished(budget, "30", 2)
    assert bench.bill(budget, done, "5")["duplicate"] is False
    assert bench.bill(budget, done, "5.00")["duplicate"] is True
    assert bench.status(budget)["billed_cost"]["known_totals"] == {"USD": "5"}
    refused("cost-report-conflict", bench.bill, budget, done, "6")
    refused("cost-report-conflict", bench.bill, budget, other, "5")
    refused("cost-report-conflict", bench.bill, bench.budget(work_item_id=2), None, "5")


def test_corrections_apply_by_revision_not_by_arrival(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    bench.bill(budget, done, "9", revision=2)
    bench.bill(budget, done, "5", revision=1)
    assert bench.status(budget)["available"] == "91"


def test_a_bill_above_the_reservation_is_charged_in_full(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    bench.bill(budget, done, "120")
    status = bench.status(budget)
    assert (status["committed"], status["available"], status["over_limit"]) == ("120", "-20", "20")
    refused("insufficient-headroom", bench.reserve, budget, "0.01", 2)


def test_an_estimate_or_partial_bill_above_the_reservation_raises_the_hold(bench):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30")
    bench.bill(budget, running, "50", final=False, basis="estimated")
    assert bench.status(budget)["available"] == "50"


@pytest.mark.parametrize("ending", ["cancelled", "expired"])
def test_a_late_bill_for_a_returned_hold_brings_the_hold_back(bench, ending):
    budget = bench.budget("100")
    held = bench.reserve(budget, "30", hold_seconds=60)
    if ending == "cancelled":
        bench.cancel(held)
    bench.clock.advance(61)
    assert bench.status(budget)["available"] == "100"
    bench.bill(budget, held, None)
    row = bench.row(budget, held)
    assert (bench.status(budget)["available"], row["cost_state"]) == ("70", "unknown")
    assert "outside the recorded path" in row["cancellation"]["explanation"]
    assert row["cancellation"]["work_in_flight"] == "possible"
    bench.bill(budget, held, "8", revision=2)
    assert bench.status(budget)["available"] == "92"


def test_unknown_spend_outside_reservations_blocks_new_ones(bench):
    budget = bench.budget("100")
    bench.bill(budget, None, None, "stray")
    status = bench.status(budget)
    assert (status["admission"], status["billed_cost"]["unknown_unreserved_reports"]) == ("blocked-unknown-spend", 1)
    refused("unknown-spend", bench.reserve, budget, "1")
    bench.bill(budget, None, "12", "stray", revision=2)
    assert bench.status(budget)["available"] == "88"
    bench.reserve(budget, "88")


def test_spend_outside_reservations_without_a_final_bill_is_shown_as_unsettled(bench):
    budget = bench.budget("100")
    bench.bill(budget, None, "5", "guess", final=False, basis="estimated")
    bench.bill(budget, None, "7", "part", final=False)
    status = bench.status(budget)
    assert status["billed_cost"]["unsettled_unreserved_reports"] == 2
    assert (status["admission"], status["available"]) == ("open-bills-missing", "88")
    bench.bill(budget, None, "5", "guess", revision=2)
    bench.bill(budget, None, "7", "part", revision=2)
    status = bench.status(budget)
    assert (status["admission"], status["billed_cost"]["unsettled_unreserved_reports"]) == ("open", 0)


def test_a_report_from_another_provider_than_the_reservation_is_refused(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    refused("invalid-argument", bench.bill, budget, done, "1", provider="openai")
    assert bench.status(budget)["available"] == "70"


def test_a_bill_recorded_without_its_reservation_can_be_linked_later(bench):
    budget = bench.budget("100")
    done, other = bench.finished(budget, "10", 1), bench.finished(budget, "10", 2)
    bench.bill(budget, None, "3")
    assert bench.status(budget)["committed"] == "23"
    bench.bill(budget, done, "3", revision=2)
    assert bench.status(budget)["committed"] == "13"
    # Once linked, no revision may move it or cut it loose.
    refused("cost-report-conflict", bench.bill, budget, other, "3", revision=3)
    refused("cost-report-conflict", bench.bill, budget, None, "3", revision=3)
    assert bench.status(budget)["committed"] == "13"


@pytest.mark.parametrize("report", [
    {"amount": "7", "final": False, "basis": "estimated"}, {"amount": "7", "final": False}, {"amount": None},
    {"amount": "7", "currency": "EUR"}])
def test_linking_cannot_hide_that_a_final_bill_is_missing(bench, report):
    budget = bench.budget("100")
    done = bench.finished(budget, "10")
    bench.bill(budget, done, "3", "bill-1")
    bench.bill(budget, None, ref="stray", **report)
    before = bench.status(budget)
    assert before["admission"] != "open"
    refused("invalid-argument", bench.bill, budget, done, ref="stray", revision=2, **report)
    assert bench.status(budget) == before
    bench.bill(budget, done, "7", "stray", revision=2)
    # A linked bill cannot become unfinished again either.
    refused("invalid-argument", bench.bill, budget, done, ref="stray", revision=3, **report)
    status = bench.status(budget)
    assert (status["admission"], status["committed"]) == ("open", "10")


def test_the_linking_rule_looks_at_the_later_revision_whichever_arrives_first(bench):
    budget = bench.budget("100")
    done, other = bench.finished(budget, "10", 1), bench.finished(budget, "10", 2)
    bench.bill(budget, done, "3", "good", revision=2)
    bench.bill(budget, None, "1", "good", revision=1, final=False)
    bench.bill(budget, other, "3", "bad", revision=2, final=False)
    refused("invalid-argument", bench.bill, budget, None, "3", "bad", revision=1)


def test_a_reopened_bill_is_recorded_as_a_new_report_and_restores_the_hold(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "10")
    bench.bill(budget, None, "3", "stray", final=False)
    bench.bill(budget, done, "3", "stray", revision=2)
    assert bench.row(budget, done)["committed"] == "3"
    bench.bill(budget, done, None, "stray-reopened")
    row = bench.row(budget, done)
    assert (row["cost_state"], row["committed"]) == ("partial", "10")


@pytest.mark.parametrize("basis", ["billed", "estimated"])
def test_an_unfinished_report_keeps_a_reservation_unsettled_beside_a_final_one(bench, basis):
    budget = bench.budget("100")
    done = bench.finished(budget, "10")
    bench.bill(budget, done, "3", "bill-1")
    bench.bill(budget, done, "2", "bill-2", final=False, basis=basis)
    row = bench.row(budget, done)
    assert (row["cost_state"], row["committed"]) == ("partial", "10")
    bench.bill(budget, done, "2", "bill-2", revision=2)
    row = bench.row(budget, done)
    assert (row["cost_state"], row["committed"]) == ("known", "5")


def test_a_link_that_arrives_before_the_unlinked_report_still_counts_once(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "10")
    bench.bill(budget, done, "3", revision=2)
    bench.bill(budget, None, "3", revision=1)
    assert bench.status(budget)["committed"] == "3"


def test_attempt_cost_fits_the_existing_outcome_record(bench):
    budget = bench.budget("100")
    first, second = bench.finished(budget, "30"), bench.finished(budget, "30")

    def observation():
        cost = bench.status(budget)["attempts"][0]
        known = cost["known_cost"]
        return OutcomeObservation("case", ("run",), "pending", "owner", ("evidence",), "synthetic", True,
                                  known_cost=None if known is None else Decimal(known), currency=cost["currency"])

    bench.bill(budget, first, "5", "one")
    assert observation().known_cost is None  # the attempt's other reservation has no bill yet
    bench.bill(budget, second, "0.10", "two")
    assert (observation().known_cost, observation().currency) == (Decimal("5.10"), "USD")


# -- cancellation -----------------------------------------------------------


def test_cancel_before_dispatch_returns_the_hold(bench):
    budget = bench.budget("100")
    held = bench.reserve(budget, "30")
    answer = bench.cancel(held)
    assert (answer["phase"], answer["committed"], answer["cost_state"]) == ("released", "0", "not-incurred")
    assert answer["cancellation"]["state"] == "before_dispatch"
    assert answer["cancellation"]["work_in_flight"] == "no" and answer["cancellation"]["hold_retained"] is False
    assert "nothing was sent to the provider" in answer["cancellation"]["explanation"]
    refused("state-conflict", bench.store.mark_dispatched, CALLER, held, idempotency_key=bench.key())
    assert bench.status(budget)["available"] == "100"


def test_cancel_in_flight_keeps_the_hold_until_the_final_bill(bench):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30")
    answer = bench.cancel(running)
    assert (answer["phase"], answer["committed"], answer["cost_state"]) == ("dispatched", "30", "unknown")
    assert answer["cancellation"]["work_in_flight"] == "possible" and answer["cancellation"]["hold_retained"] is True
    assert "does not prove the provider stopped" in answer["cancellation"]["explanation"]
    assert answer["residual_exposure"]["beyond_reservation"]["status"] == "unknown"

    bench.store.mark_finished(CALLER, running, provider_end="cancelled", idempotency_key=bench.key())
    row = bench.row(budget, running)
    assert row["cancellation"]["work_in_flight"] == "no" and row["committed"] == "30"
    assert "since reported the end of the work" in row["cancellation"]["explanation"]

    bench.bill(budget, running, "12")
    row = bench.row(budget, running)
    assert row["committed"] == "12" and row["cancellation"]["hold_retained"] is False
    assert "final bill has arrived" in row["cancellation"]["explanation"]


def test_a_final_bill_alone_does_not_end_a_cancelled_hold_and_the_text_says_so(bench):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30")
    bench.cancel(running)
    bench.bill(budget, running, "12")
    row = bench.row(budget, running)
    assert (row["committed"], row["cancellation"]["hold_retained"]) == ("30", True)
    assert "until the end of the work is recorded and a final bill has arrived" in row["cancellation"]["explanation"]


def test_cancel_after_completion_stops_nothing(bench):
    budget = bench.budget("100")
    done = bench.finished(budget, "30")
    answer = bench.cancel(done)
    assert (answer["cancellation"]["state"], answer["committed"]) == ("after_completion", "30")
    assert "it stopped nothing" in answer["cancellation"]["explanation"]
    assert answer["cancellation"]["work_in_flight"] == "no" and answer["cancellation"]["hold_retained"] is True


def test_a_second_cancel_does_not_rewrite_the_first(bench):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30")
    bench.cancel(running)
    bench.store.mark_finished(CALLER, running, provider_end="completed", idempotency_key=bench.key())
    assert bench.cancel(running)["cancellation"]["state"] == "in_flight"


# -- controls and residual exposure -----------------------------------------


def test_an_uncapped_route_leaves_unknown_exposure_beyond_the_reservation(bench):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30", provider="local", route="llama-swap")
    row, status = bench.row(budget, running), bench.status(budget)
    assert row["control"]["label"] == "control unknown" and row["control"]["enforced_limit"] is None
    assert row["residual_exposure"]["unbilled_hold"] == "30"
    assert row["residual_exposure"]["beyond_reservation"]["amount"] is None
    assert status["residual_exposure"]["beyond_reservations_unknown"] == 1


def capped(delay=None, rate=None, limit="30"):
    return {"provider": "anthropic", "route": "managed-agents", "max_spend_per_hour": rate,
            "enforcement": Enforcement(Decimal(limit), "synthetic session budget", delay)}


def time_bounded_inventory():
    """No packaged cap is known to overshoot only by time, so the calculation needs a made-up one."""
    document = copy.deepcopy(json.loads(files("vuoro_budget").joinpath("spend-controls.json").read_text()))
    cap = next(r for r in document["rows"] if r["id"] == "anthropic-managed-agents")["attempt_cap"]
    cap["overshoot_kind"] = "time"
    return parse_inventory(document)


@pytest.mark.parametrize("route", ["claude-code-headless", "managed-agents"])
@pytest.mark.parametrize("delay", [None, 90])
def test_a_cap_whose_overshoot_is_not_a_matter_of_time_leaves_it_unknown(bench, route, delay):
    budget = bench.budget("100")
    running = bench.dispatched(budget, "30", **{**capped(delay, Decimal(20)), "route": route})
    beyond = bench.row(budget, running)["residual_exposure"]["beyond_reservation"]
    assert (beyond["status"], beyond["amount"]) == ("unknown", None)
    residual = bench.status(budget)["residual_exposure"]
    assert (residual["beyond_reservations_unknown"], residual["beyond_reservations_known"]) == (1, "0")


def test_a_zero_delay_or_rate_cannot_claim_that_nothing_is_exposed(bench):
    budget = bench.budget("100")
    refused("invalid-argument", bench.reserve, budget, "30", **capped(0, Decimal(20)))
    refused("invalid-argument", bench.reserve, budget, "30", **capped(90, Decimal(0)))


def test_enforcement_delay_is_part_of_residual_exposure(bench):
    budget = bench.budget("100")
    bench.store = bench.new_store(clock=bench.clock, inventory=time_bounded_inventory())
    running = bench.dispatched(budget, "30", **capped(90, Decimal("20")))
    row = bench.row(budget, running)
    assert row["control"]["label"] == "hard cap (attempt)" and row["control"]["enforcement_delay_seconds"] == 90
    # 20 an hour for 90 seconds.
    assert row["residual_exposure"]["beyond_reservation"]["amount"] == "0.5"
    assert bench.status(budget)["residual_exposure"]["beyond_reservations_known"] == "0.5"


@pytest.mark.parametrize("args", [(None, Decimal(20)), (90, None)])
def test_an_unquantified_enforcement_delay_is_unknown_not_zero(bench, args):
    budget = bench.budget("100")
    bench.store = bench.new_store(clock=bench.clock, inventory=time_bounded_inventory())
    beyond = bench.row(budget, bench.dispatched(budget, "30", **capped(*args)))["residual_exposure"][
        "beyond_reservation"]
    assert (beyond["status"], beyond["amount"]) == ("unknown", None)


def test_a_cap_is_only_accepted_where_one_exists_and_within_the_reservation(bench):
    budget = bench.budget("100")
    refused("invalid-argument", bench.reserve, budget, "30", **{**capped(), "route": "messages-api"})
    refused("invalid-argument", bench.reserve, budget, "30", **capped(limit="31"))
    euro = bench.budget("100", work_item_id=2, currency="EUR")
    refused("invalid-argument", bench.reserve, euro, "30", **capped())


def test_the_database_refuses_a_cap_on_an_alert(bench, pg_conn):
    held = bench.reserve(bench.budget())
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(f"UPDATE \"{bench.schema}\".reservation SET control_type='alert', enforced_limit=1, "
                        "enforcement_ref='x' WHERE reservation_id=%s", (held,))
