"""Run the pinned owners' read-only startup compatibility checks.

The same calls ``create_composed_app`` makes at startup: Sprintctl's
``compatibility_handshake`` on the work store, Auditctl's
``check_compatibility`` for the runtime role, and vuoro-workspace's
``KnowledgeApplication.compatibility`` (schema, runtime role, not owner or
superuser) for the knowledge store.  None migrates.  Callers
must point the DSNs at a disposable database only.  Output: one JSON object.
"""

import json
import logging
import os
import re

#: Every domain a deployable composition pins. A domain whose DSN was not
#: handed to the probe is reported as an unknown, never silently skipped.
DOMAINS = ("work", "audit", "knowledge")


def _version(name):
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(name)
    except PackageNotFoundError:
        return None


def _jsonable(value):
    return json.loads(json.dumps(value, default=str))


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


def _connect(operation, *args, **kwargs):
    """Open a connection; an error from it is reported with a fixed message.

    Kept here rather than imported from ``_connect.py``: this file also runs
    inside released images. It treats errors the same way.
    """
    # psycopg logs each failed attempt too; the logger is off meanwhile.
    logger = logging.getLogger("psycopg")
    disabled, logger.disabled = logger.disabled, True
    parsing = False
    try:
        if args and isinstance(args[0], str):
            from psycopg.conninfo import conninfo_to_dict

            parsing = True
            conninfo_to_dict(args[0])
            parsing = False
        return operation(*args, **kwargs)
    except Exception as error:  # noqa: BLE001 - replaced below
        import psycopg

        if not isinstance(error, (psycopg.Error, UnicodeError)):
            raise
        kind = ("invalid connection string" if parsing else
                _kind(str(error)) if isinstance(error, psycopg.Error) else "cause not reported")
        name, sqlstate = type(error).__name__, getattr(error, "sqlstate", None)
    finally:
        logger.disabled = disabled
    if sqlstate:
        name += f", SQLSTATE {sqlstate}"
    # Raised outside the handler, so that __context__ does not keep the original.
    raise ConnectionError(f"database connection failed ({name}): {kind}")


def observe(env):
    pins = json.loads(env.get("VUORO_OPS_PINS") or "{}")
    installed = {name: _version(name) for name in pins}
    observation = {
        "schema_version": "vuoro-ops-compatibility/v1",
        "pinned": pins,
        "installed": installed,
        "pins_satisfied": all(installed[name] == pins[name] for name in pins),
        "domains": {},
        "unknowns": [
            f"domain-not-checked:{domain}"
            for domain in DOMAINS
            if not env.get(f"VUORO_OPS_{domain.upper()}_DSN")
        ],
    }
    if not observation["pins_satisfied"]:
        return observation
    work_dsn = env.get("VUORO_OPS_WORK_DSN")
    if work_dsn:
        try:
            from sprintctl import pg as work_pg
            from sprintctl import pg_migrations as work_migrations

            store = _connect(work_pg.get_connection, work_dsn)
            factory = getattr(store, "connection_factory", None)
            if factory is not None:
                store.connection_factory = lambda: _connect(factory)
            try:
                handshake = work_migrations.compatibility_handshake(store)
            finally:
                close = getattr(store.conn, "close", None)
                if close is not None:
                    close()
            observation["domains"]["work"] = {
                "compatible": bool(handshake.get("compatible")),
                "reason": handshake.get("reason"),
                "handshake": _jsonable(handshake),
            }
        except Exception as error:  # noqa: BLE001 - observation, never raise
            observation["domains"]["work"] = {
                "compatible": False,
                "reason": "probe-error",
                "error": f"{type(error).__name__}: {str(error)[:300]}",
            }
    audit_dsn = env.get("VUORO_OPS_AUDIT_DSN")
    if audit_dsn:
        try:
            import psycopg
            from psycopg.rows import dict_row
            from auditctl.vuoro_adapter import VuoroAuditAdapter

            adapter = VuoroAuditAdapter(
                connection_factory=lambda: _connect(psycopg.connect, audit_dsn, row_factory=dict_row),
                schema=env.get("VUORO_OPS_AUDIT_SCHEMA", "audit"),
            )
            record = adapter.compatibility()
            observation["domains"]["audit"] = {
                "compatible": bool(record.get("compatible")),
                "reason": ",".join(record.get("reasons") or ()) or None,
                "handshake": _jsonable(record),
            }
        except Exception as error:  # noqa: BLE001
            observation["domains"]["audit"] = {
                "compatible": False,
                "reason": "probe-error",
                "error": f"{type(error).__name__}: {str(error)[:300]}",
            }
    knowledge_dsn = env.get("VUORO_OPS_KNOWLEDGE_DSN")
    if knowledge_dsn:
        try:
            import psycopg
            from vuoro_workspace.vuoro_adapter import KnowledgeApplication

            role = env.get("VUORO_OPS_KNOWLEDGE_ROLE") or ""
            application = KnowledgeApplication(
                lambda: _connect(psycopg.connect, knowledge_dsn, autocommit=True),
                None,  # the read-only gate never touches the object store
                schema=env.get("VUORO_OPS_KNOWLEDGE_SCHEMA", "knowledge"),
                runtime_role=role,
            )
            record = application.compatibility()
            observation["domains"]["knowledge"] = {
                "compatible": bool(record.get("compatible")),
                "reason": ",".join(record.get("reasons") or ()) or None,
                "handshake": _jsonable(record),
            }
        except Exception as error:  # noqa: BLE001
            observation["domains"]["knowledge"] = {
                "compatible": False,
                "reason": "probe-error",
                "error": f"{type(error).__name__}: {str(error)[:300]}",
            }
    return observation


if __name__ == "__main__":
    print(json.dumps(observe(dict(os.environ)), sort_keys=True))
