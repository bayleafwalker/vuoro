"""A real shell with spies on everything that must come after the catalog guard."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import json
from typing import Any

from fastapi.testclient import TestClient

import vuoro_service.catalog as catalog_module
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry, OperationRejectedError, ResourceNotFoundDisclosure
from vuoro_service.contracts import OperationDefinition
from vuoro_service.identity import Identity, IdentityResolutionError

SCHEMA = "https://json-schema.org/draft/2020-12/schema"
INVOKE = "/api/strict/v1/invoke"
CATALOG = "/api/strict/v1/catalog"
HANDSHAKE = "/api/strict/v1/handshake"
READ, WRITE = "demo.item.get-v1", "demo.item.put-v1"


def definition(name: str, semantics: str, idempotency: str, **changes: Any) -> OperationDefinition:
    return OperationDefinition(**{
        "name": name, "owning_domain": name.split(".")[0], "execution_semantics": semantics,
        "idempotency": idempotency, "required_authority": f"demo:{semantics}", "repo_scoped": True,
        "input_schema": {"$schema": SCHEMA, "type": "object", "required": ["value"],
                         "additionalProperties": False, "properties": {"value": {"type": "integer"}}},
        "result_schema": {"$schema": SCHEMA, "type": "object"},
        **changes,
    })


class Shell:
    """`calls` counts identity, arguments, ledger and handler; `outcome` is what the owner does."""

    def __init__(self, monkeypatch, *, resolver=None, authorities=("demo:read", "demo:write"),
                 strict: bool = True, definitions=None, **app: Any) -> None:
        self.calls: Counter[str] = Counter()
        self.outcome: Callable[[], Any] = lambda: {"ok": True}
        self.ledger: dict[str, Any] = {}
        real = catalog_module.first_failure

        def first_failure(schema, value):
            self.calls["arguments"] += 1
            return real(schema, value)

        monkeypatch.setattr(catalog_module, "first_failure", first_failure)

        def resolve(request):
            self.calls["identity"] += 1
            if resolver is not None:
                return resolver(request)
            if request.headers.get("authorization") != "Bearer good":
                raise IdentityResolutionError("a valid bearer identity is required")
            return Identity(actor="tester", environment="test", authorities=frozenset(authorities),
                            repo_ids=frozenset({"repo-a"}))

        def handler(arguments, context):
            self.calls["handler"] += 1
            self.context = context
            if context.idempotency_key is not None:
                self.calls["ledger"] += 1
                self.ledger[context.idempotency_key] = arguments
            return self.outcome()

        self.registry = CatalogRegistry()
        for item in definitions or [definition(WRITE, "write", "optional"),
                                    definition(READ, "read", "not-allowed")]:
            self.registry.register(item, handler)
        settings = {"environment_name": "test", "compatibility_state": "compatible",
                    "strict_transport": strict, **app.pop("settings", {})}
        self.app = create_app(settings=ServiceSettings(**settings), registry=self.registry,
                              identity_resolver=resolve, **app)
        self.http = TestClient(self.app)

    def post_v1(self, **changes: Any):
        """The same call on /v1, which needs no revision."""
        body = self.envelope(schema_version="invocation/v1", catalog_revision=..., **changes)
        return self.post(body, path="/api/invoke/v1", headers={"X-Vuoro-Client-Protocol": "1"})

    @property
    def revision(self) -> str:
        return self.http.get(CATALOG, headers={"X-Vuoro-Client-Protocol": "2"}).json()["revision"]

    def envelope(self, **changes: Any) -> dict[str, Any]:
        value = {"schema_version": "strict-invocation/v1", "request_id": "req-1", "operation": WRITE,
                 "arguments": {"value": 1}, "catalog_revision": self.revision, "repo_id": "repo-a",
                 "idempotency_key": "key-1", **changes}
        return {name: item for name, item in value.items() if item is not ...}

    def post(self, body: Any, *, headers: dict[str, str] | None = None, path: str = INVOKE):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.http.post(path, content=raw, headers={
            "Content-Type": "application/json", "X-Vuoro-Client-Protocol": "2",
            "Authorization": "Bearer good", **(headers or {})})


def reject(code: str, status: int, **details: Any):
    def raising():
        raise OperationRejectedError(code, "refused by the owner", http_status=status, **details)
    return raising


def undisclosed():
    raise ResourceNotFoundDisclosure
