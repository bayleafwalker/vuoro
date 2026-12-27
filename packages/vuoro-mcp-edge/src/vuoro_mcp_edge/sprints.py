"""Sprint facts the public-work contract does not carry.

Read from sprintctl's own read operations, scoped by the owner to the
invocation's repository and to the caller's `work:read` authority.  Only ids,
names, status and kind are taken from the answers.
"""

from __future__ import annotations

from typing import Any

from .errors import WorkSourceUnavailable
from .work_source import ForwardedIdentity, ShellWorkSource

NAME_MAX_LENGTH = 80


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _name(value: Any) -> str:
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return text[:NAME_MAX_LENGTH]


async def _read(
    source: ShellWorkSource, operation: str, arguments: dict[str, Any],
    identity: ForwardedIdentity,
) -> dict[str, Any]:
    result = await source._invoke(operation, arguments, identity, require_read=True)
    if not isinstance(result, dict) or result.get("repo_id") != identity.repo_id:
        raise WorkSourceUnavailable("invalid-response", f"{operation}: wrong repository or shape")
    return result


async def read_sprints(
    source: ShellWorkSource, identity: ForwardedIdentity
) -> list[dict[str, Any]]:
    """Every sprint of the repository, of every kind: `id, name, status, kind, end_date`."""

    result = await _read(
        source, "work.read.sprints",
        {"include_backlog": True, "include_archive": True}, identity,
    )
    rows = result.get("sprints")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not _positive(row.get("id")) for row in rows
    ):
        raise WorkSourceUnavailable("invalid-response", "work.read.sprints: malformed sprint list")
    return [
        {"id": row["id"], "name": _name(row.get("name")), "status": row.get("status"),
         "kind": row.get("kind", "active_sprint"), "end_date": str(row.get("end_date") or "")}
        for row in rows
    ]


def is_active(sprint: dict[str, Any]) -> bool:
    """Sprintctl's own rule (`list_active_sprints`): status and kind, not dates."""

    return sprint["status"] == "active" and sprint["kind"] == "active_sprint"


async def item_sprints(
    source: ShellWorkSource, identity: ForwardedIdentity,
    *, item_id: int | None = None,
) -> dict[int, dict[str, Any]]:
    """`{work_id: {id, name}}` for one item, or for every pending item."""

    if item_id is None:
        result = await _read(source, "work.read.items", {"status": "pending"}, identity)
        items = result.get("items")
    else:
        result = await _read(source, "work.read.item", {"item_id": item_id}, identity)
        items = [result.get("item")]
    if not isinstance(items, list):
        raise WorkSourceUnavailable("invalid-response", "work item read: malformed items")
    names = {row["id"]: row["name"] for row in await read_sprints(source, identity)}
    return {
        item["id"]: {"id": item["sprint_id"], "name": names[item["sprint_id"]]}
        for item in items
        if isinstance(item, dict) and _positive(item.get("id"))
        and _positive(item.get("sprint_id")) and item["sprint_id"] in names
    }
