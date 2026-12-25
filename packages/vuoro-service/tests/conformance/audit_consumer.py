"""One consumer of the audit operations, in a process of its own.

`python audit_consumer.py` composes the installed auditctl into the service,
runs the calls on stdin and prints the answers. The test starts it with the
older release first on PYTHONPATH, so that both versions run the same code.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys


def main() -> None:
    import auditctl
    import psycopg
    from auditctl.vuoro_adapter import VuoroAuditAdapter
    from fastapi.testclient import TestClient
    from psycopg.rows import dict_row
    from vuoro_service.app import ServiceSettings, create_app
    from vuoro_service.catalog import CatalogRegistry
    from vuoro_service.identity import Identity, StaticBearerIdentityResolver

    dsn, schema = os.environ["AUDIT_DSN"], os.environ["AUDIT_SCHEMA"]

    @contextlib.contextmanager
    def connection():
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            yield conn
        if os.environ.get("AUDIT_LOSE_COMMIT_ANSWER"):
            raise psycopg.OperationalError("the connection ended")

    registry = CatalogRegistry()
    VuoroAuditAdapter(connection_factory=connection, schema=schema).register(registry)
    app = create_app(
        settings=ServiceSettings(environment_name="test", environment_class="development",
                                 compatibility_state="compatible"),
        registry=registry,
        identity_resolver=StaticBearerIdentityResolver({"token": Identity(
            actor="consumer", environment="test",
            authorities=frozenset({"audit.observation.submit", "audit.observation.read"}))}))
    answers = []
    with TestClient(app, raise_server_exceptions=False) as client:
        for number, (operation, arguments) in enumerate(json.load(sys.stdin)):
            answer = client.post("/api/invoke/v1", headers={
                "Authorization": "Bearer token", "X-Vuoro-Client-Protocol": "1"}, json={
                "schema_version": "invocation/v1", "request_id": f"call-{number}", "operation": operation,
                "arguments": arguments, "catalog_revision": registry.revision,
                "idempotency_key": f"key-{number}" if operation.endswith(".submit") else None})
            body = answer.json()
            answers.append({"status": answer.status_code, "result": body.get("result"),
                            "error": (body.get("error") or {}).get("code")})
    json.dump({"auditctl": auditctl.__version__, "revision": registry.revision, "answers": answers}, sys.stdout)


if __name__ == "__main__":
    main()
