"""Owner adapter source for the versioned ``budget.*`` served operations.

This module is intentionally not pinned by vuoro-service yet. Composition must
provide an owner resolver that proves the repository/work/attempt relationship
from Sprintctl's authoritative state; request IDs and identity.attempt_id alone
are never treated as proof.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
import re
from typing import Any, Callable, Mapping

from .errors import BudgetError
from .migrations import DEFAULT_SCHEMA, DOMAIN_API_VERSION, SchemaCompatibilityError
from .store import BudgetStore, Caller

DOMAIN_NAME = "budget"
API_VERSION = DOMAIN_API_VERSION
SCHEMA_VERSION = "commitment-budget-schema/v1"
AUTHORITIES = {
    "limit": "budget:limit-set",
    "cost": "budget:cost-report",
    "reserve": "budget:reserve",
    "read": "budget:read",
}


@dataclass(frozen=True)
class OwnerScope:
    """Facts returned by the owning work system, not copied from the request."""

    workspace_id: str
    principal_id: str
    repo_id: str
    work_item_id: int
    attempt_id: str | None = None


OwnerResolver = Callable[..., OwnerScope | None]
StoreFactory = Callable[[], BudgetStore]
OperationDefinitionFactory = Callable[..., Any]


class SprintctlOwnerResolver:
    """Resolve budget ownership through Sprintctl's served owner APIs."""

    def __init__(self, work_application: Any):
        self._work = work_application

    def __call__(self, *, context: Any, repo_id: str, work_item_id: int,
                 attempt_id: str | None, run_id: str | None,
                 require_active_lease: bool) -> OwnerScope:
        from dataclasses import replace

        if not callable(getattr(self._work, "invoke", None)):
            raise PermissionError("Sprintctl owner application is unavailable")
        owner_context = replace(context, repo_id=repo_id)

        def invoke(operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
            try:
                result = self._work.invoke(operation, arguments, owner_context)
            except Exception as error:
                raise PermissionError("Sprintctl did not establish the requested owner relationship") from error
            if not isinstance(result, Mapping):
                raise PermissionError("Sprintctl returned an invalid owner proof")
            return dict(result)

        item = invoke("work.read.item", {"item_id": work_item_id})
        if item.get("repo_id") != repo_id:
            raise PermissionError("Sprintctl item belongs to another repository")
        identity = context.identity
        workspace_id = getattr(identity, "workspace_id", None)
        principal_id = getattr(identity, "principal_id", None)
        if not isinstance(workspace_id, str) or not isinstance(principal_id, str):
            raise PermissionError("budget owner proof requires a bound principal and workspace")
        if attempt_id is None and run_id is None:
            return OwnerScope(workspace_id, principal_id, repo_id, work_item_id)
        invocation_id = getattr(identity, "invocation_id", None)
        verified_attempt = getattr(identity, "attempt_id", None)
        epoch = getattr(identity, "principal_epoch", None)
        if (not isinstance(run_id, str) or not isinstance(invocation_id, str)
                or not isinstance(verified_attempt, str) or verified_attempt != attempt_id
                or isinstance(epoch, bool) or not isinstance(epoch, int)):
            raise PermissionError("budget operation requires an explicit run and verified invocation correlation")
        receipt = invoke("work.run.invocation-receipt-get-v1", {
            "run_id": run_id, "invocation_id": invocation_id, "attempt_id": verified_attempt,
        })
        binding = receipt.get("owner_binding")
        if (receipt.get("repo_id") != repo_id or receipt.get("owner_record_id") != run_id
                or receipt.get("attempt_id") != verified_attempt or not isinstance(binding, Mapping)
                or binding.get("workspace_id") != workspace_id
                or binding.get("principal_id") != principal_id
                or binding.get("principal_epoch") != epoch
                or binding.get("client_id") != getattr(identity, "client_id", None)
                or binding.get("grant_id") != getattr(identity, "grant_id", None)):
            raise PermissionError("Sprintctl receipt does not bind this run to the current invocation")
        leases = invoke("work.lease.read-v1", {"item_id": work_item_id})
        rows = leases.get("leases")
        if not isinstance(rows, list):
            raise PermissionError("Sprintctl lease response is incomplete")
        associated = [row for row in rows if isinstance(row, Mapping)
                      and row.get("run_id") == run_id and row.get("item_id") == work_item_id
                      and row.get("principal_id") == principal_id
                      and row.get("workspace_id") == workspace_id]
        if not associated:
            raise PermissionError("Sprintctl has no lease associating this run with the work item")
        if require_active_lease:
            current = leases.get("current_lease")
            if (not isinstance(current, Mapping) or current.get("run_id") != run_id
                    or current.get("item_id") != work_item_id or current.get("principal_id") != principal_id
                    or current.get("workspace_id") != workspace_id or current.get("state") != "active"
                    or current.get("stale") is not False):
                raise PermissionError("Sprintctl run does not hold the current active work lease")
        return OwnerScope(workspace_id, principal_id, repo_id, work_item_id, verified_attempt)


def _obj(properties: Mapping[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object", "properties": dict(properties), "required": list(required),
            "additionalProperties": False}


_TEXT = {"type": "string", "minLength": 1}
_REPO = r"^[a-z0-9][a-z0-9._:/-]{0,511}$"
_AMOUNT = {"type": "string", "maxLength": 31, "pattern": r"^(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,12})?$",
           "description": "Exact nonnegative decimal text; JSON floating point is not accepted."}
_MONEY = {"type": "string", "maxLength": 93,
          "pattern": r"^(?:0|[1-9][0-9]{0,79})(?:\.[0-9]{1,12})?$"}
_SIGNED_MONEY = {"type": "string", "maxLength": 94,
                 "pattern": r"^-?(?:0|[1-9][0-9]{0,79})(?:\.[0-9]{1,12})?$"}
_ATTEMPT = {"type": "string", "pattern": r"^(?:att|attempt)_[0-9A-HJKMNP-TV-Z]{26}$"}
_RUN = {"type": "string", "pattern": r"^run_[0-9A-HJKMNP-TV-Z]{26}$"}
_SCOPE = {"repo_id": _TEXT, "work_item_id": {"type": "integer", "minimum": 1}}


def catalog_operation_specs() -> tuple[dict[str, Any], ...]:
    """Versioned owner-source operation contracts (not yet a released catalog)."""
    def spec(name: str, props: dict[str, Any], required: tuple[str, ...], result: dict[str, Any],
             authority: str, semantic: str = "write", idem: str = "required") -> dict[str, Any]:
        group = "commitment" if name in {"create", "set-limit", "status"} else "cost" if name == "record-cost" else "reservation"
        return {"name": f"budget.{group}.{name}-v1", "owning_domain": DOMAIN_NAME,
                "input_schema": _obj(props, required), "result_schema": _obj(result, tuple(result)),
                "required_authority": authority, "execution_semantics": semantic,
                "idempotency": idem, "repo_scoped": True}
    budget_id = {"budget_id": _TEXT}
    return (
        spec("create", {**_SCOPE, "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
                         "limit": _AMOUNT},
             ("repo_id", "work_item_id", "currency", "limit"),
             {"budget_id": _TEXT, "revision": {"type": "integer"}, "replayed": {"type": "boolean"}}, AUTHORITIES["limit"]),
        spec("set-limit", {**budget_id, **_SCOPE, "limit": _AMOUNT, "expected_revision": {"type": "integer", "minimum": 1, "maximum": 9223372036854775807}},
             ("budget_id", "repo_id", "work_item_id", "limit", "expected_revision"),
             {"budget_id": _TEXT, "revision": {"type": "integer"}, "replayed": {"type": "boolean"}}, AUTHORITIES["limit"]),
        spec("reserve", {**budget_id, **_SCOPE, "attempt_id": _ATTEMPT, "run_id": _RUN,
                         "provider": _TEXT, "route": _TEXT, "amount": _AMOUNT, "hold_seconds": {"type": "integer", "minimum": 1, "maximum": 86400},
                         },
             ("budget_id", "repo_id", "work_item_id", "attempt_id", "run_id", "provider", "route", "amount"),
             {"reservation_id": _TEXT, "expires_at": _TEXT, "available_after": _AMOUNT,
              "replayed": {"type": "boolean"}}, AUTHORITIES["reserve"]),
        spec("mark-dispatched", {"reservation_id": _TEXT, "repo_id": _TEXT, "work_item_id": {"type": "integer"},
                                  "attempt_id": _ATTEMPT, "run_id": _RUN},
             ("reservation_id", "repo_id", "work_item_id", "attempt_id", "run_id"),
             {"phase": _TEXT, "replayed": {"type": "boolean"}}, AUTHORITIES["reserve"]),
        spec("mark-finished", {"reservation_id": _TEXT, "repo_id": _TEXT, "work_item_id": {"type": "integer"},
                               "attempt_id": _ATTEMPT, "run_id": _RUN, "provider_end": {"enum": ["completed", "failed", "cancelled"]},
                               },
             ("reservation_id", "repo_id", "work_item_id", "attempt_id", "run_id", "provider_end"),
             {"phase": _TEXT, "replayed": {"type": "boolean"}},
             AUTHORITIES["reserve"]),
        spec("cancel", {"reservation_id": _TEXT, "repo_id": _TEXT, "work_item_id": {"type": "integer"},
                         "attempt_id": _ATTEMPT, "run_id": _RUN},
             ("reservation_id", "repo_id", "work_item_id", "attempt_id", "run_id"),
             {"phase": _TEXT, "replayed": {"type": "boolean"}}, AUTHORITIES["reserve"]),
        spec("record-cost", {**budget_id, **_SCOPE, "attempt_id": {"type": ["string", "null"]},
                              "provider": _TEXT, "report_ref": _TEXT, "basis": _TEXT,
                              "amount": {"oneOf": [_AMOUNT, {"type": "null"}]}, "currency": {"type": ["string", "null"]},
                              "final": {"type": "boolean"}, "evidence_ref": _TEXT,
                              "revision": {"type": "integer", "minimum": 1, "maximum": 2147483647}, "reservation_id": {"type": ["string", "null"]},
                              },
             ("budget_id", "repo_id", "work_item_id", "provider", "report_ref", "basis", "final", "evidence_ref", "revision"),
             {"budget_id": _TEXT, "report_ref": _TEXT, "revision": {"type": "integer"},
              "duplicate": {"type": "boolean"}, "replayed": {"type": "boolean"}}, AUTHORITIES["cost"]),
        spec("status", {**budget_id, **_SCOPE}, ("budget_id", "repo_id", "work_item_id"),
             {"budget_id": _TEXT, "commitment": _obj({"repo_id": _TEXT, "work_item_id": {"type": "integer"}}, ("repo_id", "work_item_id")),
              "admission": _TEXT, "currency": _TEXT, "limit": _AMOUNT,
              "revision": {"type": "integer", "minimum": 1}, "available": _SIGNED_MONEY,
              "over_limit": _MONEY, "committed": _MONEY,
              "billed_cost": _obj({"known_totals": {"type": "object", "additionalProperties": _MONEY},
                  **{k: {"type": "integer", "minimum": 0} for k in ("known_reservations", "unknown_reservations", "not_incurred_reservations", "unknown_unreserved_reports", "unsettled_unreserved_reports")}},
                  ("known_totals", "known_reservations", "unknown_reservations", "not_incurred_reservations", "unknown_unreserved_reports", "unsettled_unreserved_reports")),
              "residual_exposure": _obj({"unbilled_holds": _MONEY, "beyond_reservations_known": _MONEY,
                  "beyond_reservations_unknown": {"type": "integer", "minimum": 0}, "overdue_bills": {"type": "integer", "minimum": 0}},
                  ("unbilled_holds", "beyond_reservations_known", "beyond_reservations_unknown", "overdue_bills")),
              "attempts": {"type": "array", "items": _obj({"attempt_id": _ATTEMPT, "committed": _MONEY,
                  "known_cost": {"oneOf": [_MONEY, {"type": "null"}]}, "currency": {"oneOf": [_TEXT, {"type": "null"}]}},
                  ("attempt_id", "committed", "known_cost", "currency"))},
              "reservations": {"type": "array", "items": _obj({
                  "reservation_id": _TEXT, "attempt_id": _ATTEMPT, "run_id": {"oneOf": [_RUN, {"type": "null"}]},
                  "provider": _TEXT, "route": _TEXT,
                  "phase": {"enum": ["held", "dispatched", "finished", "released", "expired"]},
                  "reserved": _MONEY, "committed": _MONEY,
                  "billed": {"oneOf": [_MONEY, {"type": "null"}]},
                  "estimated": {"oneOf": [_MONEY, {"type": "null"}]},
                  "cost_state": {"enum": ["known", "not-incurred", "partial", "estimated", "unknown"]},
                  "bill_overdue": {"oneOf": [{"type": "boolean"}, {"type": "null"}]},
                  "control": _obj({"type": _TEXT, "scope": _TEXT, "label": _TEXT,
                      "enforced_limit": {"oneOf": [_MONEY, {"type": "null"}]},
                      "enforcement_delay_seconds": {"oneOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]},
                      "reporting_delay_seconds": {"oneOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]}},
                      ("type", "scope", "label", "enforced_limit", "enforcement_delay_seconds", "reporting_delay_seconds")),
                  "residual_exposure": _obj({"unbilled_hold": _MONEY,
                      "beyond_reservation": _obj({"status": {"enum": ["none", "unknown", "bounded"]},
                          "amount": {"oneOf": [_MONEY, {"type": "null"}]}, "reason": _TEXT},
                          ("status", "amount", "reason"))}, ("unbilled_hold", "beyond_reservation")),
                  "cancellation": _obj({"state": {"enum": ["none", "before_dispatch", "in_flight", "in_flight_ended", "after_completion", "contradicted", "settled"]},
                      "work_in_flight": {"enum": ["possible", "no"]}, "hold_retained": {"type": "boolean"},
                      "explanation": _TEXT}, ("state", "work_in_flight", "hold_retained", "explanation")),
                  "expires_at": _TEXT},
                  ("reservation_id", "attempt_id", "run_id", "provider", "route", "phase", "reserved", "committed", "billed", "estimated", "cost_state", "bill_overdue", "control", "residual_exposure", "cancellation", "expires_at"))}},
             AUTHORITIES["read"], "read", "not-allowed"),
    )


def principal_from_context(context: Any) -> Caller:
    identity = getattr(context, "identity", None)
    workspace_id = getattr(identity, "workspace_id", None)
    principal_id = getattr(identity, "principal_id", None)
    if not isinstance(workspace_id, str) or not workspace_id or not isinstance(principal_id, str) or not principal_id:
        raise PermissionError("budget operation requires authenticated workspace and principal")
    return Caller(workspace_id, principal_id)


class BudgetApplication:
    """Request adapter; the service supplies stores and authoritative work resolution."""

    def __init__(self, store_factory: StoreFactory, owner_resolver: OwnerResolver | None):
        self._store_factory = store_factory
        self._owner_resolver = owner_resolver

    @classmethod
    def from_dsn(cls, dsn: str, *, runtime_role: str, owner_resolver: OwnerResolver | None,
                 schema: str = DEFAULT_SCHEMA) -> "BudgetApplication":
        if not isinstance(runtime_role, str) or not runtime_role.strip():
            raise ValueError("budget runtime_role must be configured explicitly")
        def make_store() -> BudgetStore:
            import psycopg
            connection = psycopg.connect(dsn, autocommit=True)
            try:
                return BudgetStore(connection, schema=schema, runtime_role=runtime_role)
            except BaseException:
                connection.close()
                raise
        return cls(make_store, owner_resolver)

    @contextmanager
    def _store(self):
        store = self._store_factory()
        try:
            yield store
        finally:
            connection = getattr(store, "_conn", None)
            if connection is not None:
                connection.close()

    def compatibility(self) -> dict[str, Any]:
        try:
            with self._store() as store:
                return {"compatible": True, "domain_api_version": API_VERSION,
                        "schema_version": SCHEMA_VERSION, "runtime_role": store.runtime_role}
        except SchemaCompatibilityError as error:
            return {"compatible": False, "domain_api_version": API_VERSION, "reason": str(error)}

    def _scope(self, context: Any, args: Mapping[str, Any], *, attempt: bool = False,
               require_active_lease: bool = False) -> tuple[Caller, str, int, str | None]:
        caller = principal_from_context(context)
        repo_id = getattr(context, "repo_id", None)
        if (not isinstance(repo_id, str) or repo_id != args.get("repo_id")
                or not re.fullmatch(_REPO, repo_id)):
            raise PermissionError("budget repository must match the authenticated invocation scope")
        work_item_id = args.get("work_item_id")
        if type(work_item_id) is not int or work_item_id < 1:
            raise PermissionError("budget work item must be a positive owner identifier")
        attempt_id = args.get("attempt_id")
        self._resolve(caller, repo_id, work_item_id, attempt_id if attempt else None,
                      context=context, run_id=args.get("run_id"),
                      require_active_lease=require_active_lease)
        return caller, repo_id, work_item_id, attempt_id

    def _resolve(self, caller: Caller, repo_id: str, work_item_id: int, attempt_id: str | None,
                 *, context: Any, run_id: str | None = None,
                 require_active_lease: bool = False) -> None:
        if self._owner_resolver is None:
            raise PermissionError("budget owner relationship resolver is not configured")
        resolved = self._owner_resolver(workspace_id=caller.workspace_id, principal_id=caller.principal_id,
                                        repo_id=repo_id, work_item_id=work_item_id,
                                        attempt_id=attempt_id, context=context, run_id=run_id,
                                        require_active_lease=require_active_lease)
        if (not isinstance(resolved, OwnerScope) or resolved.workspace_id != caller.workspace_id
                or resolved.principal_id != caller.principal_id or resolved.repo_id != repo_id
                or resolved.work_item_id != work_item_id
                or resolved.attempt_id != attempt_id):
            raise PermissionError("budget work or attempt is not owned by the authenticated scope")

    async def invoke(self, name: str, args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self._invoke, name, args, context)

    def _invoke(self, name: str, a: Mapping[str, Any], context: Any) -> dict[str, Any]:
        authority = (AUTHORITIES["limit"] if name in {"create", "set-limit"}
                    else AUTHORITIES["cost"] if name == "record-cost"
                    else AUTHORITIES["read"] if name == "status"
                    else AUTHORITIES["reserve"])
        held = frozenset(getattr(getattr(context, "identity", None), "authorities", ()))
        if authority not in held:
            raise PermissionError(f"budget operation requires {authority}")
        if name in {"create", "set-limit", "status", "record-cost", "reserve"}:
            caller, repo_id, work_id, attempt_id = self._scope(
                context, a, attempt=name == "reserve",
                require_active_lease=name == "reserve")
        else:
            caller, repo_id, work_id, attempt_id = self._scope(context, a, attempt=True)
        with self._store() as store:
            if "budget_id" in a:
                actual_repo, actual_work = store.commitment_scope(caller, a["budget_id"])
                if (actual_repo, actual_work) != (repo_id, work_id):
                    raise PermissionError("budget does not belong to the authenticated repository and work item")
            if name in {"mark-dispatched", "mark-finished", "cancel"}:
                actual_repo, actual_work, actual_attempt, actual_run = store.reservation_scope(caller, a["reservation_id"])
                if (actual_repo, actual_work, actual_attempt, actual_run) != (repo_id, work_id, attempt_id, a.get("run_id")):
                    raise PermissionError("reservation does not belong to the authenticated work attempt")
                self._resolve(caller, repo_id, work_id, attempt_id, context=context,
                              run_id=a["run_id"], require_active_lease=name == "mark-dispatched")
            if name == "record-cost" and a.get("reservation_id") is not None:
                actual_repo, actual_work, actual_attempt, actual_run = store.reservation_scope(caller, a["reservation_id"])
                if (actual_repo, actual_work) != (repo_id, work_id):
                    raise PermissionError("cost reservation does not belong to the authenticated work item")
                if attempt_id is not None and actual_attempt != attempt_id:
                    raise PermissionError("cost reservation does not belong to the reported attempt")
                self._resolve(caller, repo_id, work_id, actual_attempt, context=context,
                              run_id=actual_run, require_active_lease=False)
            elif name == "record-cost" and a.get("attempt_id") is not None:
                raise PermissionError("an attempt can be reported only through its owner-validated reservation")
            key = store_idempotency_key(context)
            if name == "create":
                result = store.create_budget(caller, repo_id=repo_id, work_item_id=work_id, currency=a["currency"], limit=Decimal(a["limit"]), idempotency_key=key)
            elif name == "set-limit":
                result = store.set_limit(caller, a["budget_id"], limit=Decimal(a["limit"]), expected_revision=a["expected_revision"], idempotency_key=key)
            elif name == "reserve":
                result = store.reserve(caller, a["budget_id"], attempt_id=attempt_id, run_id=a["run_id"], provider=a["provider"], route=a["route"], amount=Decimal(a["amount"]), hold_seconds=a.get("hold_seconds", 900), idempotency_key=key)
            elif name == "mark-dispatched":
                result = store.mark_dispatched(caller, a["reservation_id"], idempotency_key=key)
            elif name == "mark-finished":
                result = store.mark_finished(caller, a["reservation_id"], provider_end=a["provider_end"],
                                             idempotency_key=key)
            elif name == "cancel":
                result = store.cancel(caller, a["reservation_id"], idempotency_key=key)
            elif name == "record-cost":
                result = store.record_cost(caller, a["budget_id"], provider=a["provider"], report_ref=a["report_ref"], basis=a["basis"], amount=None if a.get("amount") is None else Decimal(a["amount"]), currency=a.get("currency"), final=a["final"], evidence_ref=a["evidence_ref"], revision=a["revision"], reservation_id=a.get("reservation_id"), idempotency_key=key)
            elif name == "status":
                result = store.status(caller, a["budget_id"])
            else:
                raise ValueError(f"unknown budget operation {name}")
            return result


def store_idempotency_key(context: Any) -> str | None:
    """Use the invocation envelope key and map it to the budget store grammar."""
    import hashlib
    key = getattr(context, "idempotency_key", None)
    if key is None:
        return None
    if re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", key):
        return key
    return "vk1:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def _load_operation_definition(**values: Any) -> Any:
    from vuoro_service.contracts import OperationDefinition
    return OperationDefinition(**values)


def register_budget_catalog(registry: Any, application: BudgetApplication,
                            *, operation_definition_factory: OperationDefinitionFactory = _load_operation_definition) -> None:
    """Register owner-source operations; service pinning is a later release step."""
    for spec in catalog_operation_specs():
        name = spec["name"].removesuffix("-v1").rsplit(".", 1)[-1]
        projected = frozenset(spec["result_schema"]["properties"])
        async def handler(arguments: Any, context: Any, operation: str = name,
                          allowed: frozenset[str] = projected) -> dict[str, Any]:
            try:
                result = await application.invoke(operation, arguments, context)
            except PermissionError as error:
                from vuoro_service.catalog import OperationRejectedError
                raise OperationRejectedError("authority-required", str(error), http_status=403) from error
            except BudgetError as error:
                from vuoro_service.catalog import OperationRejectedError
                status = 404 if error.code == "not-found" else 422 if error.code in {"invalid-argument", "unknown-route"} else 409
                raise OperationRejectedError(error.code, error.message, http_status=status) from error
            return {key: value for key, value in result.items() if key in allowed}
        registry.register(operation_definition_factory(**spec), handler)
