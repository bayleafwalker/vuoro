"""Budget-only identity; generic read/reserve authorities are never granted."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from types import MappingProxyType
import re

from .identity import Identity, IdentityResolutionError

AUTHORITY = "budget:dispatch"
CHECK_PATH = "/internal/budget-dispatch/v1/authorize"
WORK_PROOF_PATH = "/internal/budget-dispatch/v1/work-proof"
WORK_PROOF_OPERATION = "work.proof.read-v1"
WORK_PROOF_REQUEST_SCHEMA = "budget-dispatch-work-proof-request/v1"
ASSERTION_SCHEMA = "budget-dispatch-assertion/v1"
OPERATIONS = {"budget.reservation.reserve-v1": "budget:reserve",
              "budget.reservation.mark-dispatched-v1": "budget:reserve",
              "budget.reservation.operation-receipt-v1": "budget:read"}


@dataclass(frozen=True)
class BudgetDispatchIdentity(Identity):
    budget_dispatch_scope: Mapping | None = None
    budget_dispatch_phase: str = ""
    budget_dispatch_operation: str = ""
    budget_dispatch_body_sha256: str = ""
    budget_dispatch_nonce: str = ""

    def permits(self, operation, arguments, repo_id, *, phase="dispatch"):
        scope = self.budget_dispatch_scope
        return (scope is not None and self.budget_dispatch_phase == phase and operation in OPERATIONS
                and operation == self.budget_dispatch_operation and repo_id == scope["repo_id"]
                and isinstance(arguments, Mapping) and all(arguments.get(field) == scope[field]
                    for field in ("repo_id", "work_item_id", "run_id", "attempt_id"))
                and (operation == "budget.reservation.mark-dispatched-v1" or arguments.get("budget_id") == scope["budget_id"])
                and self.expires_at is not None and self.expires_at > datetime.now(timezone.utc))


@dataclass(frozen=True)
class BudgetDispatchScopeVerifier:
    """Scope protocol supplied by the explicitly composed budget owner."""

    scope_document: Callable[[object], dict]
    assert_identity_scope: Callable[[Identity, Mapping], None]
    work_proof_enabled: bool = False

    def __post_init__(self):
        if not callable(self.scope_document) or not callable(self.assert_identity_scope) or type(self.work_proof_enabled) is not bool:
            raise TypeError("budget dispatch owner scope verifier is unavailable")


def _claim_route(claim, request, verifier, identity_fields):
    phase, operation = claim["phase"], claim["operation"]
    if phase == "proof":
        return (verifier.work_proof_enabled and operation == WORK_PROOF_OPERATION
                and request.url.path == WORK_PROOF_PATH
                and "vuoro:work.claim" in (identity_fields.get("oauth_scopes") or ()))
    return (operation in OPERATIONS and phase in {"check", "dispatch"}
            and request.url.path == (CHECK_PATH if phase == "check" else "/api/invoke/v1"))


def verify_claim(claim, identity_fields, request, *, verifier, proof):
    """Only a dedicated direct, body-bound signed claim can create this class."""
    try:
        if (not isinstance(verifier, BudgetDispatchScopeVerifier) or proof is not None or identity_fields["authorities"] != frozenset({AUTHORITY})
                or type(claim) is not dict or set(claim) != {"schema_version", "scope", "phase", "operation", "body_sha256", "nonce"}
                or claim["schema_version"] != ASSERTION_SCHEMA or request.method != "POST"
                or not _claim_route(claim, request, verifier, identity_fields)
                or request.url.query or not identity_fields["oauth_resource"] or not identity_fields["oauth_scopes"]
                or type(claim["body_sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", claim["body_sha256"])
                or type(claim["nonce"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", claim["nonce"])):
            raise ValueError
        body = getattr(request.state, "vuoro_invocation_body", None)
        if not isinstance(body, bytes) or len(body) > 32768 or sha256(body).hexdigest() != claim["body_sha256"]:
            raise ValueError
        scope = verifier.scope_document(claim["scope"])
        if type(scope) is not dict:
            raise ValueError
        scope = dict(scope)
        identity = BudgetDispatchIdentity(**identity_fields, budget_dispatch_scope=MappingProxyType(scope),
            budget_dispatch_phase=claim["phase"], budget_dispatch_operation=claim["operation"],
            budget_dispatch_body_sha256=claim["body_sha256"], budget_dispatch_nonce=claim["nonce"])
        verifier.assert_identity_scope(identity, identity.budget_dispatch_scope)
        return identity
    except (ImportError, ValueError, TypeError, KeyError, PermissionError, IdentityResolutionError):
        raise IdentityResolutionError("budget dispatch identity is unavailable") from None
