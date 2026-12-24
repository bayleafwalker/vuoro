"""Pure budget arithmetic. No database, no clock, no I/O.

The one rule everything here serves: money leaves "committed" only when a
final bill in the budget's own currency says what it was, or when the attempt
was never dispatched. Missing, estimated, partial and foreign-currency reports
never free headroom and never read as zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal, localcontext
from typing import Any

from .inventory import control_label

Row = Mapping[str, Any]
ZERO = Decimal(0)
#: Above the widest admissible sum. The default context rounds at 28 digits, also
#: on unary minus, so negation here is always copy_negate().
_PRECISION = 80

_CANCELLATION = {
    "none": "No cancellation was requested.",
    "before_dispatch": "Cancelled before dispatch: nothing was sent to the provider, so no work is in flight and "
                       "the hold was returned.",
    "in_flight": "Cancellation was requested while work was in flight. The request does not prove the provider "
                 "stopped: work may continue and be billed, so the hold stays until the end of the work is recorded "
                 "and a final bill has arrived.",
    "in_flight_ended": "Cancellation was requested while work was in flight and the provider has since reported "
                       "the end of the work. Work done before that point can still be billed, so the hold stays "
                       "until a final bill arrives.",
    "after_completion": "Cancellation arrived after the provider had finished: it stopped nothing. The full cost "
                        "is still due and the hold stays until a final bill arrives.",
    "contradicted": "A cost report arrived for a hold that was never recorded as dispatched. Work ran outside the "
                    "recorded path, so the hold is back until a final bill arrives.",
    "settled": " The final bill has arrived; the hold was replaced by the billed cost.",
}


def money(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def total(values: Any) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        return sum(values, ZERO)


def latest_reports(reports: Sequence[Row]) -> list[Row]:
    """Only the highest revision of each provider report counts, whatever order they arrived in."""
    latest: dict[tuple[str, str], Row] = {}
    for report in reports:
        key = (report["provider"], report["report_ref"])
        if key not in latest or report["revision"] > latest[key]["revision"]:
            latest[key] = report
    return list(latest.values())


def _unresolved(report: Row, currency: str) -> bool:
    return report["amount"] is None or report["currency"] != currency


def _sum(reports: Sequence[Row], currency: str, basis: str) -> Decimal:
    return total(r["amount"] for r in reports if r["basis"] == basis and not _unresolved(r, currency))


def effective_phase(reservation: Row, now: datetime) -> str:
    """A hold that was never dispatched lapses at its deadline. Dispatched work never does."""
    if reservation["phase"] == "held" and reservation["expires_at"] <= now:
        return "expired"
    return reservation["phase"]


def _is_settled(reservation: Row, reports: Sequence[Row], currency: str, phase: str) -> bool:
    return (phase in ("finished", "released", "expired")
            and bool(reports) and all(r["final"] for r in reports)
            and not any(_unresolved(r, currency) for r in reports))


def committed(reservation: Row, reports: Sequence[Row], currency: str, now: datetime) -> Decimal:
    """What this reservation takes out of the budget. ``reports`` are its latest reports."""
    phase = effective_phase(reservation, now)
    billed = _sum(reports, currency, "billed")
    if _is_settled(reservation, reports, currency, phase):
        return billed
    if phase in ("released", "expired") and not reports:
        return ZERO
    # Also reached when a report turns up for a released hold: the work ran
    # after all, so the hold comes back until the bill is final.
    return max(reservation["amount"], billed, _sum(reports, currency, "estimated"))


def _beyond(reservation: Row, settled: bool, idle: bool) -> dict[str, Any]:
    """Possible spend above the reservation."""
    if settled:
        return {"status": "none", "amount": "0", "reason": "The final bill is accounted in full."}
    if idle:
        return {"status": "none", "amount": "0", "reason": "Nothing has been dispatched."}
    if reservation["enforced_limit"] is None:
        return {"status": "unknown", "amount": None,
                "reason": f"No enforced stop applies to this attempt ({_label(reservation)})."}
    if reservation["cap_overshoot"] != "time":
        why = {"requests": "requests already admitted can finish past it, at a cost that is not known in advance",
               "undocumented": "how far spend can pass it is not documented"}[reservation["cap_overshoot"]]
        return {"status": "unknown", "amount": None, "reason": f"An enforced cap applies, but {why}."}
    delay, rate = reservation["enforcement_delay_seconds"], reservation["max_spend_per_hour"]
    if delay is None or rate is None:
        return {"status": "unknown", "amount": None,
                "reason": "An enforced cap applies, but spend between crossing it and the stop is not "
                          "quantified (enforcement delay or maximum spend rate unknown)."}
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        amount = (rate * delay / 3600).quantize(Decimal("1e-12"), rounding=ROUND_CEILING)
        amount = amount.normalize()
    return {"status": "bounded", "amount": money(amount),
            "reason": f"An enforced cap applies; {delay} s enforcement delay at the declared maximum spend rate."}


def _label(reservation: Row) -> str:
    return control_label(reservation["control_type"], reservation["control_scope"])


def reservation_view(reservation: Row, reports: Sequence[Row], currency: str, now: datetime) -> dict[str, Any]:
    phase = effective_phase(reservation, now)
    settled = _is_settled(reservation, reports, currency, phase)
    never_ran = phase in ("released", "expired") and not reports
    billed = _sum(reports, currency, "billed")
    held = committed(reservation, reports, currency, now)
    if settled:
        cost_state = "known"
    elif never_ran or (phase == "held" and not reports):
        cost_state = "not-incurred"
    elif any(r["basis"] == "billed" and r["amount"] is not None for r in reports):
        cost_state = "partial"
    elif any(r["amount"] is not None for r in reports):
        cost_state = "estimated"
    else:
        cost_state = "unknown"

    overdue: bool | None = False
    if phase == "finished" and not settled:
        delay = reservation["reporting_delay_seconds"]
        overdue = None if delay is None else now > reservation["finished_at"] + timedelta(seconds=delay)

    cancel = reservation["cancel_state"] or "none"
    ended = cancel == "in_flight" and phase == "finished"
    contradicted = phase in ("released", "expired") and bool(reports)
    explanation = _CANCELLATION["contradicted" if contradicted else "in_flight_ended" if ended else cancel]
    if settled and (contradicted or cancel != "none"):
        explanation += _CANCELLATION["settled"]
    return {
        "reservation_id": reservation["reservation_id"],
        "attempt_id": reservation["attempt_id"],
        "run_id": reservation["run_id"],
        "provider": reservation["provider"],
        "route": reservation["route"],
        "phase": phase,
        "reserved": money(reservation["amount"]),
        "committed": money(held),
        "billed": money(billed) if cost_state in ("known", "partial") else None,
        "estimated": money(_sum(reports, currency, "estimated")) if cost_state == "estimated" else None,
        "cost_state": cost_state,
        "bill_overdue": overdue,
        "control": {
            "type": reservation["control_type"],
            "scope": reservation["control_scope"],
            "label": _label(reservation),
            "enforced_limit": money(reservation["enforced_limit"]),
            "enforcement_delay_seconds": reservation["enforcement_delay_seconds"],
            "reporting_delay_seconds": reservation["reporting_delay_seconds"],
        },
        "residual_exposure": {
            "unbilled_hold": money(total([held, billed.copy_negate()])),
            "beyond_reservation": _beyond(reservation, settled, never_ran or (phase == "held" and not reports)),
        },
        "cancellation": {
            "state": cancel,
            "work_in_flight": "possible" if phase == "dispatched" or (contradicted and not settled) else "no",
            "hold_retained": held > 0 and not settled,
            "explanation": explanation,
        },
        "expires_at": reservation["expires_at"].isoformat(),
    }


def budget_view(budget: Row, reservations: Sequence[Row], reports: Sequence[Row], now: datetime) -> dict[str, Any]:
    currency = budget["currency"]
    current = latest_reports(reports)
    by_reservation: dict[str | None, list[Row]] = {}
    for report in current:
        by_reservation.setdefault(report["reservation_id"], []).append(report)
    unreserved = by_reservation.get(None, [])
    rows = [reservation_view(r, by_reservation.get(r["reservation_id"], []), currency, now) for r in reservations]
    holds = total(Decimal(r["committed"]) for r in rows)
    # Spend outside any reservation counts in full, billed or estimated.
    outside = total(r["amount"] for r in unreserved if not _unresolved(r, currency))
    unknown_outside = sum(_unresolved(r, currency) for r in unreserved)
    # No hold stands in for the rest of these, so what they have cost so far is only a lower bound.
    unsettled_outside = sum(not r["final"] for r in unreserved if not _unresolved(r, currency))
    used = total([holds, outside])
    available = total([budget["limit_amount"], used.copy_negate()])

    totals: dict[str, Decimal] = {}
    for report in current:
        if report["basis"] == "billed" and report["amount"] is not None:
            totals[report["currency"]] = total([totals.get(report["currency"], ZERO), report["amount"]])
    known = sum(r["cost_state"] == "known" for r in rows)
    idle = sum(r["cost_state"] == "not-incurred" for r in rows)
    beyond = [r["residual_exposure"]["beyond_reservation"] for r in rows]

    if unknown_outside:
        admission = "blocked-unknown-spend"
    elif available <= 0:
        admission = "exhausted"
    elif unsettled_outside:
        admission = "open-bills-missing"
    else:
        admission = "open"
    return {
        "budget_id": budget["budget_id"],
        "commitment": {"repo_id": budget["repo_id"], "work_item_id": budget["work_item_id"]},
        "currency": currency,
        "limit": money(budget["limit_amount"]),
        "revision": budget["revision"],
        "committed": money(used),
        "available": money(available),
        "over_limit": money(max(ZERO, available.copy_negate())),
        "admission": admission,
        # Same shape as vuoro_evidence.experiment cost summaries.
        "billed_cost": {
            "known_totals": {unit: money(totals[unit]) for unit in sorted(totals)},
            "known_reservations": known,
            "unknown_reservations": len(rows) - known - idle,
            "not_incurred_reservations": idle,
            "unknown_unreserved_reports": unknown_outside,
            "unsettled_unreserved_reports": unsettled_outside,
        },
        "residual_exposure": {
            "unbilled_holds": money(total(Decimal(r["residual_exposure"]["unbilled_hold"]) for r in rows)),
            "beyond_reservations_known": money(total(Decimal(b["amount"]) for b in beyond if b["amount"])),
            "beyond_reservations_unknown": sum(b["status"] == "unknown" for b in beyond),
            "overdue_bills": sum(r["bill_overdue"] is True for r in rows),
        },
        "attempts": _attempts(rows, currency),
        "reservations": rows,
    }


def _attempts(rows: Sequence[Mapping[str, Any]], currency: str) -> list[dict[str, Any]]:
    """Per attempt: ``known_cost`` is null with a null currency until every reservation it made is resolved."""
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["attempt_id"], []).append(row)
    result = []
    for attempt_id, mine in grouped.items():
        # An attempt that never dispatched has no bill, so its cost is not "known zero" either.
        known = (all(r["cost_state"] in ("known", "not-incurred") for r in mine)
                 and any(r["cost_state"] == "known" for r in mine))
        result.append({
            "attempt_id": attempt_id,
            "committed": money(total(Decimal(r["committed"]) for r in mine)),
            "known_cost": money(total(Decimal(r["billed"]) for r in mine if r["billed"])) if known else None,
            "currency": currency if known else None,
        })
    return result
