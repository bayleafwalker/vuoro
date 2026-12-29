"""Task management through the workspace's durable work owner."""

from __future__ import annotations

import re
from typing import Any

from vuoro_service.edge_proof import MAX_PROOFED_USES_PER_ASSERTION

from .errors import WorkSourceUnavailable
from .idempotency import IDEMPOTENCY_KEY_SCHEMA, require_key
from .record_tools import SprintctlRecordStore
from .sprints import is_active, read_sprints
from .task_details import clean
from .task_lists import list_tools
from .task_updates import update_tools
from .toolsets import ToolFailure, ToolSet, ToolSpec, ToolsetContext, WRITE_ANNOTATIONS
from .work_source import ForwardedIdentity, ShellWorkSource

OPERATION = "work.item.create-v1"
#: Takes `agent` and no `sprint_id`, and answers with the sprint it used.
OPERATION_V2 = "work.item.create-v2"
OPERATION_UPDATE = "work.item.update-v1"
OPERATION_COMMENT = "work.item.comment-v1"
_TEXT_FIELDS = ("track_name", "title", "description")
#: Used when the caller names no track, so that a title alone makes a task.
_DEFAULT_TRACK = "general"
#: No sprint has this id.  Creating in it tells a used idempotency key
#: (idempotency-conflict) from an unused one (sprint-not-found) without writing.
_NO_SPRINT = 2**63 - 1
_CHOICES_MAX = 20
#: The shell accepts this many calls for one assertion.  Reading the sprints and
#: the first try take two; the rest may look for an earlier try's task.
_FURTHER_TRIES = MAX_PROOFED_USES_PER_ASSERTION - 2
_KEY_USED = (
    "This idempotency_key has already been used, either with other content or in "
    "another sprint. Look for the task first, and do not create it again with a new key."
)
_DEFINITION = {
    "name": "create_task",
    "title": "Create a task",
    "description": (
        "Create a task in the connected repository; it starts pending, and describe_work "
        "with the returned item_id shows it. Only title and idempotency_key "
        "are needed: leave sprint_id out to use the repository's one active sprint. If "
        "there is not exactly one, nothing is created and the error lists the sprints to "
        "choose from. Reuse the same idempotency key when retrying; that returns the first "
        "task. Without sprint_id, idempotency-conflict means the key has already been used, "
        "either with other content or in another sprint: look for the task first, and do "
        "not create it again with a new key."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "repo_id": {
                "type": "string", "minLength": 1,
                "description": "Authorized repository. Required when multiple repositories are authorized.",
            },
            "sprint_id": {
                "type": "integer", "minimum": 1,
                "description": (
                    "Optional. Omit to use the active sprint. list_ready_work and "
                    "describe_work show each item's sprint."
                ),
            },
            "track_name": {
                "type": "string", "minLength": 1,
                "description": (
                    "Optional short label for the line of work; \"general\" if left out. A "
                    "track of that name in the sprint is reused, otherwise it is created."
                ),
            },
            "title": {"type": "string", "minLength": 1},
            "description": {"type": "string", "minLength": 1},
            "require_review": {
                "type": "boolean", "description": "Require independent browser acceptance of the outcome.",
            },
            "priority": {"type": "integer", "minimum": 1, "maximum": 9, "description": "1 is highest."},
            "idempotency_key": IDEMPOTENCY_KEY_SCHEMA,
        },
        "required": ["title", "idempotency_key"],
        "additionalProperties": False,
    },
    "annotations": WRITE_ANNOTATIONS,
}


_DEFINITION_V2 = {
    **_DEFINITION,
    "description": (
        "Create a task in the connected repository; it starts pending, and describe_work "
        "with the returned item_id shows it. Only title and idempotency_key "
        "are needed: leave sprint_id out and the work service picks the sprint, opening "
        "one if the repository has none; the answer names it. If several sprints are "
        "active and it cannot choose, nothing is created and the error lists them. Reuse "
        "the same idempotency key when retrying; that returns the first task. After "
        "idempotency-conflict look for the task with list_tasks before using a new key."
    ),
}


def _parse(arguments: dict[str, Any]) -> dict[str, Any]:
    if set(arguments) - _DEFINITION["inputSchema"]["properties"].keys():
        raise ToolFailure("invalid-arguments", "Unexpected task field")
    arguments = {"track_name": _DEFAULT_TRACK, **arguments}
    sprint_id = arguments.get("sprint_id")
    if "sprint_id" in arguments and (type(sprint_id) is not int or not 1 <= sprint_id <= 2**63 - 1):
        raise ToolFailure("invalid-arguments", "sprint_id must be a positive integer")
    for field in _TEXT_FIELDS:
        if field == "description" and field not in arguments:
            continue
        value = arguments.get(field)
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ToolFailure("invalid-arguments", f"{field} must contain text without NUL bytes")
    if "priority" in arguments:
        value = arguments["priority"]
        if type(value) is not int or not 1 <= value <= 9:
            raise ToolFailure("invalid-arguments", "priority must be an integer between 1 and 9")
    if "require_review" in arguments and type(arguments["require_review"]) is not bool:
        raise ToolFailure("invalid-arguments", "require_review must be a boolean")
    require_key(arguments)
    return arguments


def _choices(sprints: list[dict[str, Any]]) -> str:
    listed = ", ".join(f'{row["id"]} "{row["name"]}"' for row in sprints[:_CHOICES_MAX])
    more = len(sprints) - _CHOICES_MAX
    return f"{listed} and {more} more" if more > 0 else listed


def _no_single_sprint(sprints: list[dict[str, Any]]) -> ToolFailure:
    active = [row for row in sprints if is_active(row)]
    if active:
        message = (
            f"Nothing was created: {len(active)} sprints are active. Call again with "
            f"sprint_id set to one of: {_choices(active)}."
        )
    else:
        open_sprints = [
            row for row in sprints
            if row["status"] != "closed" and row["kind"] != "archive"
        ]
        message = "Nothing was created: this repository has no active sprint. " + (
            f"Call again with sprint_id set to one of: {_choices(open_sprints)}."
            if open_sprints else
            "It has no open sprint to choose either; one has to be created first."
        )
    return ToolFailure("sprint-id-required", message)


def _likeliest(sprints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where an earlier try most likely went: active, then closed, then the rest;
    within each the latest end date, then the newest."""

    newest = sorted(
        sprints, key=lambda row: (row["end_date"], row["id"]), reverse=True
    )
    return sorted(
        newest, key=lambda row: 0 if is_active(row) else 1 if row["status"] == "closed" else 2
    )


async def _create_v2(
    store: SprintctlRecordStore, arguments: dict[str, Any], forwarded: ForwardedIdentity
) -> Any:
    operation_arguments = dict(arguments)
    schema = await store.input_schema(OPERATION_V2) or {}
    if forwarded.agent is not None and "agent" in (schema.get("properties") or {}):
        operation_arguments["agent"] = forwarded.agent
    return await store.shell_client.invoke(
        OPERATION_V2, operation_arguments, forwarded,
        idempotency_key=arguments["idempotency_key"],
    )


def build_toolset(context: ToolsetContext) -> ToolSet | None:
    store = context.runs
    if not isinstance(store, SprintctlRecordStore):
        return None

    async def describe() -> dict[str, Any] | None:
        if await store.operation_available(OPERATION_V2):
            return _DEFINITION_V2
        return _DEFINITION if await store.operation_available(OPERATION) else None

    async def create(arguments: dict[str, Any], forwarded: ForwardedIdentity) -> Any:
        return await store.shell_client.invoke(
            OPERATION, arguments, forwarded, idempotency_key=arguments["idempotency_key"]
        )

    async def create_without_sprint(
        source: ShellWorkSource, arguments: dict[str, Any], forwarded: ForwardedIdentity
    ) -> tuple[Any, dict[str, Any]]:
        """Create in the one active sprint, or replay an earlier try of this key.

        The owner's ledger digests `sprint_id`, so a retry after the active
        sprint changed conflicts with the one now chosen.  A conflict proves
        the key is committed: no further call with it can create anything, so
        other sprints can safely be tried for the stored result.  The owner's
        conflict names neither task nor sprint, and the shell caps the calls,
        so only the likeliest are tried.
        """

        if forwarded.identity is None or "work:read" not in forwarded.identity.authorities:
            raise ToolFailure(
                "sprint-id-required",
                "Nothing was created by this call: choosing the active sprint needs the "
                "work:read authority. Call again with sprint_id.",
            )
        try:
            sprints = await read_sprints(source, forwarded)
        except WorkSourceUnavailable as error:
            raise ToolFailure(
                "sprint-lookup-unavailable",
                "Nothing was created by this call: the sprints could not be read. "
                "Retry, or pass sprint_id.",
            ) from error
        active = [row for row in sprints if is_active(row)]
        first = active[0]["id"] if len(active) == 1 else _NO_SPRINT
        try:
            result = await create({**arguments, "sprint_id": first}, forwarded)
            return result, active[0]
        except ToolFailure as failure:
            if first == _NO_SPRINT and failure.code == "sprint-not-found":
                raise _no_single_sprint(sprints) from failure
            if failure.code != "idempotency-conflict":
                raise
            conflict = failure
        others = [row for row in _likeliest(sprints) if row["id"] != first]
        for sprint in others[:_FURTHER_TRIES]:
            try:
                return await create({**arguments, "sprint_id": sprint["id"]}, forwarded), sprint
            except ToolFailure as failure:
                if failure.code != "idempotency-conflict":
                    raise
        raise ToolFailure("idempotency-conflict", _KEY_USED) from conflict

    async def run(arguments: dict[str, Any], forwarded: ForwardedIdentity) -> dict[str, Any]:
        sprint = None
        if await store.operation_available(OPERATION_V2):
            result = await _create_v2(store, arguments, forwarded)
            sprint = result.get("sprint") if isinstance(result, dict) else None
        elif "sprint_id" in arguments:
            result = await create(arguments, forwarded)
        else:
            result, sprint = await create_without_sprint(context.work_source, arguments, forwarded)
        item = result.get("item") if isinstance(result, dict) else None
        if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] < 1:
            raise ToolFailure("owner-response-invalid", "The work owner returned no task ID")
        task = {"item_id": item["id"]}
        if isinstance(sprint, dict):
            task["sprint"] = {"id": sprint.get("id"), "name": clean(sprint.get("name"), 80)}
            if type(sprint.get("opened")) is bool:
                task["sprint"]["opened"] = sprint["opened"]
        if arguments.get("require_review"):
            digest = result.get("review_release_digest")
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ToolFailure("owner-response-invalid", "The work owner returned no review release")
            task["review_release_digest"] = digest
        return task

    return ToolSet(
        "task",
        (
            ToolSpec("create_task", "task-create", _DEFINITION, _parse, run, describe),
            *update_tools(store),
            *list_tools(store, context.work_source),
        ),
    )
