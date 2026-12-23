"""Classify a failed call: what went wrong, whether it took effect, what to do next.

The vocabulary is authored in contracts/domain/errors.tsp and the code
table is formats/error-codes.json. typescript/errors.ts follows the same rules.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from importlib import resources
import json
from typing import Any


@dataclass(frozen=True)
class ErrorClassification:
    code: str | None
    http_status: int | None
    category: str
    effect: str
    retry: str


@cache
def error_code_table() -> Mapping[str, Any]:
    return json.loads(resources.files(__package__).joinpath("formats", "error-codes.json")
                      .read_text(encoding="utf-8"))


@cache
def _categories() -> dict[str, str]:
    return {code: category for category, codes in error_code_table()["categories"].items()
            for code in codes}


def _from_status(status: int | None) -> str:
    if status is None or status >= 500 or status < 400:
        return "unsupported" if status == 501 else "unavailable"
    return {401: "denied", 403: "denied", 404: "not-found", 409: "conflict", 410: "conflict",
            408: "unavailable", 412: "stale-revision", 413: "limit", 426: "unsupported",
            429: "limit"}.get(status, "validation")


def classify_error(code: str | None, http_status: int | None, *, read_only: bool,
                   idempotency_key: bool = False, sent: bool = True) -> ErrorClassification:
    """Classify one failure.

    ``code`` is the owner's code, or None when no envelope arrived (timeout, lost
    connection, proxy error page). ``http_status`` is None when no response
    arrived. ``read_only`` comes from the catalog's execution_semantics.
    ``sent=False`` only when the request certainly never left the caller.

    A 404 without an owner code can come from a proxy, so it is "unavailable",
    not "not-found".
    """
    table = error_code_table()
    if code in table["no_owner_code"]:
        code = None
    known = _categories().get(code) if code is not None else None
    category = known or _from_status(http_status)
    if code is None and category == "not-found":
        category = "unavailable"

    if read_only or not sent or code in table["effect_none"]:
        effect = "none"
    elif code in table["effect_unknown"] or http_status == 408:
        effect = "unknown"
    elif code is None:
        # Without an owner envelope only an authentication or size refusal is
        # certain to have stopped before the owner.
        effect = "none" if http_status in (401, 403, 413, 426, 429) else "unknown"
    else:
        effect = "none" if http_status is not None and 400 <= http_status < 500 else "unknown"

    if effect == "unknown":
        return ErrorClassification(code, http_status, "unknown-effect", effect,
                                   "resend-same-key" if idempotency_key else "reconcile-first")
    if category == "stale-revision":
        retry = "refresh-first"
    elif category == "unavailable":
        retry = "retry-later"
    elif category == "limit" and (code in table["retry_later"] or (known is None and http_status == 429)):
        retry = "retry-later"
    else:
        retry = "do-not-retry"
    return ErrorClassification(code, http_status, category, effect, retry)
