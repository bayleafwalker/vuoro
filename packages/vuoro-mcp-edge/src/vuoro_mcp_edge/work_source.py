"""`ShellWorkSource`: the sprintctl public-work contract over the runtime shell.

The edge calls the vuoro runtime shell on localhost (`POST /api/invoke/v1`)
with the caller's own gateway assertion, forwarded verbatim.  Design
constraints, each load-bearing:

* **No credential of its own.** No workspace token, no DSN, no signing key.
  Every upstream invocation carries the `X-Vuoro-Identity` assertion the
  gateway minted for the inbound MCP request, plus its `X-Request-Id`, and
  the shell verifies both again, together with a one-use edge proof bound
  to that call's body (`edge_proof_auth.py`; agentops#2519).  The invocation's `request_id` *is* that
  request id, because the shell binds the signed `request_id` claim to the
  invocation envelope.
* **No response cache.** Access is decided per caller: a cached answer would
  hand one caller's result to another without the shell ever seeing the
  second caller's assertion.  Only the catalog check is cached, and the
  catalog is public and caller-independent.
* **Catalog check with one stale-catalog retry.** A wrong or missing
  operation name fails loudly on the first call with the advertised names,
  never as an empty list.
* **Strict emission.** Every result goes through `contract.validate_*`, which
  refuses any record whose key set is not exactly the contract's.
"""

from __future__ import annotations

import asyncio
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

import httpx

from .contract import (
    OPERATION_ITEM,
    OPERATION_LIST,
    REQUIRED_OPERATIONS,
    validate_item_result,
    validate_list_result,
)
from .errors import WorkSourceUnavailable
from .parking import OPERATION as PARKING_OPERATION, current_projection, validate_context
from .toolsets import ToolFailure

if TYPE_CHECKING:
    from vuoro_service.identity import Identity

__all__ = [
    "CLIENT_PROTOCOL",
    "DEFAULT_UPSTREAM_URL",
    "ForwardedIdentity",
    "ShellWorkSource",
]

#: The runtime shell's client protocol revision.
CLIENT_PROTOCOL = "1"
DEFAULT_UPSTREAM_URL = "http://127.0.0.1:8080"

try:
    _VERSION = version("vuoro-mcp-edge")
except PackageNotFoundError:  # pragma: no cover - source checkout without metadata
    _VERSION = "0+unknown"
#: The name the shell's request log shows for calls from this edge.
USER_AGENT = f"vuoro-mcp-edge/{_VERSION}"

_PROTOCOL_HEADER = "X-Vuoro-Client-Protocol"
_IDENTITY_HEADER = "X-Vuoro-Identity"
_REQUEST_ID_HEADER = "X-Request-Id"


class ForwardedIdentity:
    """The inbound request's assertion and correlation id, passed through."""

    __slots__ = ("agent", "assertion", "identity", "repo_id", "request_id")

    def __init__(
        self,
        *,
        assertion: str,
        request_id: str,
        repo_id: str,
        identity: Identity | None = None,
        agent: str | None = None,
    ) -> None:
        self.assertion = assertion
        self.request_id = request_id
        self.repo_id = repo_id
        #: The verified caller (principal, workspace, authorities); toolsets
        #: bind runs and idempotency to it.  Never forwarded upstream.
        self.identity = identity
        #: The declared agent name (`agents.py`), or None.
        self.agent = agent

    def headers(self) -> dict[str, str]:
        return {
            _IDENTITY_HEADER: self.assertion,
            _REQUEST_ID_HEADER: self.request_id,
        }


class ShellWorkSource:
    """Reads the public-work contract through the runtime shell's invoke API."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_UPSTREAM_URL,
        request_timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        auth: httpx.Auth | None = None,
    ) -> None:
        # `auth` is the edge proof signer (`EdgeProofAuth`) in production.
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=request_timeout,
            transport=transport,
            auth=auth,
            headers={_PROTOCOL_HEADER: CLIENT_PROTOCOL, "User-Agent": USER_AGENT},
        )
        self._catalog_revision: str | None = None
        self._catalog_checked = False
        self._catalog_fetch: asyncio.Future[None] | None = None
        self._read_operations: frozenset[str] = frozenset()

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- contract operations -------------------------------------------------

    async def list_work(self, identity: ForwardedIdentity) -> dict[str, Any]:
        """`work.public.list-v1`: every open item, validated, owner order."""

        result = await self._invoke(OPERATION_LIST, {}, identity)
        return validate_list_result(result)

    async def describe_work(
        self, identity: ForwardedIdentity, work_id: int
    ) -> dict[str, Any]:
        """`work.public.item-v1`: one item, validated.  Not-found is an error."""

        result = await self._invoke(OPERATION_ITEM, {"work_id": work_id}, identity)
        description = validate_item_result(result, work_id=work_id)
        if PARKING_OPERATION in self._read_operations:
            try:
                facts = validate_context(await self._invoke(
                    PARKING_OPERATION, {"item_id": work_id}, identity, require_read=True
                ), repo_id=identity.repo_id, item_id=work_id)
                description["parked"] = current_projection(facts)
            except ToolFailure as failure:
                raise WorkSourceUnavailable(failure.code, failure.message) from failure
        return description

    # -- transport -----------------------------------------------------------

    async def _ensure_catalog(self, *, force_refresh: bool = False) -> None:
        """Load the catalog once; share one in-flight fetch between callers.

        A loaded catalog costs callers nothing (no lock, no await).  While a
        fetch is in flight, callers join it rather than queue behind a lock,
        so when it fails they all fail at once with its error, and the next
        caller starts a fresh fetch.
        """

        if self._catalog_checked and not force_refresh:
            return
        fetch = self._catalog_fetch
        if fetch is None or fetch.done():
            fetch = asyncio.ensure_future(self._fetch_catalog())
            self._catalog_fetch = fetch
        # Shielded: one caller's cancellation must not cancel the fetch the
        # others are waiting on.
        await asyncio.shield(fetch)

    async def _fetch_catalog(self) -> None:
        self._catalog_checked = False
        try:
            response = await self._client.get("/api/catalog/v1")
        except httpx.HTTPError as exc:
            raise WorkSourceUnavailable(
                "transport-error", f"catalog fetch failed: {type(exc).__name__}"
            ) from exc
        if response.status_code >= 400:
            raise WorkSourceUnavailable(
                "catalog-unavailable",
                f"catalog fetch returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        try:
            catalog = response.json()
        except ValueError as exc:
            raise WorkSourceUnavailable(
                "invalid-response", "catalog body is not JSON"
            ) from exc
        if not isinstance(catalog, dict) or not isinstance(catalog.get("revision"), str):
            raise WorkSourceUnavailable("invalid-response", "catalog body has no revision")
        operations = catalog.get("operations")
        if not isinstance(operations, list) or any(not isinstance(row, dict) for row in operations):
            raise WorkSourceUnavailable("invalid-response", "catalog operation list is malformed")
        names = [row.get("name") for row in operations]
        if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
            raise WorkSourceUnavailable("invalid-response", "catalog operation names are malformed")
        advertised = {
            operation.get("name")
            for operation in operations
            if isinstance(operation.get("name"), str)
        }
        missing = [name for name in REQUIRED_OPERATIONS if name not in advertised]
        if missing:
            raise WorkSourceUnavailable(
                "catalog-mismatch",
                f"the runtime catalog does not advertise {', '.join(missing)}",
            )
        self._catalog_revision = catalog["revision"]
        self._read_operations = frozenset(
            row["name"] for row in operations
            if isinstance(row.get("name"), str)
            and row.get("execution_semantics") == "read"
        )
        self._catalog_checked = True

    async def _invoke(
        self, operation: str, arguments: dict[str, Any], identity: ForwardedIdentity,
        *, require_read: bool = False,
    ) -> Any:
        await self._ensure_catalog()
        if require_read and operation not in self._read_operations:
            raise WorkSourceUnavailable("catalog-mismatch", "required owner read unavailable")
        read_basis = {"catalog_revision": self._catalog_revision} if require_read else {}
        response = await self._post(operation, arguments, identity, **read_basis)
        if response.status_code == 409 and _error_code(response) == "stale-catalog":
            # Retry exactly once against the refreshed catalog, then surface
            # whatever comes back.  The assertion's 30 s lifetime covers it.
            await self._ensure_catalog(force_refresh=True)
            if require_read and operation not in self._read_operations:
                raise WorkSourceUnavailable("catalog-mismatch", "required owner read unavailable")
            read_basis = {"catalog_revision": self._catalog_revision} if require_read else {}
            response = await self._post(operation, arguments, identity, **read_basis)
        return _unwrap(response, operation)

    async def _post(
        self, operation: str, arguments: dict[str, Any], identity: ForwardedIdentity,
        *, catalog_revision: str | None = None,
    ) -> httpx.Response:
        envelope = {
            "schema_version": "invocation/v1",
            # The shell requires the signed request_id claim, the
            # X-Request-Id header and this field to agree.
            "request_id": identity.request_id,
            "operation": operation,
            "arguments": arguments,
            "catalog_revision": catalog_revision if catalog_revision is not None else self._catalog_revision,
            "basis_revision": None,
            "idempotency_key": None,
            "repo_id": identity.repo_id,
        }
        try:
            return await self._client.post(
                "/api/invoke/v1", json=envelope, headers=identity.headers()
            )
        except httpx.HTTPError as exc:
            raise WorkSourceUnavailable(
                "transport-error", f"{operation} failed: {type(exc).__name__}"
            ) from exc


def _error_code(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    return error.get("code") if isinstance(error, dict) else None


def _unwrap(response: httpx.Response, operation: str) -> Any:
    try:
        body = response.json()
    except ValueError as exc:
        raise WorkSourceUnavailable(
            "invalid-response",
            f"{operation} returned a non-JSON body (HTTP {response.status_code})",
            status_code=response.status_code,
        ) from exc
    if not isinstance(body, dict):
        raise WorkSourceUnavailable(
            "invalid-response",
            f"{operation} returned {type(body).__name__}, expected an envelope",
            status_code=response.status_code,
        )
    if response.status_code >= 400 or body.get("status") != "accepted":
        error = body.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        raise WorkSourceUnavailable(
            code if isinstance(code, str) and code else "invocation-rejected",
            message
            if isinstance(message, str) and message
            else f"{operation} was not accepted (HTTP {response.status_code})",
            status_code=response.status_code,
            upstream=True,
        )
    if body.get("operation") not in (None, operation):
        raise WorkSourceUnavailable(
            "invalid-response", f"{operation} response names a different operation"
        )
    return body.get("result")
