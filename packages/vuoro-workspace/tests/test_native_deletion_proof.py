"""Native restore deletion-proof comparison, not field qualification.

Requires the repository disposable PostgreSQL fixture, never an external DSN.
"""
import hashlib
import os
import pytest
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from vuoro_workspace import FsObjectStore, WorkspaceStore
from vuoro_workspace.recovery import capture_deletion_proof, verify_deletion_proof, RecoveryRefused
from workspace_fixtures import clock, env, pg_conn, pg_dsn, schema
from test_workspace_failure_scenarios import publish_item, upload, codes

pytestmark = pytest.mark.skipif(bool(os.environ.get("VUORO_WORKSPACE_TEST_DSN")),
                                reason="native restore requires the local disposable cluster")


def test_native_pre_post_delete_proof(env, pg_conn):
    e = env
    pg_bin = Path(os.environ["VUORO_WORKSPACE_TEST_PG_BIN"])
    assert not os.environ.get("VUORO_WORKSPACE_TEST_DSN"), "local disposable cluster required"
    item = publish_item(e, "synthetic deletion witness", "synthetic deletion witness")
    artifact, _ = upload(e, "contrib", data=b"synthetic retained object\n", media="text/plain", name="deletion witness.txt")
    e.store.artifact_review(e.p["reviewer"], e.ws, artifact["version_id"], "approve")
    keep = publish_item(e, "nondeleted control", "nondeleted control")
    reader = e.p["reader"]
    before = e.store.changes_since(reader, e.ws)["cursor"]
    roots = {}
    for generation in ("pre", "post"):
        if generation == "post":
            e.store.delete(e.admin, e.ws, "item", item["item_id"])
            e.store.delete(e.admin, e.ws, "artifact", artifact["artifact_id"])
        dump = e.tmp / f"{generation}.dump"
        objects = e.tmp / f"{generation}-objects"
        subprocess.run([str(pg_bin / "pg_dump"), "--dbname", e.dsn, "--schema", e.schema, "--format=custom", "--file", str(dump)], check=True)
        shutil.copytree(e.objects.root, objects)
        roots[generation] = (dump, objects)

    proof = capture_deletion_proof(e.store.conn, schema=e.schema, generation="post")
    digest = hashlib.sha256(proof).hexdigest()

    for generation, (dump, objects) in roots.items():
        db = "reconcile_" + uuid4().hex
        pg_conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        dsn = make_conninfo(e.dsn, dbname=db)
        try:
            subprocess.run([str(pg_bin / "pg_restore"), "--dbname", dsn, "--exit-on-error", str(dump)], check=True)
            with psycopg.connect(dsn, autocommit=True) as candidate:
                def verify(data=proof, sha=digest, required="post"):
                    verify_deletion_proof(candidate, schema=e.schema, proof=data, trusted_sha256=sha, required_generation=required)
                for data, sha, required in [(b"", digest, "post"), (proof[:-1], digest, "post"), (proof, digest, "pre"), (proof, "", "post")]:
                    with pytest.raises(RecoveryRefused):
                        verify(data, sha, required)
                if generation == "pre":
                    with pytest.raises(RecoveryRefused, match="candidate deletion state"):
                        verify()
                    continue  # never open owner reads on a refused candidate
                verify()
            restored = WorkspaceStore(psycopg.connect(dsn, autocommit=True), FsObjectStore(objects), schema=e.schema, clock=e.clock)
            try:
                assert restored.read(reader, e.ws, keep["item_id"])["body_md"] == "nondeleted control"
                if generation == "post":
                    assert codes(lambda: restored.read(reader, e.ws, item["item_id"])) == "not-found"
                    assert codes(lambda: restored.download(reader, e.ws, artifact["artifact_id"], artifact["version_id"])) == "not-found"
                    assert restored.search(reader, e.ws, "deletion witness")["total"] == 0
                    feed = restored.changes_since(reader, e.ws, before)
                    assert [(c["entity_kind"], c["entity_id"]) for c in feed["changes"] if c["tombstone"]] == [("item", item["item_id"]), ("artifact", artifact["artifact_id"])]
                    assert (objects / artifact["object_key"]).read_bytes() == b"synthetic retained object\n"
                    print("POST: positive control readable; both tombstones and feed survive native restore; retained object inaccessible through owner API.")
            finally:
                restored.close()
        finally:
            pg_conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))
