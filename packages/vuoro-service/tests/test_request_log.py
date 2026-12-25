"""One line per request: countable per caller and client, and nothing secret in it."""

from __future__ import annotations

import json
import logging
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from strict_shell import READ, Shell, reject
from vuoro_service.app import create_app
from vuoro_service.identity import Identity, IdentityResolutionError
from vuoro_service.request_log import LOGGER, stated_client

SECRET = "s3cret-7f"


@pytest.fixture
def lines(caplog, monkeypatch):
    # Another test may have run `serve`, which configures this logger for the process.
    monkeypatch.setattr(LOGGER, "handlers", [])
    monkeypatch.setattr(LOGGER, "propagate", True)
    caplog.set_level(logging.INFO, logger=LOGGER.name)

    def read():
        return [json.loads(item.getMessage()) for item in caplog.records if item.name == LOGGER.name]

    return read


def resolver(request):
    if request.headers.get("authorization") != "Bearer good":
        raise IdentityResolutionError("a valid bearer identity is required")
    return Identity(actor="Jane Doe", environment="test", authorities=frozenset({"demo:read", "demo:write"}),
                    repo_ids=frozenset({"repo-a"}), principal_id="iss:u1:3", client_id="client-1")


@pytest.mark.parametrize("transport", ["post", "post_v1"])
def test_an_authenticated_call_names_principal_client_and_operation(monkeypatch, lines, transport):
    shell = Shell(monkeypatch, resolver=resolver)
    shell.http.headers["User-Agent"] = "vuoro-client/0.3.0 extra"
    if transport == "post":
        response = shell.post(shell.envelope(operation=READ, idempotency_key=...))
    else:
        response = shell.post_v1(operation=READ, idempotency_key=...)
    assert response.status_code == 200, response.text
    line = lines()[-1]
    assert line.pop("time").endswith("+00:00")
    assert line == {
        "event": "vuoro.request", "operation": READ, "status": 200,
        "route": "/api/strict/v1/invoke" if transport == "post" else "/api/invoke/v1",
        "identified": True, "principal": "iss:u1:3",
        "client": {"proven": "client-1", "stated": {"name": "vuoro-client", "version": "0.3.0"}},
    }


@pytest.mark.parametrize("path", ["/api/strict/v1/invoke", "/api/invoke/v1"])
def test_a_caller_without_identity_is_logged_as_unidentified(monkeypatch, lines, path):
    shell = Shell(monkeypatch, resolver=resolver)
    del shell.http.headers["User-Agent"]
    strict = "strict" in path
    body = shell.envelope(**({} if strict else {"schema_version": "invocation/v1", "catalog_revision": ...}))
    before = len(lines())
    response = shell.post(body, path=path, headers={
        "Authorization": f"Bearer {SECRET}", "X-Vuoro-Client-Protocol": "2" if strict else "1"})
    assert response.status_code in (401, 403)
    [line] = lines()[before:]
    assert (line["identified"], line["principal"], line["client"]["proven"]) == (False, None, None)
    assert line["status"] == response.status_code


def test_no_secret_argument_payload_or_name_reaches_the_log(monkeypatch, lines, caplog):
    shell = Shell(monkeypatch, resolver=resolver)
    shell.http.headers["User-Agent"] = f"({SECRET}) x/1"
    shell.outcome = lambda: {"answer": SECRET}
    calls = [
        shell.post(shell.envelope(request_id=SECRET, idempotency_key=SECRET)),
        shell.post_v1(request_id=SECRET, idempotency_key=SECRET),
        shell.post(shell.envelope(arguments={"value": SECRET})),
        shell.post_v1(repo_id=SECRET),
        shell.post(shell.envelope(operation=SECRET)),
        shell.post_v1(operation=SECRET),
        shell.post(shell.envelope(), headers={"Authorization": f"Bearer {SECRET}"}),
        shell.post(SECRET.encode()),
        shell.post(SECRET.encode(), path="/api/invoke/v1"),
        shell.http.get(f"/api/{SECRET}?q={SECRET}"),
    ]
    shell.outcome = reject("invalid-state", 409, details={"why": SECRET})
    calls.append(shell.post(shell.envelope()))
    assert {item.status_code for item in calls} >= {200, 400, 404, 409}
    logged = [item.getMessage() for item in caplog.records if item.name == LOGGER.name]
    assert len(logged) >= len(calls)
    assert SECRET not in "".join(logged) and "Jane" not in "".join(logged)
    assert lines()[-1]["client"]["stated"] is None


def test_an_oversized_body_and_a_failing_owner_are_logged_too(monkeypatch, lines):
    shell = Shell(monkeypatch, resolver=resolver, settings={"invoke_body_limit_bytes": 2000})
    assert shell.post_v1(arguments={"value": "x" * 3000}).status_code == 413
    assert (lines()[-1]["status"], lines()[-1]["route"]) == (413, None)

    def broken():
        raise RuntimeError(SECRET)

    shell.outcome = broken
    status = shell.post_v1().status_code
    assert status >= 500 and lines()[-1]["status"] == status and lines()[-1]["identified"]


def test_an_unhandled_error_is_logged_with_the_500_the_client_gets(monkeypatch, lines):
    def crash(request):
        raise RuntimeError(SECRET)

    shell = Shell(monkeypatch, resolver=crash)
    http = TestClient(shell.app, raise_server_exceptions=False)
    response = http.post("/api/invoke/v1", headers={"X-Vuoro-Client-Protocol": "1"}, json={
        "schema_version": "invocation/v1", "request_id": "r", "operation": READ, "arguments": {"value": 1}})
    assert response.status_code == 500
    assert (lines()[-1]["status"], lines()[-1]["identified"]) == (500, False)


@pytest.mark.parametrize(("operation", "logged"), [(READ, READ), (SECRET, None)])
def test_the_budget_check_names_only_a_known_operation(monkeypatch, lines, operation, logged):
    shell = Shell(monkeypatch, resolver=resolver, budget_dispatch_authorizer=lambda *a, **k: {})
    path = "/internal/budget-dispatch/v1/authorize"
    response = shell.http.post(path, headers={"X-Vuoro-Client-Protocol": "1"}, json={
        "schema_version": "invocation/v1", "request_id": "r", "operation": operation, "arguments": {"value": 1}})
    assert response.status_code == 403
    assert (lines()[-1]["route"], lines()[-1]["operation"]) == (path, logged)


def test_the_internal_route_is_logged_and_health_is_not(lines):
    http = TestClient(create_app(budget_work_proof_authorizer=lambda context: {}))
    assert http.get("/health/live").status_code == 200
    assert lines() == []
    path = "/internal/budget-dispatch/v1/work-proof"
    assert http.post(path, content=b"{}").status_code == 403
    [line] = lines()
    assert (line["route"], line["status"], line["identified"], line["operation"]) == (path, 403, False, None)


@pytest.mark.parametrize(("values", "expected"), [
    ([b"vuoro-client/0.3.0"], ("vuoro-client", "0.3.0")),
    ([b"python-httpx/0.28.1"], ("python-httpx", "0.28.1")),
    ([b"vuoro-mcp-edge/0+unknown"], ("vuoro-mcp-edge", "0+unknown")),
    ([b"a/1 (jane@example.org)"], ("a", "1")),
    ([], None), ([b""], None), ([b"curl"], None), ([b"a/1", b"b/2"], None),
    ([b"a/1\n{}"], None), ([b"jane@example.org/1"], None), ([b"\xff/1"], None),
    ([b"a" * 65 + b"/1"], None), ([b"a/" + b"1" * 33], None),
])
def test_only_a_short_name_and_version_is_taken_from_the_client(values, expected):
    found = stated_client({"headers": [(b"user-agent", value) for value in values]})
    assert found == (expected and dict(zip(("name", "version"), expected)))


def test_serve_makes_the_lines_visible_on_stdout():
    """Without a handler Python drops INFO records, and nothing would show it."""
    code = """
import uvicorn
from vuoro_service import app, cli
def run(*args, **kwargs):
    import uvicorn.config
    uvicorn.config.Config("x:y", factory=True)  # applies uvicorn's own logging setup
    from fastapi.testclient import TestClient
    TestClient(app.create_app()).get("/api/catalog/v1")
uvicorn.run = run
raise SystemExit(cli.main(["serve"]))
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    [line] = [json.loads(item) for item in done.stdout.splitlines()]
    assert (line["event"], line["route"]) == ("vuoro.request", "/api/catalog/v1")
