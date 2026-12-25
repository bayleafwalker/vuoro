"""Bounds on the strict route over a real loopback server.

Tests parametrised over both routes also show what holds for /v1. Tests of the
Content-Encoding refusal and of the response limit are about the strict route
only: /v1 has neither.
"""
from __future__ import annotations

import asyncio
import gzip
import json

import httpx
import pytest
import uvicorn

from loopback import LIMIT, Served, serve_settings, status_of, until
from strict_shell import INVOKE, READ, WRITE, Shell
from vuoro_client.strict import StrictCallError
from vuoro_service.body_limit import DEFAULT_INVOKE_BODY_LIMIT_BYTES
from vuoro_service.rate_limit import RateLimiter

V1 = "/api/invoke/v1"
ROUTES = [(INVOKE, LIMIT, "2"), (V1, DEFAULT_INVOKE_BODY_LIMIT_BYTES, "1")]


@pytest.fixture
def settings(monkeypatch):
    return serve_settings(monkeypatch)


def body_for(shell, path: str, served: Served) -> bytes:
    revision = httpx.get(served.url + "/api/strict/v1/catalog",
                         headers={"X-Vuoro-Client-Protocol": "2"}).json()["revision"]
    changes = {"schema_version": "invocation/v1", "catalog_revision": ...} if path == V1 else {
        "catalog_revision": revision}
    envelope = {"schema_version": "strict-invocation/v1", "request_id": "raw-1", "operation": READ,
                "arguments": {"value": 1}, "repo_id": "repo-a", **changes}
    return json.dumps({name: item for name, item in envelope.items() if item is not ...}).encode()


def read_once(served: Served):
    async def run():
        async with served.client() as client:
            await client.discover(deadline_seconds=5)
            return await client.invoke(READ, {"value": 1}, repo_id="repo-a", deadline_seconds=5)
    return asyncio.run(run())


@pytest.mark.parametrize(("path", "limit", "protocol"), ROUTES)
def test_stalled_senders_reach_nothing_and_others_are_served(monkeypatch, settings, path, limit, protocol):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        body = body_for(shell, path, served)
        stalled = [served.send(f"Content-Length: {len(body)}\r\n", body[:1], path=path, protocol=protocol)
                   for _ in range(8)]
        until(lambda: served.requests.count(path) == 8)
        assert read_once(served) == {"ok": True}
        assert shell.calls["identity"] == shell.calls["handler"] == 1  # the other caller's

        # A slow sender that does finish is served; the service sets no deadline.
        for start in range(1, len(body), 20):
            stalled[0].sendall(body[start:start + 20])
        assert status_of(stalled[0]) == 200
        for connection in stalled:
            connection.close()
        until(lambda: not served.connections)
        assert shell.calls["handler"] == 2  # an abandoned body is never an invocation


@pytest.mark.parametrize(("path", "limit", "protocol"), ROUTES)
def test_an_unfinished_body_delays_shutdown(monkeypatch, settings, path, limit, protocol):
    """A limitation, on both routes: `serve` sets no graceful shutdown timeout."""
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        stalled = served.send("Content-Length: 100\r\n", b"{", path=path, protocol=protocol)
        until(lambda: served.requests)
        served.server.should_exit = True
        served.thread.join(1.0)
        assert served.thread.is_alive()
        stalled.close()
        served.thread.join(5)
        assert not served.thread.is_alive()


def test_a_reader_that_stops_holds_at_most_one_response_and_others_are_served(monkeypatch, settings):
    shell = Shell(monkeypatch)
    shell.outcome = lambda: {"blob": "x" * (LIMIT - 1000)}
    with Served(shell.app, settings) as served:
        body = body_for(shell, INVOKE, served)
        until(lambda: not served.connections)
        stopped = served.send(f"Content-Length: {len(body)}\r\n", body, path=INVOKE, receive_buffer=4096)
        until(lambda: shell.calls["handler"] == 1)
        [connection] = served.connections
        shell.outcome = lambda: {"ok": True}
        assert read_once(served) == {"ok": True}
        # What the kernel did not take stays in the process, never more than the response.
        assert connection in served.connections
        assert 0 < connection.transport.get_write_buffer_size() <= LIMIT + 1024
        stopped.close()
        until(lambda: connection not in served.connections)


@pytest.mark.parametrize(("path", "limit", "protocol"), ROUTES)
def test_a_declared_length_over_the_limit_is_refused_without_a_body(monkeypatch, settings, path, limit, protocol):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        connection = served.send(f"Content-Length: {limit + 1}\r\n", path=path, protocol=protocol)
        assert status_of(connection) == 413
        assert served.body_bytes == 0 and not shell.calls
        connection.close()


@pytest.mark.parametrize(("path", "limit", "protocol"), ROUTES)
def test_an_undeclared_length_is_read_only_to_the_limit(monkeypatch, settings, path, limit, protocol):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        connection = served.send("Transfer-Encoding: chunked\r\n", path=path, protocol=protocol)
        chunk = b"10000\r\n" + b"x" * 65536 + b"\r\n"
        for _ in range(2 * limit // 65536):
            connection.sendall(chunk)
        connection.sendall(b"0\r\n\r\n")
        assert status_of(connection) == 413
        assert limit < served.body_bytes <= limit + 512 * 1024
        assert not shell.calls
        connection.close()


@pytest.mark.parametrize(("path", "limit", "protocol"), ROUTES)
def test_a_declared_length_below_the_body_never_reaches_the_owner(monkeypatch, settings, path, limit, protocol):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        connection = served.send("Content-Length: 5\r\n", b"x" * 100_000, path=path, protocol=protocol)
        assert status_of(connection) in (400, 422)
        assert served.body_bytes <= 5 and shell.calls["handler"] == 0
        connection.close()


@pytest.mark.parametrize(("path", "limit", "protocol"), ROUTES)
def test_bytes_past_the_declared_length_are_not_part_of_the_request(monkeypatch, settings, path, limit, protocol):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        body = body_for(shell, path, served)
        before = served.body_bytes
        connection = served.send(f"Content-Length: {len(body)}\r\n", body, path=path, protocol=protocol)
        assert status_of(connection) == 200
        connection.sendall(b"x" * 1000)
        until(lambda: not served.connections)  # not a request, so the connection ends
        assert served.body_bytes == before + len(body) and shell.calls["handler"] == 1
        connection.close()


def test_a_result_over_the_limit_is_not_sent(monkeypatch, settings):
    shell = Shell(monkeypatch)
    shell.outcome = lambda: {"blob": "x" * (LIMIT + 1)}

    async def run(served):
        async with served.client() as client:
            await client.discover()
            with pytest.raises(StrictCallError) as caught:
                await client.invoke(WRITE, {"value": 1}, repo_id="repo-a")
            return caught.value

    with Served(shell.app, settings) as served:
        error = asyncio.run(run(served))
    assert (error.code, error.classification.http_status) == ("adapter-result-invalid", 500)
    assert (error.classification.effect, error.classification.retry) == ("unknown", "reconcile-first")


@pytest.mark.parametrize(("encoding", "compress"), [
    ("gzip", True), ("gzip", False), ("deflate", False), ("identity, gzip", False)])
def test_an_encoded_request_is_refused_and_not_expanded(monkeypatch, settings, encoding, compress):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        body = body_for(shell, INVOKE, served)
        if compress:
            body = gzip.compress(body + b" " * (8 * LIMIT))
        answer = httpx.post(served.url + INVOKE, content=body, headers={
            "Content-Encoding": encoding, "X-Vuoro-Client-Protocol": "2", "Authorization": "Bearer good"})
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "invalid-invocation-envelope"
    assert not shell.calls


def test_the_identity_coding_is_not_an_encoding(monkeypatch, settings):
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        answer = httpx.post(served.url + INVOKE, content=body_for(shell, INVOKE, served), headers={
            "Content-Encoding": "Identity", "X-Vuoro-Client-Protocol": "2", "Authorization": "Bearer good"})
    assert answer.status_code == 200


class Endless:
    """Any server, not the service: answers every request with one large body."""

    def __init__(self, body: bytes, *, encoding: str | None = None, repeat: int = 1) -> None:
        self.body, self.encoding, self.repeat = body, encoding, repeat

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        headers = [(b"content-type", b"application/json")]
        if self.encoding:
            headers.append((b"content-encoding", self.encoding.encode()))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        for _ in range(self.repeat):
            await send({"type": "http.response.body", "body": self.body, "more_body": True})
        await send({"type": "http.response.body", "body": b""})


def refused_discovery(served: Served) -> StrictCallError:
    async def run():
        async with served.client() as client:
            with pytest.raises(StrictCallError) as caught:
                await client.discover()
            return caught.value
    return asyncio.run(run())


def count_read(monkeypatch) -> list[int]:
    """The sizes of the body pieces the client takes, after any decoding."""
    sizes: list[int] = []
    real = httpx.Response.aiter_bytes

    async def counted(self, *args, **kwargs):
        async for chunk in real(self, *args, **kwargs):
            sizes.append(len(chunk))
            yield chunk

    monkeypatch.setattr(httpx.Response, "aiter_bytes", counted)
    return sizes


def test_the_client_stops_reading_at_its_limit(monkeypatch, settings):
    sizes = count_read(monkeypatch)
    handshake_limit = 256 * 1024
    with Served(Endless(b" " * 65536, repeat=1024), settings) as served:  # 64 MiB
        error = refused_discovery(served)
    assert "larger than the contract allows" in str(error)
    assert handshake_limit < sum(sizes) <= handshake_limit + 1024 * 1024


def test_the_client_expands_nothing_from_a_compressed_response(monkeypatch, settings):
    bomb = gzip.compress(b" " * (64 * LIMIT))
    assert len(bomb) < LIMIT // 8  # 256 MiB, well inside the limit while compressed
    sizes = count_read(monkeypatch)
    expanded: list[int] = []
    real = httpx._decoders.GZipDecoder.decode

    def decode(self, data):
        output = real(self, data)
        expanded.append(len(output))
        return output

    monkeypatch.setattr(httpx._decoders.GZipDecoder, "decode", decode)
    with Served(Endless(bomb, encoding="gzip"), settings) as served:
        error = refused_discovery(served)
    assert (sum(expanded), sum(sizes)) == (0, 0)  # bytes expanded, bytes taken
    assert "compressed" in str(error)


def calls(served: Served, count: int, *, name: str = READ, deadline: float = 20.0, **options):
    async def run():
        async with served.client() as client:
            await client.discover()
            return await asyncio.gather(*(client.invoke(
                name, {"value": 1}, repo_id="repo-a", deadline_seconds=deadline, **options)
                for _ in range(count)), return_exceptions=True)
    return asyncio.run(run())


def test_past_the_rate_limit_every_call_is_still_sent_once(monkeypatch, settings):
    shell = Shell(monkeypatch, rate_limiter=RateLimiter(capacity=3, refill_per_second=1e-9))
    with Served(shell.app, settings) as served:
        outcomes = calls(served, 40)
        assert served.requests.count(INVOKE) == 40
    refused = [item for item in outcomes if isinstance(item, StrictCallError)]
    assert len(refused) == 37 and shell.calls["handler"] == 3
    assert {(item.code, item.classification.category, item.classification.effect, item.classification.retry)
            for item in refused} == {("rate-limit-exceeded", "limit", "none", "retry-later")}


def test_many_concurrent_calls_are_each_sent_once(monkeypatch, settings):
    # More than the client's connection pool, so some wait for a connection.
    shell = Shell(monkeypatch)
    with Served(shell.app, settings) as served:
        outcomes = calls(served, 150)
        assert served.requests.count(INVOKE) == 150
    assert outcomes == [{"ok": True}] * 150


@pytest.mark.parametrize(("key", "retry"), [(None, "reconcile-first"), ("key-1", "resend-same-key")])
def test_calls_an_overloaded_owner_does_not_answer_are_not_resent(monkeypatch, settings, key, retry):
    shell = Shell(monkeypatch)
    release = asyncio.Event()

    async def held():
        await release.wait()
        return {"ok": True}

    shell.outcome = held
    with Served(shell.app, settings) as served:
        outcomes = calls(served, 20, name=WRITE, deadline=1.0, idempotency_key=key)
        assert served.requests.count(INVOKE) == 20 and shell.calls["handler"] == 20
        served.server.force_exit = True  # the handlers never return
    assert {(item.classification.effect, item.classification.retry) for item in outcomes} == {("unknown", retry)}
