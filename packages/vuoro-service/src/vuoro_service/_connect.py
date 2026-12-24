"""Database connection errors use a fixed message.

Each package that connects keeps an identical copy, so that none needs a new
dependency for it. tests/test_database_connect_guard.py compares the copies
and requires connections to be opened through this module.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
import logging
import re
from typing import Any

_CONNECTING: ContextVar[bool] = ContextVar("connecting", default=False)
# psycopg logs each failed attempt too; those records are dropped here.
logging.getLogger("psycopg").addFilter(lambda record: not _CONNECTING.get())

# A libpq report may hold several lines of this form; the last one is the final try.
_ATTEMPT = re.compile(r'connection to server (?:at|on socket) "[^\n]*? failed: ')
# Matched at the start of the final attempt's message only. A message that
# matches none of these gets no label, which is better than a wrong one.
_KINDS = (
    (r"Connection refused\s+Is the server running", "connection refused"),
    (r"No such file or directory\s+Is the server running locally", "server socket not found"),
    (r"FATAL:\s+password authentication failed for user ", "password authentication failed"),
    (r"fe_sendauth: no password supplied", "no password supplied"),
    (r'FATAL:\s+(?:database|role) "[^\n]*" does not exist', "database or role does not exist"),
    (r"(?:connection )?timeout expired", "timed out"),
    (r"failed to resolve host '", "host name not resolved"),
    (r'could not translate host name "', "host name not resolved"),
    (r"invalid (?:integer value|port number|\w+ value)\b", "invalid connection string"),
    (r"bad value for connect_timeout", "invalid connection string"),
)


def _kind(text: str) -> str:
    # psycopg puts the final attempt first and lists every attempt after it.
    final = text.split("\nMultiple connection attempts failed.")[0]
    starts = [match.end() for match in _ATTEMPT.finditer(final)]
    final = final[starts[-1]:] if starts else re.sub(r"^connection (?:failed|is bad): ", "", final)
    return next((label for pattern, label in _KINDS if re.match(pattern, final)), "cause not reported")


def connect(operation: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run ``operation``, which opens a connection, with fixed error messages.

    A connection string given as the first argument is parsed first, in its own
    step. After that, a psycopg error keeps its class and any other error is
    left as it is, unless it is a text encoding error. The original is not
    chained.
    """
    if args and isinstance(args[0], str):
        _parse(args[0])
    token = _CONNECTING.set(True)
    try:
        return operation(*args, **kwargs)
    except Exception as error:
        failure = _replacement(error)
        if failure is None:
            raise
    finally:
        _CONNECTING.reset(token)
    # Raised outside the handler, so that __context__ does not keep the original.
    raise failure


def _parse(dsn: str) -> None:
    try:
        from psycopg import ProgrammingError
        from psycopg.conninfo import conninfo_to_dict
    except ImportError:
        return  # without the driver, the operation reports that itself
    try:
        conninfo_to_dict(dsn)
        return
    except (ProgrammingError, UnicodeError) as error:
        failure = _replacement(error, "invalid connection string")
    raise failure


def _replacement(error: Exception, kind: str | None = None) -> Exception | None:
    try:
        import psycopg

        driver_error: Any = psycopg.Error
    except (ImportError, AttributeError):
        driver_error = ()
    if isinstance(error, driver_error):
        cls: type[Exception] = type(error)
        kind = kind or _kind(str(error))
    elif isinstance(error, UnicodeError):
        cls = ValueError
        kind = kind or "cause not reported"
    else:
        return None
    name = type(error).__name__
    sqlstate = getattr(error, "sqlstate", None)
    if sqlstate:
        name += f", SQLSTATE {sqlstate}"
    message = f"database connection failed ({name}): {kind}."
    if kind in ("invalid connection string", "host name not resolved"):
        message += " Percent-encode special characters in a connection URL."
    try:
        return cls(message)
    except Exception:  # noqa: BLE001 - a class that needs more than a message
        return psycopg.OperationalError(message)


def open_work_store(work_pg: Any, dsn: str) -> Any:
    """``get_connection`` of the work owner, including its later reconnects."""
    store = connect(work_pg.get_connection, dsn)
    factory = getattr(store, "connection_factory", None)
    if factory is not None:
        store.connection_factory = lambda: connect(factory)
    return store
