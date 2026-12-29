"""The declared `agent`: which bot says it is calling.

A connection belongs to a vendor account and every bot in it can use it, so
the gateway assertion names only the *actor* (verified).  `agent` is what a
bot says about itself: declared, never verified.  The server removes it from
a writing tool's arguments before the tool parses them, so it reaches no
authorization, ownership, rate limit or edge idempotency digest; a handler
forwards `ForwardedIdentity.agent` only to an owner operation that declares
it (contract: vuoro-cloud `docs/integrations/agents-any-vendor-v1.md`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .toolsets import ToolFailure

__all__ = ["AGENT_INPUT", "is_writing", "parse_agent", "with_agent_input"]

_AGENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,62}")

AGENT_INPUT: dict[str, Any] = {
    "type": "string",
    "description": (
        "Optional. The name your owner calls you; send the same one every time and do "
        "not invent one. 1 to 63 letters, digits, spaces, '.', '_' or '-', starting "
        "with a letter or digit. A declared name, not verified: it grants nothing, "
        "and leaving it out never fails the call."
    ),
}


def is_writing(definition: Mapping[str, Any]) -> bool:
    return definition.get("annotations", {}).get("readOnlyHint") is False


def with_agent_input(definition: Mapping[str, Any]) -> dict[str, Any]:
    """`definition` as served: a writing tool also offers `agent`."""

    served = dict(definition)
    if is_writing(definition):
        schema = dict(served["inputSchema"])
        schema["properties"] = {**schema.get("properties", {}), "agent": AGENT_INPUT}
        served["inputSchema"] = schema
    return served


def parse_agent(value: Any) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if _AGENT.fullmatch(name) is None:
        raise ToolFailure(
            "invalid-arguments",
            "agent must be 1 to 63 letters, digits, spaces, '.', '_' or '-', starting with "
            "a letter or digit. Send the name your owner calls you, or leave agent out.",
        )
    return name
