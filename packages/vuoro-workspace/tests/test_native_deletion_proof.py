"""Native restore deletion-proof comparison, not field qualification.

Requires the repository disposable PostgreSQL fixture, never an external DSN.
"""
from dataclasses import replace
from datetime import timedelta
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
from vuoro_workspace.recovery_replay import capture_replay_evidence, reconcile_deletion_recovery
from vuoro_workspace.recovery_admission import RecoveryBinding, file_sha256, object_tree_sha256, reconcile_bound_candidate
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
    live_art, _ = upload(e, "contrib", data=b"synthetic control object", media="text/plain", name="control object.txt")
    e.store.artifact_review(e.p["reviewer"], e.ws, live_art["version_id"], "approve")
    reader = e.p["reader"]
    before = e.store.changes_since(reader, e.ws)["cursor"]
    roots = {}
    pairs = {}
    for generation in ("pre", "post"):
        if generation == "post":
            e.store.delete(e.admin, e.ws, "item", item["item_id"], idempotency_key="delete-item-witness")
            e.store.delete(e.admin, e.ws, "artifact", artifact["artifact_id"], idempotency_key="delete-artifact-witness")
        dump = e.tmp / f"{generation}.dump"
        objects = e.tmp / f"{generation}-objects"
        subprocess.run([str(pg_bin / "pg_dump"), "--dbname", e.dsn, "--schema", e.schema, "--format=custom", "--file", str(dump)], check=True)
        shutil.copytree(e.objects.root, objects)
        roots[generation] = (dump, objects)
        pairs[generation] = (file_sha256(dump), object_tree_sha256(objects))

    proof = capture_deletion_proof(e.store.conn, schema=e.schema, generation="post")
    digest = hashlib.sha256(proof).hexdigest()

    replay = capture_replay_evidence(e.store.conn, schema=e.schema, generation="post", lineage="disposable-native-lineage")
    replay_digest = hashlib.sha256(replay).hexdigest()
    independent = e.tmp / "independent-proof"
    independent.mkdir()
    retained = independent / replay_digest
    retained.write_bytes(replay)
    # The control receipt is established before selecting the candidate.
    # Re-read the evidence from the independent holder, not the source DB.
    replay = retained.read_bytes()

    for generation, (dump, objects) in roots.items():
        db = "reconcile_" + uuid4().hex
        pg_conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        dsn = make_conninfo(e.dsn, dbname=db)
        try:
            subprocess.run([str(pg_bin / "pg_restore"), "--dbname", dsn, "--exit-on-error", str(dump)], check=True)
            with psycopg.connect(dsn, autocommit=True) as candidate:
                binding = RecoveryBinding(
                    lineage="disposable-native-lineage", candidate_generation=generation,
                    required_generation="post", dump_sha256=pairs[generation][0],
                    objects_sha256=pairs[generation][1], evidence_sha256=replay_digest,
                    candidate_not_after=e.clock.now + timedelta(days=14),
                    proof_retain_until=e.clock.now + timedelta(days=15),
                )

                def admit(b=binding, now=e.clock.now):
                    return reconcile_bound_candidate(candidate, schema=e.schema, dump=dump,
                        objects=objects, evidence=replay, binding=b, now=now)

                with pytest.raises(RecoveryRefused, match="expired"):
                    admit(now=binding.candidate_not_after)
                with pytest.raises(RecoveryRefused, match="retention"):
                    admit(replace(binding, proof_retain_until=e.clock.now + timedelta(days=1)))
                with pytest.raises(RecoveryRefused, match="generation mismatch"):
                    admit(replace(binding, dump_sha256="0" * 64))
                control_path = objects / live_art["object_key"]
                control_path.write_bytes(b"wrong bytes")
                with pytest.raises(RecoveryRefused, match="generation mismatch"):
                    admit()
                control_path.write_bytes(b"synthetic control object")
                def verify(data=proof, sha=digest, required="post"):
                    verify_deletion_proof(candidate, schema=e.schema, proof=data, trusted_sha256=sha, required_generation=required)
                for data, sha, required in [(b"", digest, "post"), (proof[:-1], digest, "post"), (proof, digest, "pre"), (proof, "", "post")]:
                    with pytest.raises(RecoveryRefused):
                        verify(data, sha, required)
                if generation == "pre":
                    with pytest.raises(RecoveryRefused, match="candidate deletion state"):
                        verify()
                def reconcile(data=replay, sha=replay_digest, required="post", lineage="disposable-native-lineage"):
                    return reconcile_deletion_recovery(candidate, schema=e.schema, evidence=data,
                        trusted_sha256=sha, required_generation=required, required_lineage=lineage)
                for data, sha, required, lineage in [
                    (b"", replay_digest, "post", "disposable-native-lineage"),
                    (replay[:-1], replay_digest, "post", "disposable-native-lineage"),
                    (replay, replay_digest, "pre", "disposable-native-lineage"),
                    (replay, replay_digest, "post", "wrong-lineage"),
                ]:
                    with pytest.raises(RecoveryRefused):
                        reconcile(data, sha, required, lineage)
                if generation == "pre":
                    # Introduce an unrelated difference that should cause the
                    # attempted deletion delta to roll back atomically.
                    candidate.execute(sql.SQL("UPDATE {}.workspace SET name = 'divergent'").format(sql.Identifier(e.schema)))
                    with pytest.raises(RecoveryRefused, match="differences outside"):
                        reconcile()
                    assert candidate.execute(sql.SQL("SELECT deleted_at FROM {}.knowledge_item WHERE item_id = %s").format(sql.Identifier(e.schema)), (item["item_id"],)).fetchone() == (None,)
                    candidate.execute(sql.SQL("UPDATE {}.workspace SET name = 'Research'").format(sql.Identifier(e.schema)))
                    result = admit()
                    assert result["deletions_applied"] == 2
                else:
                    result = admit()
                    assert result["deletions_applied"] == 0
                assert result["live_objects_verified"] == 1
                assert admit()["deletions_applied"] == 0  # idempotent retry
                verify()
            restored = WorkspaceStore(psycopg.connect(dsn, autocommit=True), FsObjectStore(objects), schema=e.schema, clock=e.clock)
            try:
                assert restored.read(reader, e.ws, keep["item_id"])["body_md"] == "nondeleted control"
                if generation in ("pre", "post"):
                    assert codes(lambda: restored.read(reader, e.ws, item["item_id"])) == "not-found"
                    assert codes(lambda: restored.download(reader, e.ws, artifact["artifact_id"], artifact["version_id"])) == "not-found"
                    assert codes(lambda: restored.read(reader, e.ws, item["item_id"], item["revision_id"])) == "not-found"
                    for scope in ("approved", "working", "history"):
                        assert restored.search(e.admin, e.ws, "deletion witness", scope=scope)["total"] == 0
                    assert restored.delete(e.admin, e.ws, "item", item["item_id"], idempotency_key="delete-item-witness")["id"] == item["item_id"]
                    feed = restored.changes_since(reader, e.ws, before)
                    assert [(c["entity_kind"], c["entity_id"]) for c in feed["changes"] if c["tombstone"]] == [("item", item["item_id"]), ("artifact", artifact["artifact_id"])]
                    assert (objects / artifact["object_key"]).read_bytes() == b"synthetic retained object\n"
                    assert restored.download(reader, e.ws, live_art["artifact_id"])["data"] == b"synthetic control object"
                    print(f"{generation}: both tombstones retained, unrelated item/object readable, exact feed and idempotency replay preserved.")
            finally:
                restored.close()
        finally:
            pg_conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))


def test_replay_refuses_inconsistent_authority_and_intervening_owner_event(env):
    e = env
    item = publish_item(e, "deletion witness", "deletion witness")
    initial = capture_replay_evidence(e.store.conn, schema=e.schema, generation="initial", lineage="test-lineage")
    # Capture a native candidate before an ordinary owner event.
    native = e.tmp / "intervening.dump"
    pg_bin = Path(os.environ["VUORO_WORKSPACE_TEST_PG_BIN"])
    subprocess.run([str(pg_bin / "pg_dump"), "--dbname", e.dsn, "--schema", e.schema,
                    "--format=custom", "--file", str(native)], check=True)
    e.store.item_create(e.p["contrib"], e.ws, "later ordinary item", "later ordinary item")
    e.store.delete(e.admin, e.ws, "item", item["item_id"], idempotency_key="later-owner-delete")
    later = capture_replay_evidence(e.store.conn, schema=e.schema, generation="later", lineage="test-lineage")
    db = "reconcile_" + uuid4().hex
    e.store.conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
    try:
        dsn = make_conninfo(e.dsn, dbname=db)
        subprocess.run([str(pg_bin / "pg_restore"), "--dbname", dsn, "--exit-on-error", str(native)], check=True)
        with psycopg.connect(dsn, autocommit=True) as candidate:
            with pytest.raises(RecoveryRefused, match="next contiguous"):
                reconcile_deletion_recovery(candidate, schema=e.schema, evidence=later,
                    trusted_sha256=hashlib.sha256(later).hexdigest(),
                    required_generation="later", required_lineage="test-lineage")
            assert capture_replay_evidence(candidate, schema=e.schema, generation="initial", lineage="test-lineage") == initial
    finally:
        e.store.conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))
    # A corrupted source is not acceptable even if it is self-consistent at the
    # ordinary full-table fingerprint layer.
    e.store.conn.execute(sql.SQL("UPDATE {}.knowledge_item SET deleted_at = NULL, deleted_by = NULL WHERE item_id = %s").format(sql.Identifier(e.schema)), (item["item_id"],))
    with pytest.raises(RecoveryRefused, match="tombstone disagree"):
        capture_replay_evidence(e.store.conn, schema=e.schema, generation="corrupt", lineage="test-lineage")
