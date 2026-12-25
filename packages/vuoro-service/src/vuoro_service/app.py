"""FastAPI application factory for the protocol-v1 service shell."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
import inspect
import logging
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse, Response

from vuoro_service import __version__
from vuoro_service.run_delegation import DelegatedIdentity
from vuoro_service.kubernetes_identity import KubernetesWorkloadIdentity, WORKLOAD_OPERATION
from vuoro_service import strict_transport
from vuoro_service.body_limit import DEFAULT_INVOKE_BODY_LIMIT_BYTES, InvokeBodyLimitMiddleware
from vuoro_service.catalog import (
    CatalogRegistry,
    InvocationInputValidationError,
    InvocationResultValidationError,
    OperationRejectedError,
    RegisteredOperation,
    ResourceNotFoundDisclosure,
)
from vuoro_service.contracts import (
    ClientProtocolRange,
    CompatibilityState,
    DomainCompatibility,
    EnvironmentMetadata,
    HandshakeResponse,
    InvocationError,
    InvocationRequest,
    InvocationResponse,
    ServiceReleaseIdentity,
)
from vuoro_service.budget_dispatch_identity import (
    AUTHORITY as BUDGET_DISPATCH_AUTHORITY,
    BudgetDispatchIdentity,
    CHECK_PATH as BUDGET_DISPATCH_CHECK_PATH,
    OPERATIONS as BUDGET_DISPATCH_OPERATIONS,
    WORK_PROOF_OPERATION,
    WORK_PROOF_PATH,
    WORK_PROOF_REQUEST_SCHEMA,
)
from vuoro_service.schema_errors import first_failure
from vuoro_service.identity import (
    Identity,
    IdentityResolutionError,
    IdentityResolver,
    InvocationContext,
    deny_all_identities,
)
from vuoro_service.metrics import RequestMetrics
from vuoro_service.rate_limit import RateLimitExceededError, RateLimiter, rate_limit_key
from vuoro_service.repository_authority import RepositoryAuthorities
from vuoro_service.request_log import RequestLogMiddleware, note_identity, note_operation


LOGGER = logging.getLogger(__name__)
RESOURCE_NOT_FOUND_RESPONSE = b'{"schema_version":"invocation-result/v1","request_id":"00000000-0000-0000-0000-000000000000","operation":"resource-observation","catalog_revision":"redacted","status":"rejected","result":null,"error":{"code":"resource_not_found","message":"resource not found"}}'


def _resource_not_found_response() -> Response:
    response = Response(RESOURCE_NOT_FOUND_RESPONSE, status_code=404)
    response.raw_headers = [
        (b"cache-control", b"no-store"),
        (b"content-type", b"application/json"),
    ]
    return response


# Domain adapters may expose a small, non-secret readiness predicate for an
# essential runtime dependency.  The service owns the HTTP projection; it does
# not interpret domain state or attempt recovery through this callback.
ReadinessCheck = Callable[[], bool]


@dataclass(frozen=True)
class ServiceSettings:
    environment_name: str = "unconfigured"
    environment_class: Literal["local", "development", "production", "recovery"] = (
        "local"
    )
    environment_constraints: tuple[str, ...] = ()
    environment_runbook_refs: tuple[str, ...] = ()
    api_versions: Mapping[str, str] = field(
        default_factory=lambda: {"meta": "v1", "catalog": "v1", "invoke": "v1"}
    )
    schema_versions: Mapping[str, str] = field(
        default_factory=lambda: {
            "handshake": "handshake/v1",
            "catalog": "operation-catalog/v1",
            "invocation": "invocation/v1",
        }
    )
    invocation_schema_versions: tuple[str, ...] = ("invocation/v1",)
    domains: Mapping[str, DomainCompatibility] = field(default_factory=dict)
    compatibility_state: Literal["compatible", "degraded", "incompatible"] = "degraded"
    client_protocol_minimum: int = 1
    client_protocol_maximum: int = 1
    invoke_body_limit_bytes: int = DEFAULT_INVOKE_BODY_LIMIT_BYTES
    #: Also serve the strict transport (docs/architecture/strict-transport.md).
    strict_transport: bool = False


def _protocol_version(request: Request) -> int | None:
    raw = request.headers.get("x-vuoro-client-protocol")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return -1


def _protocol_supported(settings: ServiceSettings, request: Request) -> bool:
    version = _protocol_version(request)
    return (
        version is not None
        and settings.client_protocol_minimum
        <= version
        <= settings.client_protocol_maximum
    )


def _invocation_response(
    *,
    request_id: str,
    operation: str,
    revision: str,
    status: Literal["accepted", "rejected", "error"],
    result: object | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    error_details: object | None = None,
    http_status: int = 200,
) -> JSONResponse:
    envelope = InvocationResponse(
        request_id=request_id,
        operation=operation,
        catalog_revision=revision,
        status=status,
        result=result,
        error=(
            InvocationError(
                code=error_code, message=error_message or error_code, details=error_details
            )
            if error_code
            else None
        ),
    )
    return JSONResponse(envelope.model_dump(mode="json"), status_code=http_status)


class _V1Responder:
    """Writes the outcome of one invocation in the v1 envelope."""

    def __init__(self, **about: str) -> None:
        self._about = about

    def __call__(self, **outcome) -> JSONResponse:
        return _invocation_response(**self._about, **outcome)

    def not_found(self) -> Response:
        return _resource_not_found_response()


def _dispatch_rate_limit_key(request: Request) -> str:
    authorization = request.headers.get("authorization", "")
    _scheme, _sep, token = authorization.partition(" ")
    client_ip = request.client.host if request.client is not None else None
    return rate_limit_key(token=token or None, client_ip=client_ip)


def create_app(
    *,
    settings: ServiceSettings | None = None,
    registry: CatalogRegistry | None = None,
    identity_resolver: IdentityResolver = deny_all_identities,
    readiness_check: ReadinessCheck | None = None,
    rate_limiter: RateLimiter | None = None,
    metrics: RequestMetrics | None = None,
    repository_authorities: RepositoryAuthorities | None = None,
    budget_dispatch_authorizer=None,
    budget_work_proof_authorizer=None,
) -> FastAPI:
    settings = settings or ServiceSettings()
    registry = registry or CatalogRegistry()
    metrics = metrics or RequestMetrics()
    app = FastAPI(title="Vuoro service", version=__version__)
    app.state.settings = settings
    app.state.registry = registry
    app.state.metrics = metrics
    app.add_middleware(InvokeBodyLimitMiddleware, limit_bytes=settings.invoke_body_limit_bytes)
    strict_contract = strict_transport.StrictContract() if settings.strict_transport else None
    if strict_contract is not None:
        app.add_middleware(
            InvokeBodyLimitMiddleware,
            limit_bytes=min(settings.invoke_body_limit_bytes, strict_contract.request_max_bytes),
            path=strict_transport.INVOKE_PATH,
            rejection=strict_transport.BODY_TOO_LARGE,
        )
    # Added last, so that it is outermost and also sees what the others refuse.
    app.add_middleware(RequestLogMiddleware)
    resolve_identity = identity_resolver

    async def identity_resolver(request: Request) -> Identity:
        identity = resolve_identity(request)
        if inspect.isawaitable(identity):
            identity = await identity
        note_identity(request.state, identity)
        return identity

    @app.exception_handler(RequestValidationError)
    async def invalid_request_envelope(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        if request.url.path != "/api/invoke/v1":
            return await request_validation_exception_handler(request, error)
        body = error.body if isinstance(error.body, dict) else {}
        request_id = body.get("request_id")
        operation = body.get("operation")
        error_code = "invalid-invocation-envelope"
        error_message = "invocation envelope is invalid"
        return _invocation_response(
            request_id=(
                request_id
                if isinstance(request_id, str) and request_id
                else "invalid-request"
            ),
            operation=(
                operation
                if isinstance(operation, str) and operation
                else "invalid-operation"
            ),
            revision=registry.revision,
            status="rejected",
            error_code=error_code,
            error_message=error_message,
            http_status=422,
        )

    @app.get("/health/live", include_in_schema=False)
    async def live() -> dict[str, str]:
        return {"status": "live"}

    @app.get("/health/ready", include_in_schema=False)
    async def ready() -> Response:
        compatible = settings.compatibility_state != "incompatible"
        try:
            runtime_ready = readiness_check() if readiness_check is not None else True
        except Exception:
            # Readiness must fail closed and must not disclose an adapter or
            # database exception to unauthenticated probe callers.
            runtime_ready = False
        if compatible and runtime_ready:
            return JSONResponse(
                {"status": "ready", "compatibility": settings.compatibility_state}
            )
        return JSONResponse(
            {
                "status": "not-ready",
                "compatibility": settings.compatibility_state,
                "error": {
                    "code": "runtime-unavailable",
                    "message": "an essential service runtime dependency is unavailable",
                },
            },
            status_code=503,
        )

    @app.get("/health/metrics", include_in_schema=False)
    async def health_metrics() -> dict[str, object]:
        snapshot = metrics.snapshot()
        return {
            "request_count": snapshot.request_count,
            "error_count": snapshot.error_count,
            "error_rate": snapshot.error_rate,
            "p50_latency_ms": snapshot.p50_latency_ms,
            "p95_latency_ms": snapshot.p95_latency_ms,
        }

    @app.get("/api/meta/v1/handshake", response_model=HandshakeResponse)
    async def handshake() -> HandshakeResponse:
        return HandshakeResponse(
            environment=EnvironmentMetadata(
                name=settings.environment_name,
                environment_class=settings.environment_class,
                constraints=list(settings.environment_constraints),
                runbook_refs=list(settings.environment_runbook_refs),
            ),
            service_version=__version__,
            api_versions=dict(settings.api_versions),
            schema_versions=dict(settings.schema_versions),
            invocation_schema_versions=list(settings.invocation_schema_versions),
            client_protocol=ClientProtocolRange(
                minimum=settings.client_protocol_minimum,
                maximum=settings.client_protocol_maximum,
            ),
            catalog_revision=registry.revision,
            compatibility=CompatibilityState(
                state=settings.compatibility_state,
                domains=dict(settings.domains),
            ),
            service_release=ServiceReleaseIdentity(version=__version__),
        )

    @app.get("/api/catalog/v1")
    async def catalog(request: Request) -> Response:
        if not _protocol_supported(settings, request):
            return JSONResponse(
                {
                    "error": {
                        "code": "client-protocol-incompatible",
                        "message": "client protocol is outside the supported range",
                        "supported": {
                            "minimum": settings.client_protocol_minimum,
                            "maximum": settings.client_protocol_maximum,
                        },
                    }
                },
                status_code=426,
            )
        etag = f'"{registry.revision}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
        return JSONResponse(
            registry.catalog().model_dump(mode="json"),
            headers={"ETag": etag},
        )

    if budget_dispatch_authorizer is not None:
        @app.post(BUDGET_DISPATCH_CHECK_PATH, include_in_schema=False)
        async def budget_dispatch_owner_check(request: Request) -> JSONResponse:
            denied = JSONResponse({"code": "budget-dispatch-unavailable"}, 403, headers={"Cache-Control": "no-store"})
            try:
                import asyncio
                import json

                if request.url.query or not _protocol_supported(settings, request):
                    return denied
                raw = bytearray()
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > 32768:
                        return denied
                    raw.extend(chunk)
                def unique(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("duplicate member")
                        result[key] = value
                    return result
                envelope = InvocationRequest.model_validate(json.loads(raw, object_pairs_hook=unique))
                if registry.get(envelope.operation) is not None:
                    note_operation(request.state, envelope.operation)
                request.state.vuoro_invocation_request_id = envelope.request_id
                request.state.vuoro_invocation_body = bytes(raw)
                identity = identity_resolver(request)
                if inspect.isawaitable(identity):
                    identity = await identity
                if not isinstance(identity, BudgetDispatchIdentity) or identity.environment != settings.environment_name:
                    return denied
                binding = repository_authorities.route(envelope.repo_id) if repository_authorities and envelope.repo_id else None
                repo_id = binding.owner_repo_id if binding else envelope.repo_id
                if repository_authorities and binding is None:
                    return denied
                operation = registry.get(envelope.operation)
                if (operation is None or operation.definition.owning_domain != "budget" or not operation.definition.repo_scoped
                        or operation.definition.required_authority != BUDGET_DISPATCH_OPERATIONS.get(envelope.operation)
                        or not identity.permits(envelope.operation, envelope.arguments, repo_id, phase="check")
                        or (envelope.catalog_revision and envelope.catalog_revision != registry.revision)
                        or (operation.definition.idempotency == "required" and not envelope.idempotency_key)
                        or (operation.definition.idempotency == "not-allowed" and envelope.idempotency_key)
                        or first_failure(operation.definition.input_schema, envelope.arguments) is not None):
                    return denied
                context = InvocationContext(identity=identity, request_id=envelope.request_id,
                    basis_revision=envelope.basis_revision, catalog_revision=registry.revision,
                    idempotency_requirement=operation.definition.idempotency, idempotency_key=envelope.idempotency_key,
                    repo_id=repo_id, authority_repo_uuid=binding.authority_repo_uuid if binding else None)
                result = await asyncio.to_thread(budget_dispatch_authorizer, envelope.operation, envelope.arguments,
                                                 context, phase="check")
                return JSONResponse(result, headers={"Cache-Control": "no-store"})
            except Exception:
                # The check discloses neither missing owner records nor internal failures.
                return denied

    if budget_work_proof_authorizer is not None:
        @app.post(WORK_PROOF_PATH, include_in_schema=False)
        async def budget_work_proof(request: Request) -> JSONResponse:
            denied = JSONResponse({"code": "budget-dispatch-unavailable"}, 403,
                                  headers={"Cache-Control": "no-store"})
            try:
                import asyncio
                import json
                import re

                if request.url.query or not _protocol_supported(settings, request):
                    return denied
                raw = bytearray()
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > 32768:
                        return denied
                    raw.extend(chunk)

                def unique(pairs):
                    result = {}
                    for key, value in pairs:
                        if key in result:
                            raise ValueError("duplicate member")
                        result[key] = value
                    return result

                document = json.loads(raw, object_pairs_hook=unique)
                if (type(document) is not dict or set(document) != {"schema_version", "scope", "request_id",
                        "catalog_revision", "nonce"} or document["schema_version"] != WORK_PROOF_REQUEST_SCHEMA
                        or not isinstance(document["request_id"], str) or not 1 <= len(document["request_id"]) <= 256
                        or document["catalog_revision"] != registry.revision
                        or type(document["nonce"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", document["nonce"])):
                    return denied
                note_operation(request.state, WORK_PROOF_OPERATION)
                request.state.vuoro_invocation_request_id = document["request_id"]
                request.state.vuoro_invocation_body = bytes(raw)
                identity = identity_resolver(request)
                if inspect.isawaitable(identity):
                    identity = await identity
                if (not isinstance(identity, BudgetDispatchIdentity) or identity.environment != settings.environment_name
                        or identity.budget_dispatch_phase != "proof" or identity.budget_dispatch_operation != WORK_PROOF_OPERATION
                        or identity.budget_dispatch_nonce != document["nonce"]
                        or type(document["scope"]) is not dict
                        or type(document["scope"].get("lease_generation")) is not int
                        or identity.budget_dispatch_scope != document["scope"]):
                    return denied
                requested_repo = identity.budget_dispatch_scope["repo_id"]
                binding = repository_authorities.route(requested_repo) if repository_authorities else None
                repo_id = binding.owner_repo_id if binding else requested_repo
                if repository_authorities and binding is None:
                    return denied
                context = InvocationContext(identity=identity, request_id=document["request_id"],
                    basis_revision=None, catalog_revision=registry.revision, idempotency_requirement="not-allowed",
                    idempotency_key=None, repo_id=repo_id,
                    authority_repo_uuid=binding.authority_repo_uuid if binding else None)
                proof = await asyncio.to_thread(budget_work_proof_authorizer, context)
                return JSONResponse(proof, headers={"Cache-Control": "no-store"})
            except Exception:
                return denied

    async def _metered(
        request: Request, respond, call: Callable[[], Awaitable[Response]]
    ) -> Response:
        stop_timer = metrics.start_timer()
        if rate_limiter is not None:
            try:
                rate_limiter.check(_dispatch_rate_limit_key(request))
            except RateLimitExceededError:
                stop_timer(False)
                return respond(
                    status="rejected",
                    error_code="rate-limit-exceeded",
                    error_message="rate limit exceeded; slow down and retry later",
                    http_status=429,
                )
        response = await call()
        stop_timer(response.status_code >= 500)
        return response

    async def _dispatch_v1(
        request: Request, invocation: InvocationRequest, revision: str, respond
    ) -> Response:
        if not _protocol_supported(settings, request):
            return respond(
                status="rejected",
                error_code="client-protocol-incompatible",
                error_message="client protocol is outside the supported range",
                http_status=426,
            )
        if invocation.catalog_revision and invocation.catalog_revision != revision:
            return respond(
                status="rejected",
                error_code="stale-catalog",
                error_message="catalog revision changed; rediscover before retrying",
                http_status=409,
            )
        operation = registry.get(invocation.operation)
        if operation is None:
            return respond(
                status="rejected",
                error_code="unknown-operation",
                error_message="operation is not present in the active catalog",
                http_status=404,
            )
        return await _admit(
            request,
            operation=operation,
            operation_name=invocation.operation,
            arguments=invocation.arguments,
            request_id=invocation.request_id,
            revision=revision,
            basis_revision=invocation.basis_revision,
            idempotency_key=invocation.idempotency_key,
            repo_id=invocation.repo_id,
            respond=respond,
        )

    async def _admit(
        request: Request,
        *,
        operation: RegisteredOperation,
        operation_name: str,
        arguments: object,
        request_id: str,
        revision: str,
        basis_revision: str | None,
        idempotency_key: str | None,
        repo_id: str | None,
        respond,
    ) -> Response:
        """Identity, authority, catalog validation and the handler, for either transport."""
        # The gateway assertion's request_id must cover the parsed invocation
        # envelope, not only the transport header.  This state is populated
        # immediately before identity resolution and is consumed by the
        # gateway-aware resolver; static local resolvers intentionally ignore it.
        request.state.vuoro_invocation_request_id = request_id
        # The exact request body, for a resolver that verifies a body-bound
        # edge proof (`vuoro_service.edge_proof`).  Starlette caches the bytes
        # the envelope was parsed from, so this does not read the stream twice.
        request.state.vuoro_invocation_body = await request.body()
        try:
            identity = identity_resolver(request)
            if inspect.isawaitable(identity):
                identity = await identity
        except IdentityResolutionError as error:
            return respond(
                status="rejected",
                error_code=error.code,
                error_message=str(error),
                http_status=error.http_status,
            )
        assert isinstance(identity, Identity)
        if identity.environment != settings.environment_name:
            return respond(
                status="rejected",
                error_code="environment-mismatch",
                error_message="identity is not bound to this deployment environment",
                http_status=403,
            )
        # A routing name or authority UUID becomes the owner's storage key before
        # any repository check, so grants and rows always use the same key. An
        # unissued repository and an ungranted one get the same refusal.
        repo_supplied = bool(repo_id)
        authority_binding = None
        if repository_authorities is not None and repo_supplied:
            authority_binding = repository_authorities.route(repo_id)
            repo_id = authority_binding.owner_repo_id if authority_binding else None
        if isinstance(identity, DelegatedIdentity) and not identity.permits(operation_name, arguments):
            return respond(
                status="rejected", error_code="delegation-operation-not-allowed",
                error_message="run credential does not permit this operation and run",
                http_status=403,
            )
        if isinstance(identity, KubernetesWorkloadIdentity) and (
            operation_name != WORKLOAD_OPERATION
            or operation.definition.execution_semantics != "read"
            or not operation.definition.repo_scoped
            or not repo_id
            or not identity.authorizes_repo(repo_id)
        ):
            return respond(
                status="rejected", error_code="workload-operation-not-allowed",
                error_message="Kubernetes identity does not permit this operation and repository",
                http_status=403,
            )
        authority = operation.definition.required_authority
        if BUDGET_DISPATCH_AUTHORITY in identity.authorities and not isinstance(identity, BudgetDispatchIdentity):
            return respond(
                status="rejected", error_code="budget-dispatch-operation-not-allowed",
                error_message="budget dispatch identity is unavailable",
                http_status=403,
            )
        if isinstance(identity, BudgetDispatchIdentity):
            if (budget_dispatch_authorizer is None or operation.definition.owning_domain != "budget"
                    or not operation.definition.repo_scoped or authority != BUDGET_DISPATCH_OPERATIONS.get(operation_name)
                    or not identity.permits(operation_name, arguments, repo_id)):
                return respond(
                    status="rejected", error_code="budget-dispatch-operation-not-allowed",
                    error_message="budget dispatch identity does not permit this operation and scope",
                    http_status=403,
                )
        elif authority and authority not in identity.authorities:
            return respond(
                status="rejected",
                error_code="authority-required",
                error_message="identity lacks the operation authority",
                http_status=403,
            )
        if operation.definition.idempotency == "required" and not idempotency_key:
            return respond(
                status="rejected",
                error_code="idempotency-key-required",
                error_message="operation requires an idempotency key",
                http_status=400,
            )
        if operation.definition.idempotency == "not-allowed" and idempotency_key:
            return respond(
                status="rejected",
                error_code="idempotency-key-not-allowed",
                error_message="operation does not accept an idempotency key",
                http_status=400,
            )
        if operation.definition.repo_scoped:
            if not repo_supplied:
                return respond(
                    status="rejected",
                    error_code="repo-id-required",
                    error_message="work operations require repo_id",
                    http_status=400,
                )
            if repo_id is None or not identity.authorizes_repo(repo_id):
                return respond(
                    status="rejected",
                    error_code="repo-unauthorized",
                    error_message="identity is not authorized for this repo_id",
                    http_status=403,
                )
        else:
            # Nothing has checked an envelope repo_id on these operations, so it
            # must not reach an owner looking like an authorized scope.
            repo_id = None
            authority_binding = None
        try:
            result = await registry.invoke(
                operation,
                arguments,
                InvocationContext(
                    identity=identity,
                    request_id=request_id,
                    basis_revision=basis_revision,
                    catalog_revision=revision,
                    idempotency_requirement=operation.definition.idempotency,
                    idempotency_key=idempotency_key,
                    repo_id=repo_id,
                    authority_repo_uuid=(
                        authority_binding.authority_repo_uuid if authority_binding else None
                    ),
                ),
            )
        except InvocationInputValidationError as error:
            return respond(
                status="rejected",
                error_code="schema-validation-failed",
                error_message=str(error),
                http_status=422,
            )
        except ResourceNotFoundDisclosure:
            return respond.not_found()
        except OperationRejectedError as error:
            return respond(
                status="rejected",
                error_code=error.code,
                error_details=getattr(error, "details", None),
                error_message=str(error),
                http_status=error.http_status,
            )
        except InvocationResultValidationError:
            return respond(
                status="error",
                error_code="adapter-result-invalid",
                error_message="operation returned a result that violates its catalog schema",
                http_status=500,
            )
        except Exception:
            LOGGER.exception(
                "Vuoro operation handler failed",
                extra={"operation": operation_name, "request_id": request_id},
            )
            return respond(
                status="error",
                error_code="operation-handler-failed",
                error_message="operation handler failed",
                http_status=500,
            )
        return respond(
            status="accepted",
            result=result,
        )

    @app.post("/api/invoke/v1")
    async def invoke(request: Request, invocation: InvocationRequest) -> Response:
        revision = registry.revision
        if registry.get(invocation.operation) is not None:
            note_operation(request.state, invocation.operation)
        respond = _V1Responder(
            request_id=invocation.request_id, operation=invocation.operation, revision=revision
        )
        return await _metered(
            request, respond, partial(_dispatch_v1, request, invocation, revision, respond)
        )

    if strict_contract is not None:
        strict_transport.mount_strict_routes(
            app,
            contract=strict_contract,
            catalog=strict_transport.StrictCatalog.build(registry, strict_contract),
            handshake={
                "environment": {
                    "name": settings.environment_name,
                    "environment_class": settings.environment_class,
                    "constraints": list(settings.environment_constraints),
                    "runbook_refs": list(settings.environment_runbook_refs),
                },
                "service_release": {"distribution": "vuoro-service", "version": __version__},
                "compatibility": {
                    "state": settings.compatibility_state,
                    "domains": {name: domain.model_dump(mode="json")
                                for name, domain in settings.domains.items()},
                },
            },
            admit=_admit,
            metered=_metered,
        )

    return app
