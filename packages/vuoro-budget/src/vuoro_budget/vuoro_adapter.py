"""Owner adapter source for the versioned ``budget.*`` served operations.

This module is intentionally not pinned by vuoro-service yet. Composition must
provide an owner resolver that proves the repository/work/attempt relationship
from Sprintctl's authoritative state; request IDs and identity.attempt_id alone
are never treated as proof.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime, timezone
import time
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable, Mapping

from ._connect import connect
from .errors import BudgetError
from .dispatch_scope import (AUTHORITY as DISPATCH_AUTHORITY, OPERATIONS as DISPATCH_OPERATIONS,
                             CHECK_SCHEMA, DispatchEnrollmentFile, assert_identity_scope, scope_document, scope_digest)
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
    lease_id: str | None = None
    lease_generation: int | None = None
    work_proof: dict[str, Any] | None = None


OwnerResolver = Callable[..., OwnerScope | None]
StoreFactory = Callable[[], BudgetStore]
OperationDefinitionFactory = Callable[..., Any]


class SprintctlOwnerResolver:
    """Resolve budget ownership through Sprintctl's served owner APIs."""

    def __init__(self, work_application: Any):
        self._work = work_application

    def __call__(self, *, context: Any, repo_id: str, work_item_id: int,
                 attempt_id: str | None, run_id: str | None,
                 require_active_lease: bool, workspace_id: str,
                 principal_id: str) -> OwnerScope:
        from dataclasses import replace

        if not callable(getattr(self._work, "invoke", None)):
            raise PermissionError("Sprintctl owner application is unavailable")
        owner_context = replace(context, repo_id=repo_id)
        dispatch_scope = getattr(context.identity, "budget_dispatch_scope", None)
        if dispatch_scope is not None:
            # The released receipt API explicitly requires work:read. This
            # fixed, internal owner resolver supplies that read
            # capability only after the external identity and enrollment were
            # checked by BudgetApplication. The original signed authority is
            # never widened in the service shell or returned to the caller.
            assert_identity_scope(context.identity, scope_document(dispatch_scope))
            if not require_active_lease:
                raise PermissionError("budget dispatch requires a current active lease")
            owner_context = replace(owner_context, identity=replace(context.identity, authorities=frozenset({"work:read"})))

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
        expected_workspace_id, expected_principal_id = workspace_id, principal_id
        workspace_id = getattr(identity, "workspace_id", None)
        principal_id = getattr(identity, "principal_id", None)
        if not isinstance(workspace_id, str) or not isinstance(principal_id, str):
            raise PermissionError("budget owner proof requires a bound principal and workspace")
        if workspace_id != expected_workspace_id or principal_id != expected_principal_id:
            raise PermissionError("budget scope does not match the authenticated principal")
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
        if (receipt.get("repo_id") != repo_id or receipt.get("invocation_id") != invocation_id
                or receipt.get("owner_record_kind") != "run" or receipt.get("owner_record_id") != run_id
                or receipt.get("attempt_id") != verified_attempt or not isinstance(binding, Mapping)
                or binding.get("repo_id") != repo_id
                or binding.get("workspace_id") != workspace_id
                or binding.get("principal_id") != principal_id
                or binding.get("principal_epoch") != epoch
                or binding.get("client_id") != getattr(identity, "client_id", None)
                or binding.get("grant_id") != getattr(identity, "grant_id", None)):
            raise PermissionError("Sprintctl receipt does not bind this run to the current invocation")
        leases = invoke("work.lease.read-v1", {"item_id": work_item_id})
        rows = leases.get("leases")
        if (leases.get("repo_id") != repo_id or leases.get("item_id") != work_item_id
                or not isinstance(rows, list)):
            raise PermissionError("Sprintctl lease response is incomplete")
        associated = [row for row in rows if isinstance(row, Mapping)
                      and row.get("run_id") == run_id and row.get("item_id") == work_item_id
                      and row.get("principal_id") == principal_id
                      and row.get("workspace_id") == workspace_id
                      and isinstance(row.get("lease_id"), str)]
        if not associated:
            raise PermissionError("Sprintctl has no lease associating this run with the work item")
        if require_active_lease:
            current = leases.get("current_lease")
            if (not isinstance(current, Mapping) or current.get("run_id") != run_id
                    or current.get("item_id") != work_item_id or current.get("principal_id") != principal_id
                    or current.get("workspace_id") != workspace_id or current.get("state") != "active"
                    or current.get("stale") is not False
                    or not any(row.get("lease_id") == current.get("lease_id") for row in associated)):
                raise PermissionError("Sprintctl run does not hold the current active work lease")
            if dispatch_scope is not None:
                generation = current.get("generation")
                # A run can be superseded without immediately changing its lease.
                # Read the successor state after the receipt and lease observations.
                run = invoke("work.run.resolve-v2", {"run_id": run_id})
                proof = _work_proof_projection(run, receipt, leases, current, identity, repo_id, work_item_id)
                return OwnerScope(workspace_id, principal_id, repo_id, work_item_id, verified_attempt,
                                  current["lease_id"], generation if type(generation) is int and generation > 0 else None,
                                  proof)
        return OwnerScope(workspace_id, principal_id, repo_id, work_item_id, verified_attempt)


def _timestamp(value: object) -> float:
    if not isinstance(value, str) or len(value) > 64:
        raise PermissionError("Sprintctl observation time is unavailable")
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.utcoffset() is None:
        raise PermissionError("Sprintctl observation time is unavailable")
    return moment.timestamp()


def _work_proof_projection(run, receipt, leases, current, identity, repo_id, item_id):
    """Reduce authenticated owner facts to the closed dispatch proof projection."""
    binding = {"repo_id": repo_id, "workspace_id": identity.workspace_id,
               "principal_id": identity.principal_id, "client_id": identity.client_id,
               "grant_id": identity.grant_id}
    scope = scope_document(identity.budget_dispatch_scope)
    run_fields = {*binding, "run_id", "issued_at", "superseded_by_run_id", "state"}
    if (set(run) != run_fields or any(run[key] != value for key, value in binding.items())
            or run["run_id"] != scope["run_id"] or run["state"] != "active"
            or run["superseded_by_run_id"] is not None):
        raise PermissionError("Sprintctl run is unavailable or superseded")
    expected_receipt = {"schema": "sprintctl-run-invocation-receipt/v1", "repo_id": repo_id,
        "invocation_id": scope["invocation_id"], "attempt_id": scope["attempt_id"],
        "owner_record_kind": "run", "owner_record_id": scope["run_id"],
        "owner_record_digest": receipt.get("owner_record_digest"),
        "owner_binding": {**binding, "principal_epoch": identity.principal_epoch}}
    if (receipt != expected_receipt or type(receipt["owner_binding"]["principal_epoch"]) is not int
            or not isinstance(receipt["owner_record_digest"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["owner_record_digest"])):
        raise PermissionError("Sprintctl run receipt is unavailable")
    lease_fields = ("lease_id", "generation", "item_id", "run_id", "principal_id", "workspace_id",
                    "state", "stale", "ended_at", "superseded_by", "expires_at")
    if (not all(key in current for key in lease_fields) or current["lease_id"] != scope["lease_id"]
            or type(current["generation"]) is not int or current["generation"] != scope["lease_generation"]
            or type(current["item_id"]) is not int or current["item_id"] != item_id
            or current["ended_at"] is not None or current["superseded_by"] is not None):
        raise PermissionError("Sprintctl current lease fence is unavailable")
    now = time.time()
    evaluated = _timestamp(leases.get("evaluated_at"))
    if (not now - 30 <= evaluated <= now + 5 or _timestamp(current["expires_at"]) <= max(now, evaluated)
            or _timestamp(run["issued_at"]) > evaluated + 5):
        raise PermissionError("Sprintctl current lease freshness is unavailable")
    return {"run": run, "receipt": receipt,
            "lease": {"repo_id": repo_id, "item_id": item_id,
                      "current_lease": {key: current[key] for key in lease_fields},
                      "evaluated_at": leases["evaluated_at"]}}


_OPERATION_METADATA = {
    "create": ("budget.commitment.create-v1", AUTHORITIES["limit"], "write", "required"),
    "setLimit": ("budget.commitment.set-limit-v1", AUTHORITIES["limit"], "write", "required"),
    "reserve": ("budget.reservation.reserve-v1", AUTHORITIES["reserve"], "write", "required"),
    "markDispatched": ("budget.reservation.mark-dispatched-v1", AUTHORITIES["reserve"], "write", "required"),
    "markFinished": ("budget.reservation.mark-finished-v1", AUTHORITIES["reserve"], "write", "required"),
    "cancel": ("budget.reservation.cancel-v1", AUTHORITIES["reserve"], "write", "required"),
    "recordCost": ("budget.cost.record-cost-v1", AUTHORITIES["cost"], "write", "required"),
    "status": ("budget.commitment.status-v1", AUTHORITIES["read"], "read", "not-allowed"),
    "operationReceipt": ("budget.reservation.operation-receipt-v1", AUTHORITIES["read"], "read", "not-allowed"),
}
_REPO = r"^[a-z0-9][a-z0-9._:/-]{0,511}$"
_BUDGET_MANIFEST_SHA256 = "2f5b1d720a50d55720e158752a8abdcf4d55e299961f01965f3561af6f00c4d4"
_BUDGET_SCHEMA_SHA256 = "612b34424549beb6da17fef4415901ecec82d48d96f540b6a6b0b23a48c7df3e"


def _generated_contract_schemas() -> tuple[dict[str, Any], dict[str, Any]]:
    """Load operation boundaries from the generated, wheel-packaged contract."""
    root = files("vuoro_budget").joinpath("contracts")
    if not root.is_dir():
        # Source checkouts keep generator output outside src; the location is fixed
        # by this package layout and is never selected by contract data or callers.
        root = Path(__file__).resolve().parents[2] / "generated"
    manifest_bytes = root.joinpath("operation-manifest.json").read_bytes()
    if sha256(manifest_bytes).hexdigest() != _BUDGET_MANIFEST_SHA256:
        raise RuntimeError("generated budget operation manifest digest does not match the reviewed contract")
    manifest = json.loads(manifest_bytes)
    if (manifest.get("contractId") != "vuoro-budget/commitment/v1"
            or manifest.get("contractVersion") != "1.1.0"
            or set(manifest.get("operations", {})) != set(_OPERATION_METADATA)
            or manifest.get("schemaBundle", {}).get("path") != "schema/contract.schema.json"):
        raise RuntimeError("generated budget contract identity or operation set does not match the adapter")
    schema_bytes = root.joinpath("schema/contract.schema.json").read_bytes()
    if sha256(schema_bytes).hexdigest() != _BUDGET_SCHEMA_SHA256:
        raise RuntimeError("generated budget schema digest does not match the reviewed contract")
    bundle = json.loads(schema_bytes)
    definitions = bundle["$defs"]
    by_id = {definition["$id"]: definition for definition in definitions.values()}

    def expand(node: Any, stack: frozenset[str] = frozenset()) -> Any:
        if isinstance(node, list):
            return [expand(value, stack) for value in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if ref is not None:
            if ref not in by_id or ref in stack:
                raise RuntimeError("generated budget contract has an unresolved or recursive schema reference")
            return expand(by_id[ref], stack | {ref})
        expanded = {key: expand(value, stack) for key, value in node.items()
                    if key != "unevaluatedProperties"}
        if node.get("unevaluatedProperties") == {"not": {}}:
            expanded["additionalProperties"] = False
        elif "unevaluatedProperties" in node:
            expanded["additionalProperties"] = expand(node["unevaluatedProperties"], stack)
        return expanded

    request_schemas: dict[str, Any] = {}
    result_schemas: dict[str, Any] = {}
    for operation in _OPERATION_METADATA:
        emitted = manifest["operations"][operation]
        if emitted.get("exposure") != "public" or set(emitted.get("responses", {})) != {"200", "400", "403", "404", "409", "422"}:
            raise RuntimeError("generated budget operation exposure or status set does not match the adapter")
        request_schemas[operation] = expand(by_id[emitted["request"]])
        result_schemas[operation] = expand(by_id[emitted["responses"]["200"]])
    return request_schemas, result_schemas


def catalog_operation_specs() -> tuple[dict[str, Any], ...]:
    """Compose generated schemas with the budget owner's authority policy."""
    requests, results = _generated_contract_schemas()
    rows = []
    for operation, (name, authority, semantic, idempotency) in _OPERATION_METADATA.items():
        rows.append({"name": name, "owning_domain": DOMAIN_NAME,
                     "input_schema": requests[operation], "result_schema": results[operation],
                     "required_authority": authority, "execution_semantics": semantic,
                     "idempotency": idempotency, "repo_scoped": True})
    return tuple(rows)


def principal_from_context(context: Any) -> Caller:
    identity = getattr(context, "identity", None)
    workspace_id = getattr(identity, "workspace_id", None)
    principal_id = getattr(identity, "principal_id", None)
    if not isinstance(workspace_id, str) or not workspace_id or not isinstance(principal_id, str) or not principal_id:
        raise PermissionError("budget operation requires authenticated workspace and principal")
    return Caller(workspace_id, principal_id)


class BudgetApplication:
    """Request adapter; the service supplies stores and authoritative work resolution."""

    def __init__(self, store_factory: StoreFactory, owner_resolver: OwnerResolver | None,
                 dispatch_enrollments: DispatchEnrollmentFile | None = None):
        self._store_factory = store_factory
        self._owner_resolver = owner_resolver
        self._dispatch_enrollments = dispatch_enrollments

    @classmethod
    def from_dsn(cls, dsn: str, *, runtime_role: str, owner_resolver: OwnerResolver | None,
                 schema: str = DEFAULT_SCHEMA,
                 dispatch_enrollments: DispatchEnrollmentFile | None = None) -> "BudgetApplication":
        if not isinstance(runtime_role, str) or not runtime_role.strip():
            raise ValueError("budget runtime_role must be configured explicitly")
        def make_store() -> BudgetStore:
            import psycopg
            connection = connect(psycopg.connect, dsn, autocommit=True)
            try:
                return BudgetStore(connection, schema=schema, runtime_role=runtime_role)
            except BaseException:
                connection.close()
                raise
        return cls(make_store, owner_resolver, dispatch_enrollments)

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
        work_item_wire = args.get("work_item_id")
        if (not isinstance(work_item_wire, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", work_item_wire)
                or int(work_item_wire) > 9223372036854775807):
            raise PermissionError("budget work item must be a positive owner identifier")
        work_item_id = int(work_item_wire)
        attempt_id = args.get("attempt_id")
        self._resolve(caller, repo_id, work_item_id, attempt_id if attempt else None,
                      context=context, run_id=args.get("run_id"),
                      require_active_lease=require_active_lease)
        return caller, repo_id, work_item_id, attempt_id

    def _resolve(self, caller: Caller, repo_id: str, work_item_id: int, attempt_id: str | None,
                 *, context: Any, run_id: str | None = None,
                 require_active_lease: bool = False) -> OwnerScope:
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
        dispatch_scope = getattr(context.identity, "budget_dispatch_scope", None)
        if dispatch_scope is not None and (not require_active_lease or resolved.lease_id != dispatch_scope["lease_id"]
                or type(resolved.lease_generation) is not int or resolved.lease_generation != dispatch_scope["lease_generation"]):
            raise PermissionError("budget dispatch lease generation is no longer current")
        return resolved

    def authorize_work_proof(self, context: Any) -> dict[str, Any]:
        """Read one current Work projection for the exact invited budget enrollment."""
        identity = context.identity
        scope = scope_document(getattr(identity, "budget_dispatch_scope", None))
        assert_identity_scope(identity, scope)
        if (self._dispatch_enrollments is None or identity.budget_dispatch_phase != "proof"
                or identity.budget_dispatch_operation != "work.proof.read-v1"
                or identity.expires_at is None or identity.expires_at <= datetime.now(timezone.utc)
                or context.repo_id != scope["repo_id"] or context.idempotency_key is not None):
            raise PermissionError("budget dispatch enrollment unavailable")
        self._dispatch_enrollments.require(scope)
        caller = principal_from_context(context)
        repo_id, item_id = scope["repo_id"], int(scope["work_item_id"])
        with self._store() as store:
            if store.commitment_scope(caller, scope["budget_id"]) != (repo_id, item_id):
                raise PermissionError("budget dispatch commitment does not match enrollment")
        resolved = self._resolve(caller, repo_id, item_id, scope["attempt_id"], context=context,
                                 run_id=scope["run_id"], require_active_lease=True)
        if type(resolved.work_proof) is not dict:
            raise PermissionError("Sprintctl proof projection is unavailable")
        proof = resolved.work_proof
        enrollment_expiry = self._dispatch_enrollments.require(scope)
        now = time.time()
        expires = min(enrollment_expiry, identity.expires_at.timestamp(), now + 5,
                      _timestamp(proof["lease"]["current_lease"]["expires_at"]))
        if expires <= now:
            raise PermissionError("budget dispatch proof expired")
        return {"schema_version": "budget-dispatch-work-proof/v1", "scope_digest": scope_digest(scope),
                "request_id": context.request_id, "body_sha256": identity.budget_dispatch_body_sha256,
                "nonce": identity.budget_dispatch_nonce, "checked_at": now, "expires_at": expires,
                **proof}

    def authorize_dispatch(self, operation: str, arguments: Mapping[str, Any], context: Any, *, phase: str) -> dict[str, Any]:
        """Read exact owner enrollment, current work receipt/lease and budget scope."""
        identity = context.identity
        try:
            scope = scope_document(getattr(identity, "budget_dispatch_scope", None))
            assert_identity_scope(identity, scope)
        except (ValueError, PermissionError):
            raise PermissionError("budget dispatch enrollment unavailable") from None
        if (self._dispatch_enrollments is None or operation not in DISPATCH_OPERATIONS
                or getattr(identity, "budget_dispatch_operation", None) != operation
                or getattr(identity, "budget_dispatch_phase", None) != phase
                or identity.expires_at is None or identity.expires_at <= datetime.now(timezone.utc)
                or getattr(context, "repo_id", None) != scope["repo_id"]
                or not isinstance(arguments, Mapping) or any(arguments.get(field) != scope[field]
                    for field in ("repo_id", "work_item_id", "run_id", "attempt_id"))):
            raise PermissionError("budget dispatch enrollment unavailable")
        self._dispatch_enrollments.require(scope)
        name = DISPATCH_OPERATIONS[operation]
        if name != "operation-receipt" and (not isinstance(context.idempotency_key, str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", context.idempotency_key)
                or context.idempotency_key.startswith("vk1:")):
            raise PermissionError("budget dispatch requires a canonical operation key")
        if name != "mark-dispatched" and arguments.get("budget_id") != scope["budget_id"]:
            raise PermissionError("budget dispatch budget does not match enrollment")
        caller, repo_id, work_id, attempt_id = self._scope(context, arguments, attempt=True, require_active_lease=True)
        with self._store() as store:
            if store.commitment_scope(caller, scope["budget_id"]) != (repo_id, work_id):
                raise PermissionError("budget dispatch commitment does not match enrollment")
            reservation_id = arguments.get("reservation_id")
            if name == "mark-dispatched" or reservation_id is not None:
                if store.reservation_dispatch_scope(caller, reservation_id) != (
                        scope["budget_id"], repo_id, work_id, attempt_id, scope["run_id"]):
                    raise PermissionError("budget dispatch reservation does not match enrollment")
        expires_at = self._dispatch_enrollments.require(scope)
        now = time.time()
        return {"schema_version": CHECK_SCHEMA, "scope_digest": scope_digest(scope),
                "operation": operation, "request_id": context.request_id,
                "body_sha256": identity.budget_dispatch_body_sha256, "nonce": identity.budget_dispatch_nonce, "checked_at": now,
                "expires_at": min(expires_at, identity.expires_at.timestamp(), now + 5)}

    async def invoke(self, name: str, args: Mapping[str, Any], context: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self._invoke, name, args, context)

    def _invoke(self, name: str, a: Mapping[str, Any], context: Any) -> dict[str, Any]:
        authority = (AUTHORITIES["limit"] if name in {"create", "set-limit"}
                    else AUTHORITIES["cost"] if name == "record-cost"
                    else AUTHORITIES["read"] if name in {"status", "operation-receipt"}
                    else AUTHORITIES["reserve"])
        held = frozenset(getattr(getattr(context, "identity", None), "authorities", ()))
        dispatch = DISPATCH_AUTHORITY in held or getattr(context.identity, "budget_dispatch_scope", None) is not None
        if dispatch:
            operation = next((key for key, value in DISPATCH_OPERATIONS.items() if value == name), None)
            if operation is None:
                raise PermissionError("budget dispatch operation is unavailable")
            self.authorize_dispatch(operation, a, context, phase="dispatch")
        elif authority not in held:
            raise PermissionError(f"budget operation requires {authority}")
        if name == "operation-receipt":
            caller, repo_id, work_id, attempt_id = self._scope(context, a, attempt=True, require_active_lease=True)
            with self._store() as store:
                return store.operation_receipt(caller, operation=a["operation"], operation_key=a["operation_key"],
                    budget_id=a["budget_id"], repo_id=repo_id, work_item_id=work_id, attempt_id=attempt_id,
                    run_id=a["run_id"], reservation_id=a.get("reservation_id"))
        if name in {"create", "set-limit", "status", "record-cost", "reserve"}:
            caller, repo_id, work_id, attempt_id = self._scope(
                context, a, attempt=name == "reserve",
                require_active_lease=name == "reserve")
        else:
            caller, repo_id, work_id, attempt_id = self._scope(context, a, attempt=True, require_active_lease=dispatch)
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
            if dispatch:
                if context.identity.expires_at <= datetime.now(timezone.utc):
                    raise PermissionError("budget dispatch identity expired")
                self._dispatch_enrollments.require(context.identity.budget_dispatch_scope)
            key = store_idempotency_key(context)
            if name == "create":
                result = store.create_budget(caller, repo_id=repo_id, work_item_id=work_id, currency=a["currency"], limit=Decimal(a["limit"]), idempotency_key=key)
            elif name == "set-limit":
                result = store.set_limit(caller, a["budget_id"], limit=Decimal(a["limit"]), expected_revision=int(a["expected_revision"]), idempotency_key=key)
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
            if name in {"create", "set-limit", "status"} and "revision" in result:
                result = {**result, "revision": str(result["revision"])}
            if name == "status" and isinstance(result.get("commitment"), Mapping):
                result = {**result, "commitment": {**result["commitment"],
                                                      "work_item_id": str(result["commitment"]["work_item_id"])}}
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


def register_budget_catalog(registry: Any, application: BudgetApplication,
                            *, operation_definition_factory: OperationDefinitionFactory,
                            operation_rejected_factory: Callable[..., Exception]) -> None:
    """Register through composition-owned factories without importing the service shell."""
    for spec in catalog_operation_specs():
        name = spec["name"].removesuffix("-v1").rsplit(".", 1)[-1]
        projected = frozenset(spec["result_schema"]["properties"])
        async def handler(arguments: Any, context: Any, operation: str = name,
                          allowed: frozenset[str] = projected) -> dict[str, Any]:
            try:
                result = await application.invoke(operation, arguments, context)
            except PermissionError as error:
                raise operation_rejected_factory("authority-required", str(error), http_status=403) from error
            except BudgetError as error:
                status = 404 if error.code == "not-found" else 422 if error.code in {"invalid-argument", "unknown-route"} else 409
                raise operation_rejected_factory(error.code, error.message, http_status=status) from error
            return {key: value for key, value in result.items() if key in allowed}
        registry.register(operation_definition_factory(**spec), handler)
