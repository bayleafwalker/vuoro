"""A real uvicorn server on loopback, with the settings of `vuoro-service serve`."""
from __future__ import annotations

import socket
import threading
import time
from typing import Any

import uvicorn

from vuoro_client import Profile, StrictProfile
from vuoro_client.strict import StrictVuoroClient
from vuoro_service import cli

LIMIT = 4 * 1024 * 1024  # of one strict request or response body


def serve_settings(monkeypatch) -> dict[str, Any]:
    """What `serve` passes to uvicorn, apart from the application and address."""
    seen: dict[str, Any] = {}
    with monkeypatch.context() as patched:
        patched.setattr(uvicorn, "run", lambda _app, **options: seen.update(options))
        assert cli.main(["serve"]) == 0
    return {name: value for name, value in seen.items() if name not in ("factory", "host", "port")}


def until(condition, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "condition not reached"
        time.sleep(0.01)


class Served:
    """Counts what reaches the application: requests by path, and body bytes."""

    def __init__(self, app: Any, settings: dict[str, Any], *, port: int = 0) -> None:
        self.app, self.requests, self.body_bytes = app, [], 0
        #: Set to break the connection in the middle of the next response body.
        self.cut_next_response = False
        self.server = uvicorn.Server(uvicorn.Config(
            self._counted, host="127.0.0.1", port=port, log_level="critical", interface="asgi3", **settings))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    async def _counted(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        self.requests.append(scope["path"])

        async def counted_receive():
            message = await receive()
            self.body_bytes += len(message.get("body", b""))
            return message

        async def cut_send(message):
            if self.cut_next_response and message["type"] == "http.response.body":
                self.cut_next_response = False
                await send({"type": "http.response.body", "body": message["body"][:10], "more_body": True})
                raise ConnectionAbortedError("cut by the test")
            await send(message)

        await self.app(scope, counted_receive, cut_send)

    def __enter__(self) -> Served:
        self.thread.start()
        until(lambda: self.server.started)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(5)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(5)

    @property
    def connections(self) -> list[Any]:
        return list(self.server.server_state.connections)

    def client(self, token: str = "good") -> StrictVuoroClient:
        profile = StrictProfile(Profile("test", self.url, "file:/credential", "test"))
        return StrictVuoroClient(profile, lambda _: token)

    def send(self, headers: str, body: bytes = b"", *, path: str, receive_buffer: int | None = None,
             protocol: str = "2") -> socket.socket:
        """A raw POST: the headers and as much of the body as given."""
        connection = socket.socket()
        if receive_buffer:
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, receive_buffer)
        connection.settimeout(10)
        connection.connect(("127.0.0.1", self.port))
        head = (f"POST {path} HTTP/1.1\r\nHost: test\r\nAuthorization: Bearer good\r\n"
                f"Content-Type: application/json\r\nX-Vuoro-Client-Protocol: {protocol}\r\n{headers}\r\n")
        connection.sendall(head.encode() + body)
        return connection


def status_of(connection: socket.socket) -> int:
    received = b""
    while b"\r\n" not in received:
        chunk = connection.recv(4096)
        assert chunk, "closed without an answer"
        received += chunk
    return int(received.split()[1])
