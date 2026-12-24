"""Typed domain errors. ``code`` is the stable identifier."""

from __future__ import annotations

from typing import Any

INVALID = "invalid-argument"
NOT_FOUND = "not-found"
BUDGET_EXISTS = "budget-exists"
STALE_REVISION = "stale-revision"
UNKNOWN_ROUTE = "unknown-route"
INSUFFICIENT = "insufficient-headroom"
UNKNOWN_SPEND = "unknown-spend"
STATE_CONFLICT = "state-conflict"
REPORT_CONFLICT = "cost-report-conflict"
IDEMPOTENCY_CONFLICT = "idempotency-conflict"


class BudgetError(Exception):
    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details
