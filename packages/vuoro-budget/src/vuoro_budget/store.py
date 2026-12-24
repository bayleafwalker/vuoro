"""PostgreSQL store for shared commitment budgets.

Every change to a budget runs in one READ COMMITTED transaction that first
locks the budget row and only then reads what is committed. Two attempts
asking at the same moment are therefore answered one after the other, and the
second sees the first one's hold, whichever process or host it runs in.

One store uses one connection. It is not safe to share between threads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from . import accounting
from .errors import (
    BUDGET_EXISTS,
    IDEMPOTENCY_CONFLICT,
    INSUFFICIENT,
    INVALID,
    NOT_FOUND,
    REPORT_CONFLICT,
    STALE_REVISION,
    STATE_CONFLICT,
    UNKNOWN_ROUTE,
    UNKNOWN_SPEND,
    BudgetError,
)
from .inventory import Inventory, load_inventory
from .migrations import DEFAULT_SCHEMA, require_compatible_schema

_ULID = r"[0-9A-HJKMNP-TV-Z]{26}"
_ATTEMPT = re.compile(rf"(att|attempt)_{_ULID}")
_RUN = re.compile(rf"run_{_ULID}")
_KEY = re.compile(r"[A-Za-z0-9._:-]{8,128}")
#: One spelling per repository, because the repository is part of what makes a budget the only one.
_REPO = re.compile(r"[a-z0-9][a-z0-9._:/-]{0,511}")
_CURRENCY = re.compile(r"[A-Z]{3}")
MAX_HOLD_SECONDS = 86_400
# Advisory lock classes: "BKEY" idempotency keys, "BREF" provider report references.
_KEY_LOCK, _REPORT_LOCK = 0x424B4559, 0x42524546


@dataclass(frozen=True)
class Caller:
    """Who is acting, already authenticated and authorized by the composing service."""

    workspace_id: str
    principal_id: str


@dataclass(frozen=True)
class Enforcement:
    """A per-attempt cap the caller has already set at the provider.

    ``evidence_ref`` names the record showing it was set. ``delay_seconds``
    is the time between crossing the cap and the stop. Leave it None unless it
    was measured or documented. It bounds the overshoot only on a route whose
    inventory row says that the overshoot is a matter of time.
    """

    limit: Decimal
    evidence_ref: str
    delay_seconds: int | None = None


def _need(ok: Any, message: str) -> None:
    if not ok:
        raise BudgetError(INVALID, message)


def _text(value: Any, name: str) -> str:
    _need(isinstance(value, str) and 0 < len(value) <= 512 and value == value.strip() and "\0" not in value,
          f"{name} must be 1-512 characters of text without surrounding space")
    return value


def _amount(value: Any, name: str, *, positive: bool = False) -> Decimal:
    """Exact Decimals only: a float has already lost the amount that was billed."""
    _need(isinstance(value, Decimal) and value.is_finite(), f"{name} must be a finite Decimal")
    _need(value > 0 if positive else value >= 0, f"{name} must be {'positive' if positive else 'nonnegative'}")
    _need(value < Decimal("1e18") and value.as_tuple().exponent >= -12,
          f"{name} must be below 1e18 with at most 12 decimal places")
    return value


def _count(value: Any, name: str, low: int, high: int) -> int:
    _need(type(value) is int and low <= value <= high, f"{name} must be a whole number from {low} to {high}")
    return value


def _currency(value: Any) -> str:
    _need(isinstance(value, str) and _CURRENCY.fullmatch(value), "currency must be three uppercase letters")
    return value


def _digest(operation: str, request: dict[str, Any]) -> str:
    def plain(value: Any) -> Any:
        if isinstance(value, Decimal):  # 1.0 and 1.00 are the same request
            # normalize() would round to 28 digits and make two amounts look alike.
            text = format(value, "f")
            return (text.rstrip("0").rstrip(".") if "." in text else text) if value else "0"
        raise TypeError(type(value).__name__)

    body = json.dumps([operation, request], sort_keys=True, separators=(",", ":"), default=plain)
    return hashlib.sha256(body.encode()).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{os.urandom(16).hex()}"


class BudgetStore:
    def __init__(self, conn: Any, *, schema: str = DEFAULT_SCHEMA, inventory: Inventory | None = None,
                 clock: Callable[[], datetime] | None = None, runtime_role: str | None = None) -> None:
        """``clock`` is for tests; the default is the database clock, shared by all callers."""
        if not conn.autocommit:
            raise ValueError("BudgetStore needs an autocommit connection: it owns its transactions")
        require_compatible_schema(conn, schema, runtime_role)
        self._conn = conn
        self._schema = f'"{schema}"'
        self.runtime_role = runtime_role
        self._inventory = inventory or load_inventory()
        self._clock = clock

    # -- operations ---------------------------------------------------------

    def create_budget(self, caller: Caller, *, repo_id: str, work_item_id: int, currency: str, limit: Decimal,
                      idempotency_key: str) -> dict[str, Any]:
        """Open the one budget that every attempt at this work item draws on."""
        _need(isinstance(repo_id, str) and _REPO.fullmatch(repo_id),
              "repo_id must be the repository's canonical identifier: lowercase letters, digits and . _ : / -")
        request = {"repo_id": repo_id,
                   "work_item_id": _count(work_item_id, "work_item_id", 1, 2**63 - 1),
                   "currency": _currency(currency), "limit": _amount(limit, "limit")}

        def apply(cur: Any) -> dict[str, Any]:
            row = self._one(cur, "INSERT INTO {s}.budget (budget_id, workspace_id, repo_id, work_item_id, currency, "
                            "limit_amount, created_by, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
                            "ON CONFLICT ON CONSTRAINT budget_commitment_unique DO NOTHING RETURNING budget_id",
                            (_new_id("bud"), caller.workspace_id, repo_id, work_item_id, currency, limit,
                             caller.principal_id, self._now(cur)))
            if row is None:
                found = self._one(cur, "SELECT budget_id FROM {s}.budget WHERE workspace_id=%s AND repo_id=%s "
                                  "AND work_item_id=%s AND currency=%s",
                                  (caller.workspace_id, repo_id, work_item_id, currency))
                raise BudgetError(BUDGET_EXISTS, "this commitment already has a budget; attempts share it",
                                  budget_id=found["budget_id"])
            return {"budget_id": row["budget_id"], "revision": 1}

        return self._run(caller, "create_budget", request, idempotency_key, apply)

    def set_limit(self, caller: Caller, budget_id: str, *, limit: Decimal, expected_revision: int,
                  idempotency_key: str) -> dict[str, Any]:
        """Raise or lower the limit. Lowering it below what is committed only stops new reservations."""
        request = {"budget_id": _text(budget_id, "budget_id"), "limit": _amount(limit, "limit"),
                   "expected_revision": _count(expected_revision, "expected_revision", 1, 2**63 - 1)}

        def apply(cur: Any) -> dict[str, Any]:
            budget = self._lock(cur, caller, budget_id)
            if budget["revision"] != expected_revision:
                raise BudgetError(STALE_REVISION, "the budget changed since it was read", revision=budget["revision"])
            row = self._one(cur, "UPDATE {s}.budget SET limit_amount=%s, revision=revision+1 WHERE budget_id=%s "
                            "RETURNING revision", (limit, budget_id))
            return {"budget_id": budget_id, "revision": row["revision"]}

        return self._run(caller, "set_limit", request, idempotency_key, apply)

    def reserve(self, caller: Caller, budget_id: str, *, attempt_id: str, provider: str, route: str, amount: Decimal,
                idempotency_key: str, run_id: str | None = None, hold_seconds: int = 900,
                enforcement: Enforcement | None = None,
                max_spend_per_hour: Decimal | None = None) -> dict[str, Any]:
        """Hold ``amount`` for one attempt, or refuse. Refusals are not remembered: retry when headroom returns."""
        _need(isinstance(attempt_id, str) and _ATTEMPT.fullmatch(attempt_id),
              "attempt_id must be a sprintctl attempt identifier")
        _need(run_id is None or (isinstance(run_id, str) and _RUN.fullmatch(run_id)),
              "run_id must be a sprintctl run identifier")
        request: dict[str, Any] = {
            "budget_id": _text(budget_id, "budget_id"), "attempt_id": attempt_id, "run_id": run_id,
            "provider": _text(provider, "provider"), "route": _text(route, "route"),
            "amount": _amount(amount, "amount", positive=True),
            "hold_seconds": _count(hold_seconds, "hold_seconds", 1, MAX_HOLD_SECONDS),
            "max_spend_per_hour": None if max_spend_per_hour is None
            else _amount(max_spend_per_hour, "max_spend_per_hour", positive=True),
            "enforcement": None}
        control = self._inventory.get(provider, route)
        if control is None:
            raise BudgetError(UNKNOWN_ROUTE, "this provider and route is not in the spend-control inventory")
        control_type, scope = control["control_type"], control["scope"]
        limit = ref = overshoot = None
        delay = control["enforcement_delay_seconds"]
        if enforcement is not None:
            _need(isinstance(enforcement, Enforcement), "enforcement must be an Enforcement")
            limit = _amount(enforcement.limit, "enforcement.limit", positive=True)
            ref = _text(enforcement.evidence_ref, "enforcement.evidence_ref")
            _need(control["attempt_cap"] is not None, "this route has no known per-attempt cap to enforce")
            _need(limit <= amount, "a cap above the reservation would let the attempt spend more than it reserved")
            # The row's own delay is about its account control, not about this cap.
            delay = None if enforcement.delay_seconds is None else _count(
                enforcement.delay_seconds, "enforcement.delay_seconds", 1, 2**31)
            overshoot = control["attempt_cap"]["overshoot_kind"]
            control_type, scope = "enforced_cap", "attempt"
            request["enforcement"] = [limit, ref, enforcement.delay_seconds]

        def apply(cur: Any) -> dict[str, Any]:
            budget = self._lock(cur, caller, budget_id)
            now = self._now(cur)
            if limit is not None and control["attempt_cap"]["currency"] != budget["currency"]:
                raise BudgetError(INVALID, "the cap is in another currency than the budget; amounts are not converted")
            view = self._view(cur, budget, now)
            if view["admission"] == "blocked-unknown-spend":
                raise BudgetError(UNKNOWN_SPEND, "spend outside any reservation has an unknown cost; resolve that "
                                  "report before reserving more", available=None)
            if amount > Decimal(view["available"]):
                raise BudgetError(INSUFFICIENT, "the reservation does not fit in the commitment budget",
                                  available=view["available"], requested=accounting.money(amount))
            # The headroom just granted may come from lapsed holds. Record the
            # lapse with the grant, so a clock step cannot revive them.
            self._exec(cur, "UPDATE {s}.reservation SET phase='expired' WHERE budget_id=%s AND phase='held' "
                       "AND expires_at<=%s", (budget_id, now))
            reservation_id, expires_at = _new_id("rsv"), now + timedelta(seconds=hold_seconds)
            self._exec(cur, "INSERT INTO {s}.reservation (reservation_id, budget_id, attempt_id, run_id, provider, "
                       "route, amount, phase, control_type, control_scope, enforced_limit, enforcement_ref, "
                       "cap_overshoot, enforcement_delay_seconds, reporting_delay_seconds, max_spend_per_hour, "
                       "inventory_digest, created_at, expires_at) "
                       "VALUES (%s,%s,%s,%s,%s,%s,%s,'held',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       (reservation_id, budget_id, attempt_id, run_id, provider, route, amount, control_type, scope,
                        limit, ref, overshoot, delay, control["reporting_delay_seconds"], max_spend_per_hour,
                        self._inventory.digest, now, expires_at))
            self._touch(cur, budget_id)
            remaining = accounting.total([Decimal(view["available"]), amount.copy_negate()])
            return {"reservation_id": reservation_id, "expires_at": expires_at.isoformat(),
                    "available_after": accounting.money(remaining)}

        return self._run(caller, "reserve", request, idempotency_key, apply)

    def mark_dispatched(self, caller: Caller, reservation_id: str, *, idempotency_key: str) -> dict[str, Any]:
        """Call this before contacting the provider. From here on the hold never lapses by time.

        A replay says ``replayed``: the first call may already have led to a
        dispatch, so check with the provider before sending again.
        """
        def change(cur: Any, row: dict[str, Any], now: datetime) -> dict[str, Any]:
            phase = accounting.effective_phase(row, now)
            if phase != "held":
                raise BudgetError(STATE_CONFLICT, f"cannot dispatch on a hold that is {phase}", phase=phase)
            return {"phase": "dispatched", "dispatched_at": now}

        return self._transition(caller, "mark_dispatched", reservation_id, {}, idempotency_key, change)

    def mark_finished(self, caller: Caller, reservation_id: str, *, provider_end: str,
                      idempotency_key: str) -> dict[str, Any]:
        """Record that the provider reports the work ended. This says nothing about cost."""
        _need(provider_end in ("completed", "failed", "cancelled"),
              "provider_end must be completed, failed or cancelled")

        def change(cur: Any, row: dict[str, Any], now: datetime) -> dict[str, Any]:
            if row["phase"] != "dispatched":
                raise BudgetError(STATE_CONFLICT, f"cannot finish a hold that is {row['phase']}", phase=row["phase"])
            return {"phase": "finished", "finished_at": now, "provider_end": provider_end}

        return self._transition(caller, "mark_finished", reservation_id, {"provider_end": provider_end},
                                idempotency_key, change)

    def cancel(self, caller: Caller, reservation_id: str, *, idempotency_key: str) -> dict[str, Any]:
        """Stop what can still be stopped and say what cannot. Only an undispatched hold is returned.

        This does not contact the provider; the caller still has to.
        """
        def change(cur: Any, row: dict[str, Any], now: datetime) -> dict[str, Any]:
            phase = accounting.effective_phase(row, now)
            if row["cancel_state"] is not None:
                return {}
            if phase in ("released", "expired"):
                return {"phase": phase}
            state = {"held": "before_dispatch", "dispatched": "in_flight", "finished": "after_completion"}[phase]
            return {"phase": "released" if phase == "held" else phase,
                    "cancel_state": state, "cancel_requested_at": now}

        return self._transition(caller, "cancel", reservation_id, {}, idempotency_key, change)

    def record_cost(self, caller: Caller, budget_id: str, *, provider: str, report_ref: str, basis: str,
                    amount: Decimal | None, currency: str | None, final: bool, evidence_ref: str,
                    idempotency_key: str, reservation_id: str | None = None, revision: int = 1) -> dict[str, Any]:
        """Record a provider bill or an estimate, at any time and in any order.

        ``amount=None`` says usage happened at an unknown cost. ``final`` says
        this report will not grow any more. The hold is replaced once every
        report on the reservation is final.
        A correction is a higher ``revision`` of the same ``report_ref``.
        Leave ``reservation_id`` out for spend that no reservation covers. If a
        reservation turns out to cover it, a higher revision that is final and
        in the budget currency may name it; until then both the report and the hold count.
        """
        _need((amount is None) == (currency is None), "amount and currency are both known or both unknown")
        _need(basis in ("billed", "estimated"), "basis must be billed or estimated")
        _need(type(final) is bool and not (final and (basis != "billed" or amount is None)),
              "only a billed, known amount can be final")
        content = {"budget_id": _text(budget_id, "budget_id"),
                   "reservation_id": None if reservation_id is None else _text(reservation_id, "reservation_id"),
                   "amount": None if amount is None else _amount(amount, "amount"),
                   "currency": None if currency is None else _currency(currency),
                   "basis": basis, "final": final, "evidence_ref": _text(evidence_ref, "evidence_ref")}
        identity = (caller.workspace_id, _text(provider, "provider"), _text(report_ref, "report_ref"))
        request = {**content, "provider": provider, "report_ref": report_ref,
                   "revision": _count(revision, "revision", 1, 2**31 - 1)}

        def apply(cur: Any) -> dict[str, Any]:
            self._advisory(cur, _REPORT_LOCK, identity)
            budget = self._lock(cur, caller, budget_id)
            existing = self._all(cur, "SELECT * FROM {s}.cost_report WHERE workspace_id=%s AND provider=%s "
                                 "AND report_ref=%s", identity)
            for row in existing:
                earlier, later = ((row["reservation_id"], reservation_id) if row["revision"] <= revision
                                  else (reservation_id, row["reservation_id"]))
                # A later revision may add the reservation, never change or drop it.
                if row["budget_id"] != budget_id or (earlier is not None and earlier != later):
                    raise BudgetError(REPORT_CONFLICT, "this provider report is already recorded elsewhere")
                # An unfinished one would vanish behind the reservation's own final bill.
                linked = content if later == reservation_id else row
                _need(earlier == later or (linked["final"] and linked["currency"] == budget["currency"]),
                      "only a final bill in the budget currency can be linked to a reservation after it was "
                      "recorded without one")
                if row["revision"] == revision:
                    if any(row[name] != value for name, value in content.items()):
                        raise BudgetError(REPORT_CONFLICT, "this revision is already recorded with other content; "
                                          "record a correction as a higher revision")
                    return {"budget_id": budget_id, "report_ref": report_ref, "revision": revision, "duplicate": True}
            if reservation_id is not None:
                held = self._one(cur, "SELECT provider FROM {s}.reservation WHERE budget_id=%s AND reservation_id=%s",
                                 (budget_id, reservation_id))
                if held is None:
                    raise BudgetError(NOT_FOUND, "no such reservation in this budget")
                _need(held["provider"] == provider, "the report is from another provider than the reservation")
            self._exec(cur, "INSERT INTO {s}.cost_report (workspace_id, provider, report_ref, revision, budget_id, "
                       "reservation_id, amount, currency, basis, final, evidence_ref, recorded_by, recorded_at) "
                       "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                       (*identity, revision, budget_id, reservation_id, amount, currency, basis, final, evidence_ref,
                        caller.principal_id, self._now(cur)))
            self._touch(cur, budget_id)
            return {"budget_id": budget_id, "report_ref": report_ref, "revision": revision, "duplicate": False}

        return self._run(caller, "record_cost", request, idempotency_key, apply)

    def status(self, caller: Caller, budget_id: str) -> dict[str, Any]:
        """Limit, holds, known and unknown cost, and residual exposure, from one snapshot."""
        with self._transaction("REPEATABLE READ, READ ONLY") as cur:
            return self._view(cur, self._budget(cur, caller, budget_id), self._now(cur))

    def commitment_scope(self, caller: Caller, budget_id: str) -> tuple[str, int]:
        """Return the canonical repository/work binding for an in-scope budget."""
        with self._transaction("REPEATABLE READ, READ ONLY") as cur:
            row = self._budget(cur, caller, budget_id)
            return row["repo_id"], row["work_item_id"]

    def reservation_scope(self, caller: Caller, reservation_id: str) -> tuple[str, int, str, str | None]:
        """Return the immutable work, attempt, and run binding for an in-scope hold."""
        with self._transaction("REPEATABLE READ, READ ONLY") as cur:
            row = self._one(cur, "SELECT b.repo_id, b.work_item_id, r.attempt_id, r.run_id FROM {s}.reservation r "
                            "JOIN {s}.budget b USING (budget_id) WHERE r.reservation_id=%s AND b.workspace_id=%s",
                            (reservation_id, caller.workspace_id))
            if row is None:
                raise BudgetError(NOT_FOUND, "no such reservation")
            return row["repo_id"], row["work_item_id"], row["attempt_id"], row["run_id"]

    def reservation_dispatch_scope(self, caller: Caller, reservation_id: str) -> tuple[str, str, int, str, str | None]:
        """Return the immutable hold-to-budget binding for dispatch authority."""
        with self._transaction("REPEATABLE READ, READ ONLY") as cur:
            row = self._one(cur, "SELECT b.budget_id, b.repo_id, b.work_item_id, r.attempt_id, r.run_id FROM {s}.reservation r "
                            "JOIN {s}.budget b USING (budget_id) WHERE r.reservation_id=%s AND b.workspace_id=%s",
                            (reservation_id, caller.workspace_id))
            if row is None:
                raise BudgetError(NOT_FOUND, "no such reservation")
            return row["budget_id"], row["repo_id"], row["work_item_id"], row["attempt_id"], row["run_id"]

    def operation_receipt(self, caller: Caller, *, operation: str, operation_key: str,
                          budget_id: str, repo_id: str, work_item_id: int, run_id: str,
                          attempt_id: str, reservation_id: str | None = None) -> dict[str, Any]:
        """Observe an exact committed reserve or dispatch mark for this owner.

        The caller already proved the current work relationship through the
        owner resolver. Journal absence says nothing about a pending call or
        a prior refusal; the read never acquires an effect lock or makes a hold.
        """
        _need(isinstance(caller, Caller), "caller must be a Caller")
        _text(caller.workspace_id, "workspace_id")
        _text(caller.principal_id, "principal_id")
        _need(operation in ("reserve", "mark-dispatched"), "unknown receipt operation")
        # The adapter's vk1: hash namespace cannot distinguish a transformed
        # old envelope key from an explicitly supplied alias. Direct keys
        # outside that namespace are unambiguous in the existing journal.
        _need(isinstance(operation_key, str) and _KEY.fullmatch(operation_key)
              and not operation_key.startswith("vk1:"), "operation_key must be a canonical direct idempotency key")
        _text(budget_id, "budget_id")
        _need(isinstance(repo_id, str) and _REPO.fullmatch(repo_id), "invalid canonical repository identifier")
        _count(work_item_id, "work_item_id", 1, 2**63 - 1)
        _need(isinstance(run_id, str) and _RUN.fullmatch(run_id), "run_id must be a sprintctl run identifier")
        _need(isinstance(attempt_id, str) and _ATTEMPT.fullmatch(attempt_id),
              "attempt_id must be a sprintctl attempt identifier")
        if reservation_id is not None:
            _text(reservation_id, "reservation_id")
        _need(operation != "mark-dispatched" or reservation_id is not None,
              "a mark-dispatched receipt requires the exact reservation_id")
        stored_operation = "mark_dispatched" if operation == "mark-dispatched" else "reserve"
        with self._transaction("REPEATABLE READ, READ ONLY") as cur:
            row = self._one(cur, "SELECT o.request_digest, o.result, r.reservation_id, r.phase, r.expires_at, r.cancel_state "
                            "FROM {s}.operation o "
                            "JOIN {s}.reservation r ON r.reservation_id=(o.result->>'reservation_id') "
                            "JOIN {s}.budget b ON b.budget_id=r.budget_id "
                            "WHERE o.workspace_id=%s AND o.principal_id=%s AND o.idempotency_key=%s "
                            "AND o.operation=%s AND b.workspace_id=o.workspace_id AND b.budget_id=%s "
                            "AND b.repo_id=%s AND b.work_item_id=%s AND r.run_id=%s AND r.attempt_id=%s",
                            (caller.workspace_id, caller.principal_id, operation_key, stored_operation,
                             budget_id, repo_id, work_item_id, run_id, attempt_id))
            if row is not None:
                result = row["result"]
                observed_id = row["reservation_id"]
                valid = (isinstance(result, dict) and result.get("reservation_id") == observed_id
                         and (reservation_id is None or reservation_id == observed_id))
                if valid and operation == "mark-dispatched":
                    # The immutable journal stores the exact response of the
                    # original mark, even if the reservation later finishes.
                    valid = (result.get("phase") == "dispatched" and result.get("attempt_id") == attempt_id
                             and result.get("run_id") == run_id
                             and row["request_digest"] == _digest(stored_operation, {"reservation_id": observed_id}))
                elif valid:
                    valid = (set(result) == {"reservation_id", "expires_at", "available_after"}
                             and isinstance(result["expires_at"], str)
                             and isinstance(result["available_after"], str))
                if valid:
                    return {"state": "confirmed", "operation": operation, "reservation_id": observed_id,
                            "current_phase": accounting.effective_phase(row, self._now(cur)),
                            "cancel_requested": row["cancel_state"] is not None}
            # Missing and mismatched scoped receipts have the same externally
            # visible outcome. Neither establishes a positive pre-effect refusal.
            raise BudgetError(NOT_FOUND, "no exact committed budget operation receipt")

    # -- plumbing -----------------------------------------------------------

    def _transition(self, caller: Caller, operation: str, reservation_id: str, extra: dict[str, Any], key: str,
                    change: Callable[[Any, dict[str, Any], datetime], dict[str, Any]]) -> dict[str, Any]:
        request = {"reservation_id": _text(reservation_id, "reservation_id"), **extra}

        def apply(cur: Any) -> dict[str, Any]:
            # Scoped to the workspace, so another one's reservation looks like one that does not exist.
            found = self._one(cur, "SELECT r.budget_id FROM {s}.reservation r JOIN {s}.budget b USING (budget_id) "
                              "WHERE r.reservation_id=%s AND b.workspace_id=%s", (reservation_id, caller.workspace_id))
            if found is None:
                raise BudgetError(NOT_FOUND, "no such reservation")
            budget = self._lock(cur, caller, found["budget_id"])
            # Read again: the row may have changed while this waited for the lock.
            row = self._one(cur, "SELECT * FROM {s}.reservation WHERE reservation_id=%s", (reservation_id,))
            now = self._now(cur)
            updates = change(cur, row, now)
            if updates:
                assignments = ", ".join(f"{name}=%s" for name in updates)
                self._exec(cur, f"UPDATE {{s}}.reservation SET {assignments} WHERE reservation_id=%s",
                           (*updates.values(), reservation_id))
                self._touch(cur, budget["budget_id"])
            view = self._view(cur, budget, now)
            return next(r for r in view["reservations"] if r["reservation_id"] == reservation_id)

        return self._run(caller, operation, request, key, apply)

    def _run(self, caller: Caller, operation: str, request: dict[str, Any], key: str,
             apply: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
        _need(isinstance(caller, Caller), "caller must be a Caller")
        _text(caller.workspace_id, "workspace_id")
        _text(caller.principal_id, "principal_id")
        _need(isinstance(key, str) and _KEY.fullmatch(key), "idempotency_key must match [A-Za-z0-9._:-]{8,128}")
        digest = _digest(operation, request)
        identity = (caller.workspace_id, caller.principal_id, key)
        # READ COMMITTED is what makes the reads after the budget lock current;
        # a session default of REPEATABLE READ would read the state before it.
        with self._transaction("READ COMMITTED") as cur:
            self._advisory(cur, _KEY_LOCK, identity)
            seen = self._one(cur, "SELECT operation, request_digest, result FROM {s}.operation WHERE workspace_id=%s "
                             "AND principal_id=%s AND idempotency_key=%s", identity)
            if seen is not None:
                if (seen["operation"], seen["request_digest"]) != (operation, digest):
                    raise BudgetError(IDEMPOTENCY_CONFLICT, "this key was used for another request")
                return {**seen["result"], "replayed": True}
            result = apply(cur)
            self._exec(cur, "INSERT INTO {s}.operation (workspace_id, principal_id, idempotency_key, operation, "
                       "request_digest, result, created_at) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s)",
                       (*identity, operation, digest, json.dumps(result), self._now(cur)))
        return {**result, "replayed": False}

    @contextmanager
    def _transaction(self, mode: str) -> Any:
        from psycopg.rows import dict_row

        with self._conn.transaction(), self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SET TRANSACTION ISOLATION LEVEL {mode}")
            yield cur

    def _now(self, cur: Any) -> datetime:
        # clock_timestamp(), not now(): now() is when the transaction began,
        # which can be long before it got the budget lock.
        return self._clock() if self._clock else self._one(cur, "SELECT clock_timestamp() AS at")["at"]

    def _advisory(self, cur: Any, lock_class: int, identity: tuple[str, ...]) -> None:
        name = hashlib.sha256(json.dumps(identity).encode()).digest()[:4]
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (lock_class, int.from_bytes(name, "big", signed=True)))

    def _budget(self, cur: Any, caller: Caller, budget_id: str, suffix: str = "") -> dict[str, Any]:
        row = self._one(cur, f"SELECT * FROM {{s}}.budget WHERE budget_id=%s AND workspace_id=%s{suffix}",
                        (budget_id, caller.workspace_id))
        if row is None:
            raise BudgetError(NOT_FOUND, "no such budget")
        return row

    def _lock(self, cur: Any, caller: Caller, budget_id: str) -> dict[str, Any]:
        return self._budget(cur, caller, budget_id, " FOR UPDATE")

    def _touch(self, cur: Any, budget_id: str) -> None:
        self._exec(cur, "UPDATE {s}.budget SET revision=revision+1 WHERE budget_id=%s", (budget_id,))

    def _view(self, cur: Any, budget: dict[str, Any], now: datetime) -> dict[str, Any]:
        reservations = self._all(cur, "SELECT * FROM {s}.reservation WHERE budget_id=%s "
                                 "ORDER BY created_at, reservation_id", (budget["budget_id"],))
        reports = self._all(cur, "SELECT * FROM {s}.cost_report WHERE budget_id=%s", (budget["budget_id"],))
        return accounting.budget_view(budget, reservations, reports, now)

    def _exec(self, cur: Any, sql: str, args: tuple[Any, ...]) -> None:
        cur.execute(sql.format(s=self._schema), args)

    def _one(self, cur: Any, sql: str, args: tuple[Any, ...] = ()) -> Any:
        self._exec(cur, sql, args)
        return cur.fetchone()

    def _all(self, cur: Any, sql: str, args: tuple[Any, ...]) -> list[Any]:
        self._exec(cur, sql, args)
        return cur.fetchall()
