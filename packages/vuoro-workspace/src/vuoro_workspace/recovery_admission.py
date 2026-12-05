"""Offline DB/object pair admission checks (not a service-startup authority).

A controller must obtain the binding from independent recovery control state,
not from the candidate itself. The controller must keep the candidate isolated
until every recovery gate has passed. No production objects are modified.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re

from psycopg import sql

from .ids import canonical_json
from .recovery import RecoveryRefused
from .recovery_replay import reconcile_deletion_recovery


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def object_tree_sha256(root: Path) -> str:
    """Hash exact regular-file names and bytes; refuse aliases or special files."""
    if not root.is_dir() or root.is_symlink():
        raise RecoveryRefused("object tree unavailable")
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise RecoveryRefused("unexpected object tree entry")
        if path.is_file():
            rows.append([path.relative_to(root).as_posix(), path.stat().st_size, file_sha256(path)])
    return hashlib.sha256(canonical_json(rows).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RecoveryBinding:
    """Trusted controller record for one exact candidate and required proof.

    The controller must select the latest authoritative evidence, independently
    verify the immutable evidence version and its actual retention deadline,
    and prohibit selecting candidates after candidate_not_after.
    """

    lineage: str
    candidate_generation: str
    required_generation: str
    dump_sha256: str
    objects_sha256: str
    evidence_sha256: str
    candidate_not_after: datetime
    proof_retain_until: datetime

    def verify(self, *, dump: Path, objects: Path, evidence: bytes, now: datetime) -> None:
        if any(not x for x in (self.lineage, self.candidate_generation, self.required_generation)):
            raise RecoveryRefused("missing recovery generation or lineage")
        for digest in (self.dump_sha256, self.objects_sha256, self.evidence_sha256):
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise RecoveryRefused("invalid recovery binding digest")
        if any(t.tzinfo is None for t in (now, self.candidate_not_after, self.proof_retain_until)):
            raise RecoveryRefused("recovery retention requires timezone-aware deadlines")
        if not now < self.candidate_not_after <= self.proof_retain_until:
            raise RecoveryRefused("candidate expired or proof retention is insufficient")
        if not evidence or hashlib.sha256(evidence).hexdigest() != self.evidence_sha256:
            raise RecoveryRefused("independent evidence mismatch")
        if file_sha256(dump) != self.dump_sha256 or object_tree_sha256(objects) != self.objects_sha256:
            raise RecoveryRefused("candidate native database or object generation mismatch")


def _verify_live_object_bytes(cur, *, schema: str, objects: Path) -> int:
    """Verify every nondeleted ready version against owner-recorded size/hash.

    Deleted object bytes may remain retained or may already be purged; neither
    state makes them visible. Retention policy itself is a separate owner gate.
    """
    checked = 0
    cur.execute(sql.SQL(
        "SELECT v.object_key, v.size_bytes, v.sha256 FROM {} v JOIN {} a "
        "ON v.workspace_id = a.workspace_id AND v.artifact_id = a.artifact_id "
        "JOIN {} w ON w.workspace_id = a.workspace_id "
        "WHERE v.processing_state = 'ready' AND a.deleted_at IS NULL AND w.deleted_at IS NULL"
    ).format(sql.Identifier(schema, "artifact_version"), sql.Identifier(schema, "artifact"), sql.Identifier(schema, "workspace")))
    for key, size, digest in cur.fetchall():
        path = objects / key
        if path.resolve().is_relative_to(objects.resolve()) is False or not path.is_file() or path.is_symlink():
            raise RecoveryRefused("live artifact object missing or not a regular file")
        if path.stat().st_size != size or file_sha256(path) != digest:
            raise RecoveryRefused("live artifact object integrity mismatch")
        checked += 1
    return checked


def reconcile_bound_candidate(conn, *, schema: str, dump: Path, objects: Path,
                              evidence: bytes, binding: RecoveryBinding,
                              now: datetime | None = None) -> dict:
    """Verify bound inputs, reconcile isolated restored DB, check live bytes.

    The caller must attest that conn is an independent restore of exactly dump
    and that the tree and DB remain quiescent. A failure never admits serving.
    """
    def verify_binding():
        binding.verify(dump=dump, objects=objects, evidence=evidence,
                       now=now or datetime.now(timezone.utc))

    verify_binding()
    checked = 0

    def before_commit(cur):
        nonlocal checked
        checked = _verify_live_object_bytes(cur, schema=schema, objects=objects)
        verify_binding()  # close the gate while the candidate transaction is held
    applied = reconcile_deletion_recovery(
        conn, schema=schema, evidence=evidence,
        trusted_sha256=binding.evidence_sha256,
        required_generation=binding.required_generation,
        required_lineage=binding.lineage, _before_commit=before_commit,
    )
    return {"candidate_generation": binding.candidate_generation,
            "required_generation": binding.required_generation,
            "deletions_applied": applied,
            "live_objects_verified": checked}
