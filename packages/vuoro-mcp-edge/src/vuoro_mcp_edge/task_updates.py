"""`update_task` and `comment_on_task` (authority `work:task.update`).

The owner decides every rule: which statuses exist, which transitions are
allowed, and when a task may not be closed.  Its refusal reaches the caller
with its own code and message.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .idempotency import IDEMPOTENCY_KEY_SCHEMA, require_key
from .record_tools import SprintctlRecordStore
from .task_details import COMMENT_MAX, clean, task_status
from .toolsets import (
    REPO_ID_INPUT,
    WRITE_ANNOTATIONS,
    ToolFailure,
    ToolSpec,
)
from .work_source import ForwardedIdentity

OPERATION_UPDATE = "work.item.update-v1"
OPERATION_COMMENT = "work.item.comment-v1"
_CHANGES = ("title", "description", "priority", "assignee", "status")

_ITEM_ID = {
    "type": "integer", "minimum": 1,
    "description": "The task, as item_id from create_task or list_tasks.",
}

_UPDATE_DEFINITION: dict[str, Any] = {
    "name": "update_task",
    "title": "Update a task",
    "description": (
        "Change a task's title, description, priority, assignee or status. Send item_id, "
        "idempotency_key and at least one field to change; fields you leave out stay as "
        "they are, and null clears priority or assignee. status follows the work service's "
        "rules: done closes the task as finished, cancelled withdraws it, pending needs a "
        "reason, and a closed task cannot be reopened: create a new one that refers to it. "
        "A refusal says what to do instead. "
        "Reuse the same idempotency key only to retry the same change."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "repo_id": REPO_ID_INPUT,
            "item_id": _ITEM_ID,
            "title": {"type": "string", "minLength": 1},
            "description": {"type": "string", "minLength": 1},
            "priority": {
                "type": ["integer", "null"], "minimum": 1, "maximum": 9,
                "description": "1 is highest; null clears it.",
            },
            "assignee": {"type": ["string", "null"], "description": "null clears it."},
            "status": {"type": "string", "minLength": 1},
            "reason": {"type": "string", "description": "Only with status pending."},
            "idempotency_key": IDEMPOTENCY_KEY_SCHEMA,
        },
        "required": ["item_id", "idempotency_key"],
        "additionalProperties": False,
    },
    # It can overwrite text and close a task.
    "annotations": {**WRITE_ANNOTATIONS, "destructiveHint": True},
}

_COMMENT_DEFINITION: dict[str, Any] = {
    "name": "comment_on_task",
    "title": "Comment on a task",
    "description": (
        "Add a comment to a task; describe_work shows the latest comments. Reuse the "
        "same idempotency key when retrying, so the comment is added once."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "repo_id": REPO_ID_INPUT,
            "item_id": _ITEM_ID,
            "text": {"type": "string", "minLength": 1, "maxLength": COMMENT_MAX},
            "idempotency_key": IDEMPOTENCY_KEY_SCHEMA,
        },
        "required": ["item_id", "text", "idempotency_key"],
        "additionalProperties": False,
    },
    "annotations": WRITE_ANNOTATIONS,
}


def _text(arguments: Mapping[str, Any], field: str) -> None:
    value = arguments.get(field)
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ToolFailure("invalid-arguments", f"{field} must contain text without NUL bytes")


def _parse_target(arguments: dict[str, Any], definition: Mapping[str, Any]) -> None:
    unexpected = set(arguments) - set(definition["inputSchema"]["properties"])
    if unexpected:
        raise ToolFailure(
            "invalid-arguments",
            f"{definition['name']} does not accept: {', '.join(sorted(unexpected))}",
        )
    item_id = arguments.get("item_id")
    if type(item_id) is not int or not 1 <= item_id <= 2**63 - 1:
        raise ToolFailure("invalid-arguments", "item_id must be a positive integer")
    require_key(arguments)


def _parse_update(arguments: dict[str, Any]) -> dict[str, Any]:
    _parse_target(arguments, _UPDATE_DEFINITION)
    if not any(field in arguments for field in _CHANGES):
        raise ToolFailure(
            "invalid-arguments", f"send at least one of: {', '.join(_CHANGES)}"
        )
    if "reason" in arguments and arguments.get("status") != "pending":
        raise ToolFailure("invalid-arguments", "reason goes only with status pending")
    for field in ("title", "description", "status", "reason"):
        if field in arguments:
            _text(arguments, field)
    if arguments.get("assignee") is not None:
        _text(arguments, "assignee")
    priority = arguments.get("priority")
    if priority is not None and (type(priority) is not int or not 1 <= priority <= 9):
        raise ToolFailure("invalid-arguments", "priority must be 1 to 9, or null to clear it")
    return arguments


def _parse_comment(arguments: dict[str, Any]) -> dict[str, Any]:
    _parse_target(arguments, _COMMENT_DEFINITION)
    _text(arguments, "text")
    if len(arguments["text"]) > COMMENT_MAX:
        raise ToolFailure(
            "invalid-arguments",
            f"text must be at most {COMMENT_MAX} characters; split it into several comments",
        )
    return arguments


def update_tools(store: SprintctlRecordStore) -> tuple[ToolSpec, ...]:
    def spec(
        definition: dict[str, Any], operation: str, parse: Any,
    ) -> ToolSpec:
        async def describe() -> Mapping[str, Any] | None:
            schema = await store.input_schema(operation)
            if schema is None:
                return None
            if operation != OPERATION_UPDATE:
                return definition
            # The owner's own states and reasons, as it publishes them.
            input_schema = dict(definition["inputSchema"])
            properties = dict(input_schema["properties"])
            owner = schema.get("properties") or {}
            for field in ("status", "reason"):
                values = (owner.get(field) or {}).get("enum")
                if isinstance(values, list):
                    properties[field] = {
                        **properties[field], "enum": [v for v in values if isinstance(v, str)]
                    }
            if "reason" not in owner:
                del properties["reason"]
            input_schema["properties"] = properties
            return {**definition, "inputSchema": input_schema}

        async def run(arguments: dict[str, Any], forwarded: ForwardedIdentity) -> dict[str, Any]:
            sent = dict(arguments)
            schema = await store.input_schema(operation) or {}
            if "reason" in sent and "reason" not in (schema.get("properties") or {}):
                raise ToolFailure("invalid-arguments", "this work service takes no reason")
            if forwarded.agent is not None and "agent" in (schema.get("properties") or {}):
                sent["agent"] = forwarded.agent
            result = await store.shell_client.invoke(
                operation, sent, forwarded, idempotency_key=arguments["idempotency_key"]
            )
            if not isinstance(result, dict):
                raise ToolFailure(
                    "owner-response-invalid",
                    "The work owner returned no result. Read the task with describe_work "
                    "before retrying with the same idempotency_key.",
                )
            return _answer(arguments["item_id"], result)

        return ToolSpec(
            definition["name"], "task-update", definition, parse, run, describe
        )

    return (
        spec(_UPDATE_DEFINITION, OPERATION_UPDATE, _parse_update),
        spec(_COMMENT_DEFINITION, OPERATION_COMMENT, _parse_comment),
    )


def _answer(item_id: int, result: Mapping[str, Any]) -> dict[str, Any]:
    """The task's id and, where the owner sends them, its short fields."""

    answer: dict[str, Any] = {"item_id": item_id}
    item = result.get("item")
    if isinstance(item, dict):
        if isinstance(item.get("title"), str):
            answer["title"] = clean(item["title"], 200)
        if isinstance(item.get("status"), str):
            answer["status"] = task_status(dict(item))
        if "priority" in item and (item["priority"] is None or type(item["priority"]) is int):
            answer["priority"] = item["priority"]
        if "assignee" in item:
            assignee = item["assignee"]
            answer["assignee"] = None if assignee is None else clean(assignee, 200)
    changed = result.get("changed")
    if isinstance(changed, list):
        answer["changed"] = [clean(name, 40) for name in changed[:10]]
    if type(result.get("event_id")) is int:
        answer["event_id"] = result["event_id"]
    return answer
