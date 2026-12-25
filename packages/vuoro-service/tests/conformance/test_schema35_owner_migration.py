"""Released schema35 owner -> explicit schema38 migration -> composed next-work read.

Sprintctl 0.34.0 creates schema 35 with data, the composition's Sprintctl 0.36.0
migrates it through its own CLI, and the service composed from the pins reads
next-work as the runtime role. Schema 37 adds ``project_dep``: without SELECT on
it that read fails although the compatibility check passes. Disposable roles only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
import pytest

if os.environ.get("VUORO_SCHEMA35_PROOF") == "1":
    import psycopg
else:
    psycopg = pytest.importorskip("psycopg", reason="requires the PostgreSQL conformance extra")
from psycopg import sql

from vuoro_service.composition import create_composed_app
from .knowledge_fixture import provision_knowledge, validate_knowledge_urls
from .test_bound_proposal_http import assert_installed_composition

pytestmark = pytest.mark.essential_safety

NAMES = (
    "VUORO_SCHEMA35_MIGRATION_PG_URL", "VUORO_SCHEMA35_RUNTIME_PG_URL",
    "VUORO_SCHEMA35_AUDIT_MIGRATION_PG_URL", "VUORO_SCHEMA35_AUDIT_RUNTIME_PG_URL",
    "VUORO_SCHEMA35_KNOWLEDGE_MIGRATION_PG_URL", "VUORO_SCHEMA35_KNOWLEDGE_RUNTIME_PG_URL",
    "VUORO_SCHEMA35_OWNER_PYTHON", "VUORO_SCHEMA35_MANIFEST",
    "VUORO_SCHEMA35_WHEEL_DIR", "VUORO_SCHEMA35_ATTESTATION",
)

OLD_SEED = r"""
import json, os
from importlib.metadata import version
from sprintctl import pg, pg_migrations
assert version('sprintctl') == '0.34.0'
s = pg.get_connection(os.environ['MIGRATION_DSN']); s.repo_id = 'agentops'
assert pg_migrations.migrate_schema(s)['to_version'] == 35
sprint = pg.create_sprint(s, 'Preserved schema35', 'fixture', '2026-01-01', '2099-12-31', 'active')
track = pg.get_or_create_track(s, sprint, 'fixture')
first = pg.create_work_item(s, sprint, track, 'Pending row written by the old owner')
second = pg.create_work_item(s, sprint, track, 'Dependent row written by the old owner')
pg.add_dep(s, first, second)
s.conn.execute('''INSERT INTO maintenance_capability VALUES ('agentops', 'capability', 'envelope', repeat('a', 64),
    '{}', 'plan', 'operator', '2026-01-01Z', '2026-01-02Z', 'prepared', 1, 1, '2026-01-01Z', '2026-01-01Z')''')
s.conn.execute('''INSERT INTO maintenance_capability_receipt
    (repo_id, capability_id, request_id, action, outcome, to_state, result_revision, request_digest, actor, created_at)
    VALUES ('agentops', 'capability', '00000000-0000-4000-8000-000000000001', 'prepare', 'accepted', 'prepared', '1',
            repeat('b', 64), 'operator', '2026-01-01Z')''')
s.conn.commit(); s.conn.close()
print(json.dumps({'sprint_id': sprint, 'ready': first, 'waiting': second}))
"""


def _validate_urls(urls) -> None:
    endpoints, roles = set(), set()
    for index, url in enumerate(urls):
        parsed = urlsplit(url)
        assert parsed.scheme == "postgresql" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
        assert parsed.port and not parsed.fragment and parsed.username and parsed.password
        assert parsed.path.startswith("/lease_conformance_schema35")
        expected = {"options": ["-csearch_path=work,pg_catalog"]} if index < 2 else {}
        assert parse_qs(parsed.query, strict_parsing=bool(expected)) == expected
        normalized = psycopg.conninfo.conninfo_to_dict(url)
        assert (normalized["host"], normalized["dbname"], normalized["user"]) == (
            parsed.hostname, parsed.path[1:], parsed.username)
        endpoints.add((parsed.hostname, parsed.port, parsed.path))
        roles.add(parsed.username)
    assert len(endpoints) == 1 and len(roles) == 4


def test_published_35_to_38_migration_preserves_rows_and_serves_next_work(tmp_path):
    if not all(os.environ.get(name) for name in NAMES):
        if os.environ.get("VUORO_SCHEMA35_PROOF") == "1":
            pytest.fail("required schema35 owner fixture missing")
        pytest.skip("requires separately provisioned disposable schema35 owner fixture")
    (migration, runtime, audit_migration, audit_runtime, knowledge_migration,
     knowledge_runtime, old_python, manifest, wheels, attestation) = (os.environ[n] for n in NAMES)
    assert not any(name.startswith("PG") for name in os.environ), "ambient libpq configuration is forbidden"
    _validate_urls((migration, runtime, audit_migration, audit_runtime))
    validate_knowledge_urls(knowledge_migration, knowledge_runtime, "lease_conformance_schema35")
    assert_installed_composition()
    owner_cli = Path(sys.executable).parent / "sprintctl"
    runtime_role = urlsplit(runtime).username

    seeded = subprocess.run([old_python, "-I", "-c", OLD_SEED], capture_output=True, text=True,
                            env={**os.environ, "MIGRATION_DSN": migration})
    assert seeded.returncode == 0, seeded.stderr[-2000:]
    state = json.loads(seeded.stdout.strip().splitlines()[-1])

    def grant(privileges, tables):
        with psycopg.connect(migration) as conn:
            conn.execute(sql.SQL("GRANT {} ON {} TO {}").format(
                sql.SQL(privileges), sql.SQL(tables), sql.Identifier(runtime_role)))

    def tables():
        with psycopg.connect(migration) as conn:
            return {row[0] for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='work'")}

    def rows(names):
        with psycopg.connect(migration) as conn:
            return {name: sorted(
                (row[0] for row in conn.execute(sql.SQL("SELECT to_jsonb(t) FROM {} t").format(
                    sql.Identifier("work", name))).fetchall()),
                key=lambda value: json.dumps(value, sort_keys=True))
                for name in sorted(names)}

    def remote_schema(command, url):
        env = {k: v for k, v in os.environ.items() if not k.startswith("SPRINTCTL_")}
        return subprocess.run([str(owner_cli), "remote-schema", command, "--url", url, "--json"],
                              env=env, capture_output=True, text=True)

    # The grants a schema35 installation has, and no default privileges for new tables.
    grant("USAGE", "SCHEMA work")
    grant("SELECT, INSERT, UPDATE, DELETE", "ALL TABLES IN SCHEMA work")
    grant("USAGE, SELECT", "ALL SEQUENCES IN SCHEMA work")
    old_tables = tables()
    before = rows(old_tables - {"schema_version"})
    assert before["work_item"] and before["dep"] and before["sprint"]
    assert len(before["maintenance_capability_receipt"]) == 1

    from auditctl.central_schema import migrate as audit_migrate
    with psycopg.connect(audit_migration) as conn:
        audit_migrate(conn, schema="audit", migration_role=urlsplit(audit_migration).username,
                      runtime_role=urlsplit(audit_runtime).username)
    knowledge_env = provision_knowledge(knowledge_migration, knowledge_runtime, tmp_path / "objects")
    identity = tmp_path / "identities.json"
    identity.write_text(json.dumps({"schema_version": "vuoro-identities/v1", "identities": {
        "x" * 40: {"actor": "fixture-reader", "principal_id": "fixture:reader:0",
                   "environment": "schema35-fixture", "workspace_id": "schema35-fixture",
                   "authorities": ["work:read"], "repo_ids": ["agentops"]}}}))
    observers = tmp_path / "observers.json"
    observers.write_text(json.dumps({"schema_version": "vuoro-work-resource-observers/v1", "grants": []}))

    def factory():
        return create_composed_app(
            manifest_path=Path(manifest), wheel_dir=Path(wheels), identity_path=identity,
            project_bindings_path=Path(__file__).resolve().parents[2] / "composition/project-bindings.json",
            environ={"VUORO_ENVIRONMENT_NAME": "schema35-fixture",
                     "VUORO_ENVIRONMENT_CLASS": "development",
                     "VUORO_WORK_REPOSITORY_ID": "agentops", "VUORO_WORK_RUNTIME_DSN": runtime,
                     "VUORO_AUDIT_RUNTIME_DSN": audit_runtime, "VUORO_AUDIT_SCHEMA": "audit",
                     "VUORO_INSTALLED_COMPOSITION_PATH": attestation,
                     "VUORO_WORK_RESOURCE_OBSERVERS_FILE": str(observers), **knowledge_env})

    # Pinning the new owner comes before migrating: it runs on the old schema.
    checked = remote_schema("check", runtime)
    assert checked.returncode == 0 and json.loads(checked.stdout)["compatible"] is True, checked.stderr

    def operations(app):
        with TestClient(app) as client:
            catalog = client.get("/api/catalog/v1", headers={"X-Vuoro-Client-Protocol": "1"}).json()
        return {operation["name"] for operation in catalog["operations"]}

    project_operations = {f"work.project.dep.{verb}-v1" for verb in ("add", "list", "remove")}
    started_before = factory()
    pinned = operations(started_before)
    assert not pinned & project_operations

    migrated = remote_schema("migrate", migration)
    assert migrated.returncode == 0, migrated.stderr
    result = json.loads(migrated.stdout)
    assert (result["from_version"], result["to_version"], result["applied_versions"]) == (
        35, 38, [36, 37, 38])
    after = rows(old_tables - {"schema_version"})
    # Schema 38 adds this column and leaves it empty on earlier receipts.
    assert [receipt.pop("decided_at") for receipt in after["maintenance_capability_receipt"]] == [None]
    assert after == before
    new_tables = tables() - old_tables
    assert new_tables == {"project_dep"}

    def next_work(client):
        handshake = client.get("/api/meta/v1/handshake",
                               headers={"X-Vuoro-Client-Protocol": "1"}).json()
        assert handshake["compatibility"]["state"] == "compatible", handshake
        assert all(d["state"] == "compatible" for d in handshake["compatibility"]["domains"].values())
        return client.post("/api/invoke/v1", headers={
            "X-Vuoro-Client-Protocol": "1", "Authorization": "Bearer " + "x" * 40,
        }, json={"schema_version": "invocation/v1", "request_id": uuid.uuid4().hex,
                 "repo_id": "agentops", "catalog_revision": handshake["catalog_revision"],
                 "operation": "work.read.next-work", "arguments": {"sprint_id": state["sprint_id"]}})

    # Before the grant on the new table: compatible, yet the read fails.
    checked = remote_schema("check", runtime)
    assert checked.returncode == 0 and json.loads(checked.stdout)["compatible"] is True, checked.stderr
    with TestClient(factory(), raise_server_exceptions=False) as client:
        refused = next_work(client)
    assert refused.status_code >= 500, refused.text
    assert "project_dep" not in refused.text

    grant("SELECT, INSERT, UPDATE", "work.project_dep")
    # The operations of the new schema need a restart.
    assert operations(started_before) == pinned
    app = factory()
    assert operations(app) == pinned | project_operations
    # Nothing that a deployment has to switch on is served by default.
    assert not [route.path for route in app.routes
                if route.path.startswith(("/internal/budget-dispatch/", "/api/strict/"))]
    with TestClient(app) as client:
        served = next_work(client)
    assert served.status_code == 200, served.json()
    read = served.json()["result"]
    assert [row["id"] for row in read["ready_items"]] == [state["ready"]]
    assert read["graph_ready"] is True and read["dispatch_admissible"] == "unknown"
    final = rows(old_tables - {"schema_version"})
    assert [receipt.pop("decided_at") for receipt in final["maintenance_capability_receipt"]] == [None]
    assert final == before
