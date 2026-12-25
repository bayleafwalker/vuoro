"""One log line for each API request: who called, with which client, and what.

A line never holds a token, an argument, a payload, a repository or any other
text from the request, except the client's own short name and version. Those are
under ``client.stated``, because anyone can send any name. ``client.proven`` is
the client id that the identity resolver verified. See docs/architecture/request-log.md.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from vuoro_service.identity import Identity

LOGGER = logging.getLogger("vuoro_service.requests")
_PREFIXES = ("/api/", "/internal/")
_IDENTITY, _OPERATION = "vuoro_logged_identity", "vuoro_logged_operation"
# The first product of a User-Agent. Anything else counts as not stated.
_PRODUCT = re.compile(rb"([A-Za-z0-9][A-Za-z0-9._-]{0,63})/([A-Za-z0-9][A-Za-z0-9._+-]{0,31})(?:[ ;].*)?", re.S)


def note_identity(state: Any, identity: Identity) -> None:
    setattr(state, _IDENTITY, identity)


def note_operation(state: Any, name: str) -> None:
    """Only for a name found in the catalog: the log does not repeat other text."""
    setattr(state, _OPERATION, name)


def stated_client(scope: Scope) -> dict[str, str] | None:
    values = [value for name, value in scope.get("headers", ()) if name == b"user-agent"]
    match = _PRODUCT.fullmatch(values[0]) if len(values) == 1 else None
    return match and {"name": match[1].decode("ascii"), "version": match[2].decode("ascii")}


def record(scope: Scope, status: int | None) -> dict[str, Any]:
    state = scope["state"]
    identity = state.get(_IDENTITY)
    return {
        "event": "vuoro.request",
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "route": getattr(scope.get("route"), "path", None),
        "operation": state.get(_OPERATION),
        "status": status,
        # The actor is left out: it can be a person's name.
        "identified": identity is not None,
        "principal": identity and _short(identity.principal_id),
        "client": {"proven": identity and _short(identity.client_id), "stated": stated_client(scope)},
    }


def _short(value: str | None) -> str | None:
    return value if value is None else value[:256]


class RequestLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(_PREFIXES):
            return await self.app(scope, receive, send)
        scope.setdefault("state", {})
        status: int | None = None

        async def noted(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, noted)
        finally:
            LOGGER.info("%s", json.dumps(record(scope, status), separators=(",", ":")))


def write_to_stdout() -> None:
    """Python drops INFO records of a logger nobody configured, and uvicorn configures only its own."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    LOGGER.handlers[:] = [handler]
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
