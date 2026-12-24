"""The strict client, the generated SDK and the default client against one real shell."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import socket
import sys
import threading
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
import pytest
import uvicorn

from vuoro_client import AsyncVuoroClient, Profile, StrictProfile
from vuoro_client.strict import StrictCallError, StrictVuoroClient
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry
from vuoro_service.contracts import OperationDefinition
from vuoro_service.identity import Identity, StaticBearerIdentityResolver

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "https://json-schema.org/draft/2020-12/schema"
PUT = "demo.item.put-v1"
PROFILE = Profile("test", "https://vuoro.example", "file:/credential", "test")


class Shell:
    def __init__(self, description="First.", *, strict=True):
        self.stored: dict[str, dict] = {}
        self.fail_after_commit = False
        registry = CatalogRegistry()
        registry.register(OperationDefinition(
            name=PUT, owning_domain="demo", execution_semantics="write", idempotency="required",
            required_authority="demo:write",
            input_schema={"$schema": SCHEMA, "description": description, "type": "object",
                          "required": ["value"], "additionalProperties": False,
                          "properties": {"value": {"type": "integer"}}},
            result_schema={"$schema": SCHEMA, "type": "object", "required": ["replayed"]}),
            lambda arguments, context: self.put(arguments, context))
        self.app = create_app(
            settings=ServiceSettings(environment_name="test", compatibility_state="compatible",
                                     strict_transport=strict),
            registry=registry,
            identity_resolver=StaticBearerIdentityResolver({"token": Identity(
                actor="tester", environment="test", authorities=frozenset({"demo:write"}))}))
        self.requests: list[str] = []

    def put(self, arguments, context):
        replayed = context.idempotency_key in self.stored
        self.stored[context.idempotency_key] = arguments
        if self.fail_after_commit:
            raise ConnectionError("lost after commit")
        return {"replayed": replayed}


class Route(httpx.AsyncBaseTransport):
    """Sends to one shell or another, as a load balancer does during a rollout."""

    def __init__(self, shell):
        self.shell = shell

    async def handle_async_request(self, request):
        self.shell.requests.append(request.url.path)
        return await httpx.ASGITransport(app=self.shell.app).handle_async_request(request)


def strict_client(route):
    return StrictVuoroClient(StrictProfile(PROFILE), lambda _: "token", transport=route)


def test_a_replica_with_another_catalog_refuses_and_the_caller_decides():
    old, new = Shell(), Shell("Second.")

    async def run():
        route = Route(old)
        async with strict_client(route) as client:
            first = await client.discover()
            route.shell = new
            with pytest.raises(StrictCallError) as caught:
                await client.invoke(PUT, {"value": 1}, idempotency_key="k")
            assert caught.value.code == "stale-catalog" and caught.value.classification.effect == "none"
            assert new.requests == ["/api/strict/v1/invoke"] and not new.stored and not old.stored
            assert (await client.discover())["revision"] != first["revision"]
            assert await client.invoke(PUT, {"value": 1}, idempotency_key="k") == {"replayed": False}
    asyncio.run(run())
    assert new.stored == {"k": {"value": 1}}


def test_a_failure_after_commit_is_reconciled_with_the_same_key():
    shell = Shell()

    async def run():
        async with strict_client(Route(shell)) as client:
            await client.discover()
            shell.fail_after_commit = True
            with pytest.raises(StrictCallError) as caught:
                await client.invoke(PUT, {"value": 1}, idempotency_key="k")
            found = caught.value.classification
            assert (found.effect, found.retry) == ("unknown", "resend-same-key")
            assert shell.stored == {"k": {"value": 1}}
            shell.fail_after_commit = False
            # The caller, not the client, follows the guidance.
            assert await client.invoke(PUT, {"value": 1}, idempotency_key="k") == {"replayed": True}
    asyncio.run(run())


def test_a_service_without_the_strict_routes_is_not_called_on_v1():
    shell = Shell(strict=False)

    async def run():
        async with strict_client(Route(shell)) as client:
            with pytest.raises(StrictCallError) as caught:
                await client.discover()
            assert caught.value.classification.category == "unavailable"
    asyncio.run(run())
    assert shell.requests == ["/api/strict/v1/handshake"]


@contextmanager
def listening(app):
    """The application behind the server a deployment runs, on a loopback port."""
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()
    assert not thread.is_alive()


@pytest.mark.parametrize("stop", ["cancel", "deadline"])
def test_a_write_goes_on_when_the_caller_stops_waiting(stop):
    """Neither side undoes it: the client sends nothing more, the service finishes."""
    shell = Shell()
    started, release, finished, posts = threading.Event(), threading.Event(), threading.Event(), []

    async def slow(arguments, context):
        posts.append(context.request_id)
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        shell.stored[context.idempotency_key] = arguments
        finished.set()
        return {"replayed": False}

    shell.put = slow

    async def run(endpoint):
        profile = StrictProfile(Profile("test", endpoint, "file:/credential", "test"))
        async with StrictVuoroClient(profile, lambda _: "token") as client:
            revision = (await client.discover())["revision"]
            call = asyncio.create_task(client.invoke(
                PUT, {"value": 1}, idempotency_key="k", deadline_seconds=0.5 if stop == "deadline" else 30))
            assert await asyncio.to_thread(started.wait, 10)
            if stop == "cancel":
                call.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await call
            else:
                with pytest.raises(StrictCallError) as caught:
                    await call
                assert caught.value.classification.effect == "unknown"
            assert client.catalog_revision == revision
        # The connection is closed and the write is still running.
        await asyncio.sleep(0.2)
        assert not finished.is_set() and not shell.stored
        release.set()
        assert await asyncio.to_thread(finished.wait, 10)

    try:
        with listening(shell.app) as endpoint:
            asyncio.run(run(endpoint))
    finally:
        release.set()
    assert shell.stored == {"k": {"value": 1}} and len(posts) == 1


def test_the_released_owner_catalog_passes_the_client_checks():
    """Every schema of the largest real catalog, when the pinned owner is installed."""
    if os.getenv("REQUIRE_PINNED_OWNER") != "1":
        pytest.importorskip("sprintctl", reason="requires the pinned work owner wheel")
    from sprintctl.vuoro_adapter import register_work_catalog

    application = MagicMock(maintenance_resource_schema_available=lambda: True)
    application.store.remote_schema_version = 10**6
    shell, registry = Shell(), CatalogRegistry()
    register_work_catalog(registry, application)
    shell.app = create_app(
        settings=ServiceSettings(environment_name="test", compatibility_state="compatible", strict_transport=True),
        registry=registry, identity_resolver=StaticBearerIdentityResolver({}))

    async def run():
        async with strict_client(Route(shell)) as client:
            return await client.discover()
    assert len(asyncio.run(run())["operations"]) > 100


@pytest.mark.parametrize("strict", [False, True])
def test_the_default_client_is_unaffected(strict):
    shell = Shell(strict=strict)

    async def run():
        async with AsyncVuoroClient(PROFILE, lambda _: "token", transport=Route(shell)) as client:
            await client.handshake()
            assert await client.invoke(PUT, {"value": 1}, idempotency_key="k") == {"replayed": False}
    asyncio.run(run())
    assert shell.requests == ["/api/meta/v1/handshake", "/api/catalog/v1", "/api/invoke/v1"]


def test_the_generated_sdk_talks_to_the_service(monkeypatch):
    shell = Shell()
    sdk, = (ROOT / "packages/vuoro-service/generated/clients/python").glob("*_client")
    monkeypatch.syspath_prepend(str(sdk.parent))
    # A cache file would be an unlisted file in the generated tree.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    server = TestClient(shell.app)

    def forward(request):
        answer = server.request(request.method, request.url.path, content=request.content, headers=request.headers)
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    native = import_module(f"{sdk.name}.client").Client(base_url="https://vuoro.example")
    with httpx.Client(base_url="https://vuoro.example", transport=httpx.MockTransport(forward)) as http:
        client = import_module(f"{sdk.name}.validated_client").create_validated_client(
            client=native.set_httpx_client(http),
            integrity_sha256=sha256((sdk / "data/integrity.json").read_bytes()).hexdigest())
        headers = {"x-vuoro-client-protocol": "2", "authorization": "Bearer token"}
        assert client.handshake(**headers).status == 200
        catalog = client.catalog(**headers)
        body = {"schema_version": "strict-invocation/v1", "request_id": "req-1", "operation": PUT,
                "arguments": {"value": 1}, "idempotency_key": "k", "catalog_revision": catalog.body["revision"]}
        accepted = client.invoke(**headers, body=body)
        assert (accepted.status, accepted.body["result"]) == (200, {"replayed": False})
        stale = client.invoke(**headers, body={**body, "catalog_revision": "0" * 64})
        assert (stale.status, stale.body["error"]["code"]) == (409, "stale-catalog")
        with pytest.raises(ValueError):
            client.invoke(**headers, body={name: value for name, value in body.items() if name != "catalog_revision"})
    assert json.loads(json.dumps(shell.stored)) == {"k": {"value": 1}}
