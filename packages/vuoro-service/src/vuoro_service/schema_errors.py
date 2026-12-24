"""Describe a JSON Schema failure by field and rule.

The text is built from the operation's published schema only. It never repeats
the rejected value, nor a field name that the schema does not declare.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from jsonschema.exceptions import ValidationError

_MAX_EXPECTED = 300


def _declared_names(error: ValidationError) -> set[str]:
    names: set[str] = set()
    path = iter(error.absolute_schema_path)
    for part in path:
        if part == "properties":
            name = next(path, None)
            if isinstance(name, str):
                names.add(name)
    return names


def _field(error: ValidationError) -> str:
    declared = _declared_names(error)
    text = "arguments"
    for part in error.absolute_path:
        if isinstance(part, int):
            text += f"[{part}]"
        else:
            text += f".{part}" if part in declared else ".*"
    return text


def _expected(error: ValidationError) -> str | None:
    """What the schema asks for, when it is short enough to help."""
    rule, wanted = error.validator, error.validator_value
    if rule == "required" and isinstance(error.instance, Mapping):
        wanted = [name for name in wanted if name not in error.instance]
    elif rule in ("additionalProperties", "unevaluatedProperties") and wanted is False:
        wanted = sorted(error.schema.get("properties", {}))
        text = json.dumps(wanted, ensure_ascii=False)
        return f"allowed fields {text}" if len(text) <= _MAX_EXPECTED else None
    if isinstance(wanted, Mapping) or (
            isinstance(wanted, list) and any(isinstance(item, (Mapping, list)) for item in wanted)):
        return None
    text = json.dumps(wanted, ensure_ascii=False)
    return text if len(text) <= _MAX_EXPECTED else None


def describe(error: ValidationError) -> str:
    if error.validator is None:  # a `false` schema; jsonschema does not say for which field
        return f"{_field(error)} contains a value that is not allowed"
    text = f"{_field(error)} does not satisfy the schema rule {error.validator}"
    expected = _expected(error)
    return f"{text}: {expected}" if expected else text


__all__ = ["describe"]
