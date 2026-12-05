"""Owner-side, offline replay of a proven deletion-only recovery delta.

The caller must independently establish the required generation, source lineage,
and evidence digest, and bind the restored DB/object pair to that lineage.
This module neither chooses a recovery point nor authorizes service startup.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
import re

from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from .ids import canonical_json, request_digest
from .recovery import RecoveryRefused
from .migrations import MIGRATIONS

FORMAT = "workspace-deletion-replay/v1"
# Closed schema-1 inventory. A schema change requires an explicit review.
TABLES = (
    "artifact", "artifact_version", "audit_event", "extraction",
    "idempotency_ledger", "knowledge_item", "knowledge_revision",
    "origin_map", "outbox", "proposal", "reconcile_orphan", "relation",
    "schema_migration", "schema_version", "workspace", "workspace_event",
    "workspace_member", "workspace_seq",
)
ENTITIES = {"item": ("knowledge_item", "item_id"), "artifact": ("artifact", "artifact_id")}
RECORDS = ("workspace_event", "outbox", "audit_event", "idempotency_ledger")


def _qualified(schema, table):
    return sql.Identifier(schema, table)


def _start(conn, generation, lineage):
    if not generation or not lineage or not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise RecoveryRefused("generation, lineage and idle autocommit connection required")


def _setup(cur, schema, *, writable):
    mode = "SERIALIZABLE" if writable else "REPEATABLE READ, READ ONLY"
    cur.execute("SET TRANSACTION ISOLATION LEVEL " + mode)
    cur.execute("SET LOCAL TIME ZONE 'UTC'")
    cur.execute("SET LOCAL lock_timeout = '5s'")
    cur.execute("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = %s ORDER BY tablename", (schema,))
    if tuple(r[0] for r in cur.fetchall()) != TABLES:
        raise RecoveryRefused("unsupported Workspace table inventory")
    if writable:
        cur.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(
            sql.SQL(", ").join(_qualified(schema, name) for name in TABLES)))
    cur.execute(sql.SQL("SELECT version FROM {}").format(_qualified(schema, "schema_version")))
    if cur.fetchall() != [(1,)]:
        raise RecoveryRefused("unsupported Workspace schema version")
    cur.execute(sql.SQL("SELECT version, name, sha256 FROM {} ORDER BY version").format(_qualified(schema, "schema_migration")))
    if cur.fetchall() != [(m.version, m.name, m.sha256) for m in MIGRATIONS]:
        raise RecoveryRefused("unsupported Workspace migration ledger")


def _fingerprints(cur, schema):
    result = {}
    for name in TABLES:
        cur.execute(sql.SQL(
            'SELECT to_jsonb(t)::text FROM {} t ORDER BY to_jsonb(t)::text COLLATE "C"'
        ).format(_qualified(schema, name)))
        digest = hashlib.sha256()
        count = 0
        for (row,) in cur:
            # JSON text cannot contain literal newlines; delimiting rows prevents
            # ambiguity and preserves duplicate rows in the fingerprint.
            digest.update(row.encode("utf-8") + b"\n")
            count += 1
        result[name] = {"rows": count, "sha256": digest.hexdigest()}
    return result


def _rows(cur, query, schema, names):
    cur.execute(sql.SQL(query).format(*(_qualified(schema, name) for name in names)))
    return [r[0] for r in cur.fetchall()]


def _deletion_records(cur, schema):
    """Establish that the authoritative snapshot itself obeys deletion invariants."""
    cur.execute(sql.SQL(
        "SELECT w.workspace_id, s.last_seq, count(e.seq), min(e.seq), max(e.seq), w.deleted_at "
        "FROM {} w LEFT JOIN {} s USING (workspace_id) LEFT JOIN {} e USING (workspace_id) "
        "GROUP BY w.workspace_id, s.last_seq, w.deleted_at"
    ).format(*(_qualified(schema, n) for n in ("workspace", "workspace_seq", "workspace_event"))))
    for ws, seq, count, minimum, maximum, deleted in cur.fetchall():
        if deleted is not None or seq is None or seq != count or (seq and (minimum, maximum) != (1, seq)):
            raise RecoveryRefused("unsupported workspace tombstone or incomplete event history")
    actual = {}
    for kind, (table, column) in ENTITIES.items():
        cur.execute(sql.SQL(
            "SELECT workspace_id, {}, deleted_at, deleted_by FROM {} "
            "WHERE deleted_at IS NOT NULL OR deleted_by IS NOT NULL"
        ).format(sql.Identifier(column), _qualified(schema, table)))
        for ws, entity, at, actor in cur.fetchall():
            if at is None or not actor:
                raise RecoveryRefused("incomplete entity tombstone")
            actual[(ws, kind, entity)] = (at, actor)
    events = _rows(cur, "SELECT to_jsonb(e) FROM {} e WHERE tombstone OR kind IN ('item.deleted','artifact.deleted') ORDER BY workspace_id, seq", schema, ("workspace_event",))
    outbox = _rows(cur, "SELECT to_jsonb(o) FROM {} o JOIN {} e USING (workspace_id, seq) WHERE e.tombstone ORDER BY o.workspace_id, o.seq, o.outbox_id", schema, ("outbox", "workspace_event"))
    audit = _rows(cur, "SELECT to_jsonb(a) FROM {} a WHERE a.action IN ('item.deleted','artifact.deleted') ORDER BY a.audit_id", schema, ("audit_event",))
    ledger = _rows(cur, "SELECT to_jsonb(l) FROM {} l WHERE operation = 'delete' ORDER BY workspace_id, principal_id, idempotency_key", schema, ("idempotency_ledger",))
    seen = {}
    for event in events:
        key = (event["workspace_id"], event["entity_kind"], event["entity_id"])
        kind = event["entity_kind"]
        try:
            at = datetime.fromisoformat(event["payload"]["deleted_at"])
        except (ValueError, KeyError, TypeError) as exc:
            raise RecoveryRefused("invalid deletion event timestamp") from exc
        if (kind not in ENTITIES or event["kind"] != f"{kind}.deleted" or not event["tombstone"]
                or event["version_id"] is not None or key in seen
                or actual.get(key) != (at, event["actor_id"])):
            raise RecoveryRefused("deletion event and entity tombstone disagree")
        seen[key] = event
    if set(seen) != set(actual):
        raise RecoveryRefused("entity tombstones and deletion events differ")
    outboxes = {}
    for row in outbox:
        key = (row["workspace_id"], row["seq"])
        if key in outboxes:
            raise RecoveryRefused("duplicate deletion outbox")
        outboxes[key] = row
    audits = {}
    for row in audit:
        key = (row["workspace_id"], row["target_kind"], row["target_id"])
        if key in audits:
            raise RecoveryRefused("duplicate deletion audit")
        audits[key] = row
    if len(outboxes) != len(events) or len(audits) != len(events):
        raise RecoveryRefused("incomplete deletion outbox or audit")
    for key, event in seen.items():
        o = outboxes.get((event["workspace_id"], event["seq"]), {})
        a = audits.get(key, {})
        envelope = {k: event[k] for k in ("workspace_id", "seq", "kind", "entity_kind", "entity_id",
                    "version_id", "tombstone", "actor_id", "payload")}
        if (o.get("topic") != f"knowledge.{event['kind']}" or o.get("payload") != envelope
                or a.get("action") != event["kind"] or a.get("actor_id") != event["actor_id"]
                or a.get("outcome") != "ok" or a.get("detail") != event["payload"]):
            raise RecoveryRefused("deletion event disagrees with audit or outbox")
    ledger_seen = set()
    for row in ledger:
        try:
            result = row["result"]
            key = (row["workspace_id"], result["kind"], result["id"])
            event = seen[key]
            if (key in ledger_seen or row["principal_id"] != event["actor_id"]
                    or row["request_digest"] != request_digest("delete", {"kind": key[1], "id": key[2]})
                    or result["deleted_at"] != event["payload"]["deleted_at"]):
                raise RecoveryRefused("deletion idempotency record disagrees with event")
            ledger_seen.add(key)
        except (KeyError, TypeError) as exc:
            raise RecoveryRefused("invalid deletion idempotency record") from exc
    return dict(zip(RECORDS, (events, outbox, audit, ledger)))


def _capture(cur, schema, generation, lineage):
    fingerprints = _fingerprints(cur, schema)
    cur.execute(sql.SQL("SELECT workspace_id, last_seq FROM {} ORDER BY workspace_id").format(_qualified(schema, "workspace_seq")))
    watermarks = cur.fetchall()
    records = _deletion_records(cur, schema)
    return {"format": FORMAT, "generation": generation, "lineage": lineage,
            "fingerprints": fingerprints, "watermarks": watermarks,
            "records": records}


def capture_replay_evidence(conn, *, schema, generation, lineage) -> bytes:
    """Capture a single authoritative snapshot; only delete metadata leaves it."""
    _start(conn, generation, lineage)
    with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        _setup(cur, schema, writable=False)
        return canonical_json(_capture(cur, schema, generation, lineage)).encode("utf-8")


def _trusted(proof, digest, generation, lineage):
    if not isinstance(proof, bytes) or not proof or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RecoveryRefused("missing or invalid independent recovery evidence")
    if not hmac.compare_digest(hashlib.sha256(proof).hexdigest(), digest):
        raise RecoveryRefused("recovery evidence digest mismatch")
    try:
        data = json.loads(proof)
    except (ValueError, UnicodeError) as exc:
        raise RecoveryRefused("invalid recovery evidence") from exc
    if not isinstance(data, dict) or (data.get("format"), data.get("generation"), data.get("lineage")) != (FORMAT, generation, lineage):
        raise RecoveryRefused("recovery evidence format, generation or lineage mismatch")
    if (not isinstance(data.get("watermarks"), list)
            or not isinstance(data.get("fingerprints"), dict)
            or not isinstance(data.get("records"), dict)
            or set(data["fingerprints"]) != set(TABLES)
            or set(data["records"]) != set(RECORDS)):
        raise RecoveryRefused("incomplete recovery evidence")
    return data


def _insert(cur, schema, table, row):
    # The record type fixes the schema and field types. The input is already
    # authenticated against independently selected evidence bytes.
    target = _qualified(schema, table)
    cur.execute(sql.SQL("INSERT INTO {} SELECT * FROM jsonb_populate_record(NULL::{}, %s)").format(target, target),
                (Jsonb(row),))


def _existing(cur, schema, table, keys, row):
    pred = sql.SQL(" AND ").join(sql.SQL("{} = %s").format(sql.Identifier(key)) for key in keys)
    cur.execute(sql.SQL("SELECT to_jsonb(t) FROM {} t WHERE {}").format(_qualified(schema, table), pred),
                tuple(row[key] for key in keys))
    return cur.fetchone()


def _insert_missing(cur, schema, table, keys, rows):
    for row in rows:
        existing = _existing(cur, schema, table, keys, row)
        if existing is None:
            _insert(cur, schema, table, row)
        elif existing[0] != row:
            raise RecoveryRefused(f"existing {table} record differs from evidence")


def reconcile_deletion_recovery(conn, *, schema, evidence, trusted_sha256,
                                required_generation, required_lineage, _before_commit=None) -> int:
    """Apply only absent proven deletion events, preserving their original IDs.

    A final exact fingerprint of every schema-1 table must equal the trusted
    snapshot. Any other lost change, divergent record, or incomplete replay
    rolls back the entire transaction. Return number of newly applied events.
    """
    _start(conn, required_generation, required_lineage)
    data = _trusted(evidence, trusted_sha256, required_generation, required_lineage)
    records = data["records"]
    applied = 0
    with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        _setup(cur, schema, writable=True)
        if _fingerprints(cur, schema) == data["fingerprints"]:
            if _deletion_records(cur, schema) != records:
                raise RecoveryRefused("deletion records differ from evidence")
            if _before_commit is not None:
                _before_commit(cur)
            return 0
        for event in records["workspace_event"]:
            existing = _existing(cur, schema, "workspace_event", ("workspace_id", "seq"), event)
            if existing is not None:
                if existing[0] != event:
                    raise RecoveryRefused("existing deletion event differs from evidence")
                continue
            kind = event["entity_kind"]
            if kind not in ENTITIES or event["kind"] != f"{kind}.deleted" or event["tombstone"] is not True:
                raise RecoveryRefused("unsupported tombstone event")
            table, column = ENTITIES[kind]
            ws, seq = event["workspace_id"], event["seq"]
            cur.execute(sql.SQL("UPDATE {} SET last_seq = %s WHERE workspace_id = %s AND last_seq = %s").format(_qualified(schema, "workspace_seq")),
                        (seq, ws, seq - 1))
            if cur.rowcount != 1:
                raise RecoveryRefused("deletion is not the next contiguous Workspace event")
            cur.execute(sql.SQL("UPDATE {} SET deleted_at = %s, deleted_by = %s WHERE workspace_id = %s AND {} = %s AND deleted_at IS NULL").format(
                _qualified(schema, table), sql.Identifier(column)),
                (event["payload"]["deleted_at"], event["actor_id"], ws, event["entity_id"]))
            if cur.rowcount != 1:
                raise RecoveryRefused("deletion target is absent or already divergent")
            _insert(cur, schema, "workspace_event", event)
            applied += 1
        _insert_missing(cur, schema, "outbox", ("outbox_id",), records["outbox"])
        _insert_missing(cur, schema, "audit_event", ("audit_id",), records["audit_event"])
        _insert_missing(cur, schema, "idempotency_ledger",
                        ("workspace_id", "principal_id", "operation", "idempotency_key"), records["idempotency_ledger"])
        if _fingerprints(cur, schema) != data["fingerprints"]:
            raise RecoveryRefused("candidate has differences outside the proven deletion-only delta")
        if _deletion_records(cur, schema) != records:
            raise RecoveryRefused("deletion records differ from evidence")
        if _before_commit is not None:
            _before_commit(cur)
    return applied
