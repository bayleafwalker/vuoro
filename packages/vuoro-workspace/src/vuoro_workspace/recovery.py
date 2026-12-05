"""Offline deletion-proof comparison; not a runtime admission or replay mechanism.

The trusted digest and generation MUST come from independent recovery control
state, not from the candidate database or a manifest shipped with its dump.
Only run against isolated, quiescent restored databases.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re

from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from .ids import canonical_json, normalize


class RecoveryRefused(RuntimeError):
    """The available evidence does not establish deletion reconciliation."""


def capture_deletion_proof(conn, *, schema: str, generation: str) -> bytes:
    """Capture complete deletion metadata and workspace watermarks in one snapshot."""
    if not generation or not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise RecoveryRefused("generation and idle autocommit connection required")
    with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cur.execute("SET LOCAL TIME ZONE 'UTC'")
        cur.execute(sql.SQL("SELECT workspace_id, last_seq FROM {}.workspace_seq ORDER BY workspace_id").format(sql.Identifier(schema)))
        watermarks = cur.fetchall()
        deletions = []
        for table, column, kind in (
            ("workspace", "workspace_id", "workspace"),
            ("knowledge_item", "item_id", "item"),
            ("artifact", "artifact_id", "artifact"),
        ):
            cur.execute(sql.SQL(
                "SELECT workspace_id, {}, deleted_at, deleted_by FROM {}.{} "
                "WHERE deleted_at IS NOT NULL ORDER BY workspace_id, {}"
            ).format(sql.Identifier(column), sql.Identifier(schema), sql.Identifier(table), sql.Identifier(column)))
            deletions.extend([kind, *row] for row in cur.fetchall())
    return canonical_json(normalize({
        "format": "workspace-deletion-proof/v1",
        "generation": generation,
        "watermarks": watermarks,
        "deletions": deletions,
    })).encode("utf-8")


def verify_deletion_proof(conn, *, schema: str, proof: bytes,
                          trusted_sha256: str, required_generation: str) -> None:
    """Refuse unless the isolated candidate exactly matches trusted deletion state.

    Deliberately conservative: a different watermark requires another recovery
    procedure, even if deletion rows happen to match. This never grants serving
    authority, and does not verify object bytes, lineage or other recovery gates.
    """
    if not isinstance(proof, bytes) or not proof or not required_generation:
        raise RecoveryRefused("missing deletion evidence")
    if not isinstance(trusted_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256) or not hmac.compare_digest(hashlib.sha256(proof).hexdigest(), trusted_sha256):
        raise RecoveryRefused("deletion proof digest mismatch")
    try:
        manifest = json.loads(proof)
    except (ValueError, UnicodeError) as exc:
        raise RecoveryRefused("invalid deletion proof") from exc
    if not isinstance(manifest, dict) or manifest.get("generation") != required_generation:
        raise RecoveryRefused("deletion proof generation mismatch")
    actual = capture_deletion_proof(conn, schema=schema, generation=required_generation)
    if not hmac.compare_digest(actual, proof):
        raise RecoveryRefused("candidate deletion state or watermark differs from trusted proof")
