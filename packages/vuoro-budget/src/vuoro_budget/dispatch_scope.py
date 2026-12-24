"""Closed operator-enrolled dispatch authority; current owner proof remains mandatory."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Mapping

AUTHORITY = "budget:dispatch"
SCHEMA = "budget-dispatch-scope/v1"
ENROLLMENT_SCHEMA = "budget-dispatch-enrollments/v1"
ASSERTION_SCHEMA = "budget-dispatch-assertion/v1"
CHECK_SCHEMA = "budget-dispatch-owner-read/v1"
CHECK_PATH = "/internal/budget-dispatch/v1/authorize"
OPERATIONS = {
    "budget.reservation.reserve-v1": "reserve",
    "budget.reservation.mark-dispatched-v1": "mark-dispatched",
    "budget.reservation.operation-receipt-v1": "operation-receipt",
}
FIELDS = {"schema_version", "enrollment_id", "principal_id", "workspace_id", "repo_id", "work_item_id",
          "run_id", "attempt_id", "invocation_id", "client_id", "grant_id", "lease_id", "lease_generation", "budget_id"}
_ULID = "[0-9A-HJKMNP-TV-Z]{26}"
_MAX_FILE = 1024 * 1024


def _valid(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def scope_document(value):
    if not isinstance(value, Mapping) or set(value) != FIELDS or value["schema_version"] != SCHEMA:
        raise ValueError("invalid budget dispatch scope")
    patterns = {"enrollment_id": "[A-Za-z0-9._:-]{1,128}", "principal_id": ".{1,512}:[^:\\s]+:(0|[1-9][0-9]*)",
                "workspace_id": _ULID, "repo_id": "[a-z0-9][a-z0-9._:/-]{0,255}", "work_item_id": "[1-9][0-9]{0,18}",
                "run_id": "run_" + _ULID, "attempt_id": "att_" + _ULID, "invocation_id": "inv_" + _ULID,
                "client_id": "[\\x21-\\x7e]{1,256}", "grant_id": "[\\x21-\\x7e]{1,256}",
                "lease_id": "lease_" + _ULID, "budget_id": "bud_[a-f0-9]{32}"}
    if (not all(_valid(value[key], pattern) for key, pattern in patterns.items())
            or int(value["work_item_id"]) > 2**63 - 1 or type(value["lease_generation"]) is not int
            or not 1 <= value["lease_generation"] <= 2**53 - 1):
        raise ValueError("invalid budget dispatch scope")
    return dict(value)


def scope_digest(scope):
    return hashlib.sha256(json.dumps(scope_document(scope), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def assert_identity_scope(identity, scope):
    checks = ("workspace_id", "principal_id", "client_id", "grant_id", "invocation_id", "attempt_id")
    if (any(getattr(identity, field, None) != scope[field] for field in checks)
            or frozenset(getattr(identity, "repo_ids", ())) != {scope["repo_id"]}
            or frozenset(getattr(identity, "authorities", ())) != {AUTHORITY}):
        raise PermissionError("budget dispatch scope unavailable")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate enrollment member")
        result[key] = value
    return result


class DispatchEnrollmentFile:
    """Owner-controlled atomic file; read anew for every check and effect."""

    def __init__(self, path: Path):
        if not isinstance(path, Path) or not path.is_absolute():
            raise ValueError("budget dispatch enrollment path must be absolute")
        self.path = path
        self._read()

    def _read(self):
        # Projected owner configuration may resolve through an atomic symlink;
        # the opened object must still be a regular, non-group/world-writable file.
        descriptor = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(descriptor, "rb") as source:
            mode = os.fstat(source.fileno()).st_mode
            if not stat.S_ISREG(mode) or mode & 0o022:
                raise ValueError("budget dispatch enrollment unavailable")
            raw = source.read(_MAX_FILE + 1)
        if not 0 < len(raw) <= _MAX_FILE:
            raise ValueError("budget dispatch enrollment unavailable")
        doc = json.loads(raw, object_pairs_hook=_unique)
        if (type(doc) is not dict or set(doc) != {"schema_version", "enrollments"}
                or doc["schema_version"] != ENROLLMENT_SCHEMA or type(doc["enrollments"]) is not list
                or len(doc["enrollments"]) > 1000):
            raise ValueError("budget dispatch enrollment unavailable")
        rows = {}
        for entry in doc["enrollments"]:
            if (type(entry) is not dict or set(entry) != {"scope", "expires_at", "active"}
                    or type(entry["active"]) is not bool or type(entry["expires_at"]) is not int
                    or not 0 < entry["expires_at"] <= 253402300799):
                raise ValueError("budget dispatch enrollment unavailable")
            scope = scope_document(entry["scope"])
            if scope["enrollment_id"] in rows:
                raise ValueError("budget dispatch enrollment unavailable")
            rows[scope["enrollment_id"]] = entry
        return rows

    def require(self, scope):
        try:
            exact = scope_document(scope)
            row = self._read().get(exact["enrollment_id"])
            if row and row["scope"] == exact and row["active"] and row["expires_at"] > time.time():
                return row["expires_at"]
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        raise PermissionError("budget dispatch enrollment unavailable")
