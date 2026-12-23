"""Declared context kinds, and what a record may be used for in new work.

A revision may carry one declaration saying what kind of statement it is, on
what basis, whose statement it is and when it lapses. The declaration is an
entry of the revision's ``sources``: it is immutable with the revision, is
reviewed with it, and travels through export and import unchanged.

Nothing here is guessed from text: a record without a valid declaration has
the kind ``unknown``. Nothing here is a permission either: authorization reads
membership and credentials only (``WorkspaceStore._authorize``), never a record.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from psycopg.types.json import Jsonb

from . import errors as E
from .errors import WorkspaceError
from .ids import is_ulid, normalize

if TYPE_CHECKING:
    from .store import Principal, WorkspaceStore

DECLARATION_TYPE = "vuoro-context/v1"
KINDS = ("preference", "standing_decision", "observation", "hypothesis", "lesson", "creative_canon")
UNKNOWN = "unknown"
BASES = ("stated", "inferred")
#: Kinds somebody has to have decided: an inference never qualifies.
STATED_ONLY = frozenset({"standing_decision", "creative_canon"})
STATES = ("current", "superseded", "expired", "deleted", "draft", "proposed", "unreviewed", "rejected", "withdrawn",
          "not-available")
#: A record in one of these states no longer supports what was built on it.
NO_LONGER_HOLDS = frozenset({"superseded", "expired", "deleted"})
DEPENDENCE_KINDS = ("derived_from", "cites", "supports")
MAX_IDS = 100
MAX_AFFECTED = 200
MAX_DEPTH = 5
MAX_CLAIMS = 10
DECLARATION_STATES = ("declared", "missing", "dropped", "conflicting", "invalid")
_RFC3339 = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)")

#: What a deletion leaves behind. A deletion hides a record at once; nothing
#: purges it, and no age limit is enforced.
RETENTION: tuple[dict[str, str], ...] = (
    {"record": "knowledge_item, artifact",
     "holds": "identifier, creator, creation and deletion time, who deleted it; an artifact also its name",
     "visible_to": "this operation: identifier and deletion time only",
     "kept_because": "a consumer must be able to tell deleted from never existed"},
    {"record": "knowledge_revision, proposal, relation, artifact_version, extraction, stored object",
     "holds": "the full content: titles, text, sources, rationale, review notes, extracted text and bytes",
     "visible_to": "no operation; database and object-store operators",
     "kept_because": "purge is a separate step that is not implemented; only the bytes of rejected or expired "
                     "artifact versions can go, when reconcile runs with delete_orphans"},
    {"record": "workspace_event, outbox",
     "holds": "identifiers, actor, time and the original payload, which can include a title or a review note",
     "visible_to": "the change feed: identifiers and time, with an empty payload, except that proposal events keep "
                   "the item and base revision identifiers; database operators: all of it",
     "kept_because": "consumers apply the tombstone, and deletion recovery compares the stored rows"},
    {"record": "audit_event",
     "holds": "who did what to which record and when, with the same detail as the event payload",
     "visible_to": "no operation; database operators",
     "kept_because": "accountability for the change and for the deletion, and deletion recovery"},
    {"record": "idempotency_ledger",
     "holds": "the results of earlier writes: identifiers, states and, for an artifact, checksum and size",
     "visible_to": "the same caller repeating the same request with the same key",
     "kept_because": "a retry must not repeat a write"},
    {"record": "exports and backups made before the deletion, and workspaces imported from them",
     "holds": "whatever the workspace held at that time",
     "visible_to": "whoever holds them",
     "kept_because": "the workspace cannot reach them; restore a backup only with deletion recovery"},
)


# ------------------------------------------------------------- declaration


def _string(value: Any, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and "\x00" not in value


def validate_declaration(value: Any) -> dict[str, Any]:
    """Return the canonical stored form, or raise ``ValueError`` with the reason."""
    if not isinstance(value, Mapping):
        raise ValueError("context must be an object")
    extra = set(value) - {"type", "kind", "basis", "authority", "expires_at"}
    if extra:
        raise ValueError(f"context has unknown fields {sorted(map(str, extra))}")
    if value.get("type", DECLARATION_TYPE) != DECLARATION_TYPE:
        raise ValueError(f"context type must be {DECLARATION_TYPE}")
    kind, basis = value.get("kind"), value.get("basis")
    if kind not in KINDS:
        raise ValueError(f"context kind must be one of {KINDS}")
    if basis not in BASES:
        raise ValueError(f"context basis must be one of {BASES}")
    if kind in STATED_ONLY and basis != "stated":
        raise ValueError(f"a {kind} must be stated by its authority; an inference cannot be one")
    out: dict[str, Any] = {"type": DECLARATION_TYPE, "kind": kind, "basis": basis}
    authority = value.get("authority")
    if authority is not None:
        if (not isinstance(authority, Mapping) or set(authority) - {"owner", "ref", "revision"}
                or not _string(authority.get("owner"), 200) or not _string(authority.get("ref"), 1000)
                or ("revision" in authority and not _string(authority["revision"], 200))):
            raise ValueError("context authority needs owner and ref, and optionally revision")
        out["authority"] = dict(authority)
    elif basis == "stated":
        raise ValueError("a stated record must name its original authority {owner, ref}")
    if "expires_at" in value:
        expires = value["expires_at"]
        if expires is not None:
            try:
                parsed = datetime.fromisoformat(expires) if _RFC3339.fullmatch(expires) else None
            except (TypeError, ValueError):
                parsed = None
            if parsed is None:
                raise ValueError("context expires_at must be an RFC 3339 time with an offset, or null for no expiry")
            expires = parsed.isoformat()
        out["expires_at"] = expires
    return out


def _declared(sources: Any) -> list[Any]:
    return [s for s in sources or [] if isinstance(s, Mapping) and s.get("type") == DECLARATION_TYPE]


def with_declaration(sources: Sequence[Any], context: Mapping[str, Any] | None) -> list[Any]:
    """The sources to store: at most one valid declaration, given either way."""
    found = _declared(sources)
    if len(found) + (context is not None) > 1:
        raise WorkspaceError(E.INVALID, "a revision carries at most one context declaration")
    try:
        if context is not None:
            return [*sources, validate_declaration(context)]
        return [validate_declaration(s) if s in found else s for s in sources]
    except ValueError as exc:
        raise WorkspaceError(E.INVALID, str(exc)) from None


def read_declaration(sources: Any) -> tuple[str, dict[str, Any]]:
    """``(declared | missing | invalid, declaration)``; anything but one valid entry is no declaration."""
    found = _declared(sources)
    if not found:
        return "missing", {}
    try:
        if len(found) > 1:
            raise ValueError("more than one declaration")
        return "declared", validate_declaration(found[0])
    except ValueError:
        return "invalid", {}


def refuse_kind_change(cur: Any, ws: str, item_id: str, sources: Any) -> None:
    """An item keeps the kind it was published with.

    Otherwise a reviewed preference could turn into a decision by revision,
    under the identity and citations it already has.
    """
    kind = read_declaration(sources)[1].get("kind")
    if kind is None:
        return
    earlier = {h["kind"] for h in _published_kinds(cur, ws, [item_id]).get(item_id, [])} - {kind}
    if earlier:
        raise WorkspaceError(E.STATE_CONFLICT,
                             f"this item was published as {sorted(earlier)[0]}; record the {kind} as a new item")


# ------------------------------------------------------- state of a version

# Only the declaration entries leave the database; other sources can be large.
# Strict mode, because the default unwraps nested arrays: this must find exactly
# what ``_declared`` finds, or a write could store what its check did not see.
_DECLARATIONS = """jsonb_path_query_array({0}.sources, 'strict $[*] ? (@.type == "vuoro-context/v1")', '{{}}', true)"""

_VERSIONS = f"""
SELECT 'item' AS record, i.item_id AS id, r.revision_id AS version_id, r.title, r.content_sha256,
       {_DECLARATIONS.format('r')} AS sources,
       r.state, r.state IN ('approved','superseded') AS published, r.created_at, i.deleted_at,
       i.approved_revision_id AS approved_id
FROM knowledge_revision r JOIN knowledge_item i ON i.item_id = r.item_id
WHERE r.workspace_id = %(ws)s AND r.revision_id = ANY(%(ids)s)
UNION ALL
SELECT 'artifact', a.artifact_id, v.version_id, a.name, v.sha256, '[]'::jsonb,
       CASE WHEN v.review_state = 'approved' AND a.approved_version_id <> v.version_id THEN 'superseded'
            ELSE v.review_state END,
       v.review_state = 'approved', v.created_at, a.deleted_at, a.approved_version_id
FROM artifact_version v JOIN artifact a ON a.artifact_id = v.artifact_id
WHERE v.workspace_id = %(ws)s AND v.version_id = ANY(%(ids)s) AND v.processing_state = 'ready'
"""

# Published versions that declare ``supersedes`` on another record, also when
# the superseding record was itself replaced or deleted since. One row per
# superseding record, pinned target and declaration, with its FIRST approval:
# restating the relation in a later edit starts nothing anew. A bundle can lack
# the approval time; the import time then stands in for it.
_SUPERSESSIONS = f"""
SELECT target_id, target_entity, target_created, record, id, sources, deleted,
       min(approved_at) AS approved_at, (array_agg(version_id ORDER BY approved_at, version_id))[1] AS version_id
FROM (
  SELECT rel.target_id, coalesce(tr.item_id, tv.artifact_id) AS target_entity,
         coalesce(tr.created_at, tv.created_at) AS target_created,
         CASE rel.source_kind WHEN 'revision' THEN 'item' ELSE 'artifact' END AS record,
         coalesce(sr.item_id, sv.artifact_id) AS id, rel.source_id AS version_id,
         coalesce({_DECLARATIONS.format('sr')}, '[]'::jsonb) AS sources,
         coalesce(si.deleted_at, sa.deleted_at) IS NOT NULL AS deleted,
         coalesce(sr.reviewed_at, sv.reviewed_at, w.created_at) AS approved_at
  FROM relation rel
  JOIN workspace w ON w.workspace_id = rel.workspace_id
  LEFT JOIN knowledge_revision tr ON rel.target_kind = 'revision' AND tr.revision_id = rel.target_id
  LEFT JOIN artifact_version tv ON rel.target_kind = 'artifact_version' AND tv.version_id = rel.target_id
  LEFT JOIN knowledge_revision sr ON rel.source_kind = 'revision' AND sr.revision_id = rel.source_id
       AND sr.state IN ('approved','superseded')
  LEFT JOIN knowledge_item si ON si.item_id = sr.item_id
  LEFT JOIN artifact_version sv ON rel.source_kind = 'artifact_version' AND sv.version_id = rel.source_id
       AND sv.review_state = 'approved'
  LEFT JOIN artifact sa ON sa.artifact_id = sv.artifact_id
  WHERE rel.workspace_id = %s AND rel.kind = 'supersedes'
    AND coalesce(tr.item_id, tv.artifact_id) = ANY(%s)
    AND coalesce(sr.item_id, sv.artifact_id) IS NOT NULL
    AND coalesce(sr.item_id, sv.artifact_id) <> coalesce(tr.item_id, tv.artifact_id)
) claims
GROUP BY target_id, target_entity, target_created, record, id, sources, deleted
ORDER BY deleted, approved_at, id, target_id, sources
"""


def _published_kinds(cur: Any, ws: str, item_ids: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    """Per item, its published revisions that declare a kind, oldest first."""
    cur.execute(f"SELECT r.item_id, r.created_at, r.revision_id, {_DECLARATIONS.format('r')} AS sources, "
                "coalesce(r.reviewed_at, w.created_at) AS approved_at "
                "FROM knowledge_revision r JOIN workspace w ON w.workspace_id = r.workspace_id "
                "WHERE r.workspace_id = %s AND r.item_id = ANY(%s) AND r.state IN ('approved','superseded') "
                "ORDER BY r.created_at, r.revision_id", (ws, list(set(item_ids))))
    out: dict[str, list[dict[str, Any]]] = {}
    for row in cur.fetchall():
        row["kind"] = read_declaration(row["sources"])[1].get("kind")
        if row["kind"]:
            out.setdefault(row["item_id"], []).append(row)
    return out


def _effective(sources: Any, history: Iterable[Mapping[str, Any]]) -> tuple[str, dict[str, Any]]:
    """The declaration that counts. Two published kinds on one item cancel each other.

    This release refuses such a change of kind, but an older one, or a bundle,
    can have stored it: a preference must not become a decision that way.
    """
    declaration, declared = read_declaration(sources)
    if declared and any(h["kind"] != declared["kind"] for h in history):
        return "conflicting", {}
    return declaration, declared


def _may_replace(new: Mapping[str, Any], old: Mapping[str, Any]) -> bool:
    """A declared record gives way only to its own kind, and a stated one not to an inference."""
    if not old:
        return True
    return new.get("kind") == old["kind"] and not (old["basis"] == "stated" and new["basis"] == "inferred")


def _states(cur: Any, ws: str, version_ids: Iterable[str], now: datetime) -> dict[str, dict[str, Any]]:
    cur.execute(_VERSIONS, {"ws": ws, "ids": list(set(version_ids))})
    rows = {r["version_id"]: r for r in cur.fetchall()}
    if not rows:
        return {}
    cur.execute(_SUPERSESSIONS, (ws, list({r["id"] for r in rows.values()})))
    found = cur.fetchall()
    kinds = _published_kinds(cur, ws, [r["id"] for r in rows.values()] + [c["id"] for c in found])
    claims: dict[str, list[dict[str, Any]]] = {}
    for claim in found:
        # Judged as of its approval: a later change to the replacing item must not revive what it replaced.
        claim["declared"] = _effective(claim["sources"], [
            h for h in kinds.get(claim["id"], []) if h["approved_at"] <= claim["approved_at"]])[1]
        claims.setdefault(claim["target_entity"], []).append(claim)
    imported = set(_imported(cur, ws).get("superseded_revisions", []))
    for row in rows.values():
        history = kinds.get(row["id"], [])
        row["declaration"], declared = _effective(row["sources"], history)
        row["declared"], row["dropped_kind"] = declared, None
        earlier = [h["kind"] for h in history if (h["created_at"], h["revision_id"]) < (row["created_at"], row["version_id"])]
        if row["declaration"] == "missing" and earlier:
            row["declaration"], row["dropped_kind"] = "dropped", earlier[-1]
        row["superseded_by"] = None
        others: dict[str, dict[str, Any]] = {}
        replacing: set[tuple[str, str]] = set()
        for claim in claims.get(row["id"], []):
            ref = {k: claim[k] for k in ("record", "id", "version_id", "deleted")}
            # Only a version created after the replacement was approved can have been meant to undo it. Claims come
            # in approval order, and only a record's first one that counts sets that time: an edit does not.
            key = (claim["id"], claim["target_id"])
            first = key not in replacing and _may_replace(claim["declared"], declared)
            if first:
                replacing.add(key)
            if first and row["created_at"] <= max(claim["approved_at"], claim["target_created"]):
                row["superseded_by"] = row["superseded_by"] or ref
            else:
                others.setdefault(claim["id"], ref)
        others.pop((row["superseded_by"] or {}).get("id"), None)
        row["claimed_superseded_by"] = list(others.values())[:MAX_CLAIMS]
        row["claims_truncated"] = len(others) > MAX_CLAIMS
        replaced = row["superseded_by"] is not None or row["version_id"] in imported
        if row["state"] == "superseded" and row["superseded_by"] is None:
            row["superseded_by"] = {"record": row["record"], "id": row["id"], "version_id": row["approved_id"],
                                    "deleted": False}
        expires = declared.get("expires_at")
        expired = expires is not None and datetime.fromisoformat(expires) <= now
        row["expiry"] = ("not-stated" if "expires_at" not in declared else
                         "none" if expires is None else "expired" if expired else "active")
        state = row["state"]
        if row["deleted_at"] is not None:
            state = "deleted"
        elif state == "approved":
            state = "superseded" if replaced else "expired" if expired else "current"
        row["state"] = state
    return rows


def _imported(cur: Any, ws: str) -> dict[str, Any]:
    cur.execute("SELECT origin -> 'context' AS context FROM workspace WHERE workspace_id = %s", (ws,))
    row = cur.fetchone()
    return (row and row["context"]) or {}


def _basis_changed(cur: Any, ws: str, version_ids: list[str], now: datetime) -> dict[str, bool | None]:
    """Whether a published version this record rests on no longer holds; None when only its external owner can say."""
    cur.execute("SELECT source_id AS node, target_id AS via FROM relation WHERE workspace_id = %(ws)s "
                "AND source_id = ANY(%(ids)s) AND kind = ANY(%(kinds)s) UNION ALL "
                "SELECT target_id, source_id FROM relation WHERE workspace_id = %(ws)s "
                "AND target_id = ANY(%(ids)s) AND kind = 'supports'",
                {"ws": ws, "ids": version_ids, "kinds": list(DEPENDENCE_KINDS)})
    edges = cur.fetchall()
    targets = _states(cur, ws, [e["via"] for e in edges if e["via"]], now)
    out: dict[str, bool | None] = dict.fromkeys(version_ids, False)
    for edge in edges:
        target = targets.get(edge["via"])
        if edge["via"] is None:
            out[edge["node"]] = out[edge["node"]] or None
        elif target and target["published"] and target["state"] in NO_LONGER_HOLDS:
            out[edge["node"]] = True
    for version_id in set(_imported(cur, ws).get("basis_deleted_revisions", [])) & set(version_ids):
        out[version_id] = True
    return out


def _entry(record: str | None, entity_id: str | None, version_id: str | None, state: str, **known: Any) -> dict[str, Any]:
    return {"record": record, "id": entity_id, "version_id": version_id, "title": None, "content_sha256": None,
            "kind": None, "declaration": None, "basis": None, "authority": None, "expires_at": None, "expiry": None,
            "dropped_kind": None, "superseded_by": None, "claimed_superseded_by": [], "claims_truncated": False,
            "basis_changed": None, "deleted_at": None,
            "state": state, "use": "none", **known}


def describe(cur: Any, ws: str, version_ids: Iterable[str], now: datetime, working: bool, *,
             basis: bool = True) -> dict[str, dict[str, Any]]:
    """One entry per version this caller may know about, whatever its state.

    ``basis=False`` leaves ``basis_changed`` null: a widely cited record has many relations to follow.
    """
    rows = {k: r for k, r in _states(cur, ws, version_ids, now).items() if working or r["published"]}
    changed = _basis_changed(cur, ws, list(rows), now) if basis else dict.fromkeys(rows)
    out = {}
    for version_id, row in rows.items():
        if row["state"] == "deleted":  # identifiers only, as in the change feed
            out[version_id] = _entry(row["record"], row["id"], version_id, "deleted", deleted_at=row["deleted_at"])
            continue
        declared = row["declared"]
        kind = declared.get("kind", UNKNOWN)
        use = "none" if row["state"] != "current" else "governs" if kind == "standing_decision" else "informs"
        out[version_id] = _entry(
            row["record"], row["id"], version_id, row["state"], title=row["title"],
            content_sha256=row["content_sha256"], kind=kind, declaration=row["declaration"],
            basis=declared.get("basis"), authority=declared.get("authority"), expires_at=declared.get("expires_at"),
            expiry=row["expiry"], superseded_by=row["superseded_by"],
            claimed_superseded_by=row["claimed_superseded_by"], claims_truncated=row["claims_truncated"],
            dropped_kind=row["dropped_kind"], basis_changed=changed[version_id], use=use)
    return out


IN_FORCE = ("kind", "declaration", "dropped_kind", "state", "use", "superseded_by")
ITEM_CURRENT = ("version_id", "kind", "state", "use", "basis_changed")


def in_force(cur: Any, ws: str, version_ids: Iterable[str], now: datetime, working: bool) -> dict[str, dict[str, Any]]:
    """The part of :func:`describe` that search, read and download carry with approved text."""
    return {v: {k: e[k] for k in IN_FORCE} for v, e in describe(cur, ws, version_ids, now, working, basis=False).items()}


# ----------------------------------------------------------------- queries


def _begin(store: "WorkspaceStore", cur: Any, p: "Principal", ws: str) -> tuple[Any, bool]:
    from .store import CONTRIBUTE, READ

    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    access = store._authorize(cur, p, ws, READ)
    return access, access.can(CONTRIBUTE)


def _bounded(value: Any, name: str, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
        raise WorkspaceError(E.INVALID, f"{name} must be 1..{maximum}")
    return value


_RESOLVE = """
SELECT item_id AS requested, coalesce(approved_revision_id, latest_revision_id) AS version_id
FROM knowledge_item WHERE workspace_id = %(ws)s AND item_id = ANY(%(ids)s)
UNION ALL SELECT artifact_id, coalesce(approved_version_id, latest_version_id)
FROM artifact WHERE workspace_id = %(ws)s AND artifact_id = ANY(%(ids)s)
UNION ALL SELECT revision_id, revision_id FROM knowledge_revision WHERE workspace_id = %(ws)s AND revision_id = ANY(%(ids)s)
UNION ALL SELECT version_id, version_id FROM artifact_version WHERE workspace_id = %(ws)s AND version_id = ANY(%(ids)s)
"""


def workspace_context(store: "WorkspaceStore", p: "Principal", ws: str, *, ids: Sequence[str] | None = None,
                      kinds: Sequence[str] | None = None, limit: int = 50, after: str | None = None) -> dict[str, Any]:
    limit = _bounded(limit, "limit", MAX_IDS)
    if ids is not None and (kinds is not None or after is not None):
        raise WorkspaceError(E.INVALID, "ids cannot be combined with kinds or after")
    if after is not None and not is_ulid(after):
        raise WorkspaceError(E.INVALID, "after must be an item id")
    if ids is not None and (not isinstance(ids, (list, tuple)) or not 1 <= len(ids) <= MAX_IDS or not all(map(is_ulid, ids))):
        raise WorkspaceError(E.INVALID, f"ids must name 1..{MAX_IDS} records or versions")
    if kinds is not None and (
            not isinstance(kinds, (list, tuple)) or not kinds or any(k not in (*KINDS, UNKNOWN) for k in kinds)):
        raise WorkspaceError(E.INVALID, f"kinds must be among {(*KINDS, UNKNOWN)}")
    now = store.now()
    with store.conn.transaction(), store.conn.cursor() as cur:
        access, working = _begin(store, cur, p, ws)
        truncated = False
        if ids is not None:
            wanted = list(dict.fromkeys(ids))
            cur.execute(_RESOLVE, {"ws": ws, "ids": wanted})
            versions = {r["requested"]: r["version_id"] for r in cur.fetchall()}
        else:
            cur.execute("SELECT item_id, approved_revision_id FROM knowledge_item WHERE workspace_id = %s "
                        "AND approved_revision_id IS NOT NULL AND item_id > %s ORDER BY item_id LIMIT %s",
                        (ws, after or "", limit + 1))
            page = cur.fetchall()
            truncated = len(page) > limit
            versions = {r["item_id"]: r["approved_revision_id"] for r in page[:limit]}
            wanted = list(versions)
        known = describe(cur, ws, [v for v in versions.values() if v], now, working)
        entries = [{"requested_id": i, **(known.get(versions.get(i) or "") or _entry(None, None, None, "not-available"))}
                   for i in wanted]
        # Only a known, different kind is filtered out; a deleted record's kind is withheld, so it stays.
        kept = [e for e in entries if kinds is None or e["kind"] is None or e["kind"] in kinds]
        watermark = store._visible_watermark(cur, ws, access)
    return normalize({
        "workspace_id": ws, "as_of": now, "watermark": watermark, "records": kept,
        "filtered": len(entries) - len(kept), "truncated": truncated,
        "next_after": wanted[-1] if truncated else None, "confers_authority": False,
        "retention": list(RETENTION) if any(e["state"] == "deleted" for e in kept) else [],
    })


# Edges from the versions reached so far to the versions that rest on them.
# The stored contract never fixed which end of ``supports`` rests on the
# other, so it is followed both ways and the answer says which way it was.
_EDGES = """
SELECT source_id AS node, target_id AS via, kind AS relation, 'names' AS direction FROM relation
WHERE workspace_id = %(ws)s AND kind = ANY(%(kinds)s) AND target_id = ANY(%(frontier)s)
UNION ALL
SELECT target_id, source_id, kind, 'named-by' FROM relation
WHERE workspace_id = %(ws)s AND kind = 'supports' AND source_id = ANY(%(frontier)s) AND target_id IS NOT NULL
"""
_DOCUMENT_EDGES = """
SELECT source_id AS node, NULL::text AS via, kind AS relation, 'names' AS direction FROM relation
WHERE workspace_id = %(ws)s AND kind = ANY(%(kinds)s) AND target_kind = 'repository_document'
  AND target_ref @> %(match)s
"""
_AUTHORITY_EDGES = """
SELECT revision_id AS node, NULL::text AS via, 'authority' AS relation, 'names' AS direction FROM knowledge_revision
WHERE workspace_id = %(ws)s AND sources @> %(match)s
"""
# Visibility is applied before the limit; items whose current version is a
# decision come first, so a cut never prefers anything else over them.
_LEVEL = """
SELECT * FROM (
  SELECT DISTINCT ON (e.node) e.*,
         coalesce(r.revision_id = i.approved_revision_id AND i.deleted_at IS NULL,
                  v.version_id = a.approved_version_id AND a.deleted_at IS NULL, false) AS live,
         coalesce(c.sources @> %(decision)s AND i.deleted_at IS NULL, false) AS decision,
         coalesce(i.approved_revision_id, a.approved_version_id) AS current_id
  FROM ({edges}) e
  LEFT JOIN knowledge_revision r ON r.revision_id = e.node
  LEFT JOIN knowledge_item i ON i.item_id = r.item_id
  LEFT JOIN knowledge_revision c ON c.revision_id = i.approved_revision_id
  LEFT JOIN artifact_version v ON v.version_id = e.node AND v.processing_state = 'ready'
  LEFT JOIN artifact a ON a.artifact_id = v.artifact_id
  WHERE e.node <> ALL(%(seen)s) AND (r.revision_id IS NOT NULL OR v.version_id IS NOT NULL)
    AND (%(working)s OR r.state IN ('approved','superseded') OR v.review_state = 'approved')
  ORDER BY e.node, e.direction, e.relation, e.via
) n ORDER BY decision DESC, live DESC, node LIMIT %(limit)s
"""


def affected_records(store: "WorkspaceStore", p: "Principal", ws: str, target: Mapping[str, Any], *,
                     depth: int = 3, limit: int = 50) -> dict[str, Any]:
    depth, limit = _bounded(depth, "depth", MAX_DEPTH), _bounded(limit, "limit", MAX_AFFECTED)
    kind = target.get("kind") if isinstance(target, Mapping) else None
    fields = {"item": ("id",), "artifact": ("id",), "repository_document": ("repository", "path"),
              "authority": ("owner", "ref")}.get(kind if isinstance(kind, str) else "")
    if fields is None or set(target) != {"kind", *fields} or not all(_string(target[f], 1000) for f in fields):
        raise WorkspaceError(E.INVALID, "target must be {kind: item|artifact, id}, {kind: repository_document, "
                                        "repository, path} or {kind: authority, owner, ref}")
    now = store.now()
    with store.conn.transaction(), store.conn.cursor() as cur:
        access, working = _begin(store, cur, p, ws)
        subject = None
        params: dict[str, Any] = {"ws": ws, "kinds": list(DEPENDENCE_KINDS), "working": working,
                                  "decision": Jsonb([{"type": DECLARATION_TYPE, "kind": "standing_decision"}])}
        frontier: list[str] = []
        if kind in ("item", "artifact"):
            edges = _EDGES
            if kind == "item":
                cur.execute("SELECT revision_id AS v FROM knowledge_revision WHERE workspace_id = %s AND item_id = %s "
                            "AND (%s OR state IN ('approved','superseded'))", (ws, target["id"], working))
            else:
                cur.execute("SELECT version_id AS v FROM artifact_version WHERE workspace_id = %s AND artifact_id = %s "
                            "AND (%s OR review_state = 'approved')", (ws, target["id"], working))
            frontier = [r["v"] for r in cur.fetchall()]
            cur.execute(_RESOLVE, {"ws": ws, "ids": [target["id"]]})
            row = cur.fetchone()
            current = row["version_id"] if row else None
            subject = describe(cur, ws, [current] if current else [], now, working).get(current or "")
            if subject is None:
                raise WorkspaceError(E.NOT_FOUND, f"{kind} not available")
        elif kind == "repository_document":
            edges = _DOCUMENT_EDGES
            params["match"] = Jsonb({f: target[f] for f in fields})
        else:
            edges = _AUTHORITY_EDGES
            params["match"] = Jsonb([{"type": DECLARATION_TYPE, "authority": {f: target[f] for f in fields}}])
        seen, found, truncated_by = list(frontier), [], None
        for level in range(1, depth + 2):
            room = limit - len(found)
            cur.execute(_LEVEL.format(edges=edges), {**params, "frontier": frontier, "seen": seen, "limit": room + 1})
            nodes = cur.fetchall()
            if not nodes:
                break
            if level > depth:
                truncated_by = "depth"
                break
            if len(nodes) > room:
                truncated_by, nodes = "limit", nodes[:room]
            found += [(level, n) for n in nodes]
            if truncated_by:
                break
            frontier = [n["node"] for n in nodes]
            seen += frontier
            edges = _EDGES
        known = describe(cur, ws, [i for _, n in found for i in (n["node"], n["current_id"]) if i], now, working)
        watermark = store._visible_watermark(cur, ws, access)
    return normalize({
        "workspace_id": ws, "as_of": now, "watermark": watermark, "target": dict(target), "subject": subject,
        "affected": [{**known[n["node"]], "depth": level,
                      "item_current": {k: known[n["current_id"]][k] for k in ITEM_CURRENT} if n["current_id"] else None,
                      "via": {"relation": n["relation"], "direction": n["direction"], "version_id": n["via"]}}
                     for level, n in found],
        "truncated": truncated_by is not None, "truncated_by": truncated_by, "confers_authority": False,
    })


# ------------------------------------------------------------ export/import


def export_context(cur: Any, ws: str, exported: set[str], relations: Iterable[Mapping[str, Any]],
                   now: datetime) -> dict[str, list[str]]:
    """What a bundle would otherwise lose when it leaves out a deleted record.

    A deleted record is not exported, and neither are its relations. Without
    this the copy would put back in force what the deleted record superseded.
    """
    relations = [r for r in relations if r["target_id"] is not None and r["kind"] in DEPENDENCE_KINDS]
    states = _states(cur, ws, exported.union(*((r["source_id"], r["target_id"]) for r in relations)), now)
    gone = {v for v, s in states.items() if v not in exported and s["published"]}
    lost = {r["source_id"] for r in relations if r["target_id"] in gone}
    lost |= {r["target_id"] for r in relations if r["kind"] == "supports" and r["source_id"] in gone}
    imported = _imported(cur, ws)
    return {
        "superseded_revisions": sorted(
            v for v, s in states.items() if v in exported and ((s["superseded_by"] or {}).get("deleted")
            or v in imported.get("superseded_revisions", []))),
        "basis_deleted_revisions": sorted(exported & (lost | set(imported.get("basis_deleted_revisions", [])))),
    }


def import_warnings(manifest: Mapping[str, Any]) -> list[dict[str, str]]:
    """What the importer should know before relying on which records are in force."""
    out = []
    if manifest.get("tombstones") and "context" not in manifest:
        out.append({"code": "supersession-not-recorded", "message": (
            "The bundle lists deleted records but was written by a release that does not say what they superseded or "
            "supported. A rule that a deleted record had replaced can be in force again. Export again with this "
            "release, or check the records with workspace.context.")})
    for item in manifest.get("items", []):
        kinds = {read_declaration(r.get("sources"))[1].get("kind") for r in item.get("revisions", [])
                 if r.get("state") in ("approved", "superseded")} - {None}
        if len(kinds) > 1:
            out.append({"code": "conflicting-kinds", "message": (
                f"Item {item['item_id']} was published as {' and '.join(sorted(kinds))}. Its declarations are "
                "ignored: it reads as kind unknown and never governs. A rule that it had replaced may govern again; "
                "check the records with workspace.context.")})
    return out


__all__ = ["BASES", "DECLARATION_TYPE", "KINDS", "RETENTION", "STATES", "UNKNOWN", "affected_records", "describe",
           "export_context", "import_warnings", "in_force", "read_declaration", "refuse_kind_change", "validate_declaration", "with_declaration",
           "workspace_context"]
