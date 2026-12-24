"""Describe a JSON Schema failure by field and rule.

The text is built from the operation's published schema only. It never repeats
the rejected value, nor a field name that the schema does not declare.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

_MAX_EXPECTED = 300
_MAX_FIELD = 200
# Keywords whose next schema path part is a name, not another keyword.
_NAMED = {"properties", "patternProperties", "dependentSchemas", "$defs", "definitions"}


def _schema_steps(error: ValidationError) -> tuple[set[str], bool]:
    """The declared fields on the way to the failure, and whether a field name failed."""
    declared: set[str] = set()
    names_failed = False
    path = iter(error.absolute_schema_path)
    for part in path:
        if part in _NAMED:
            name = next(path, None)
            if part == "properties" and isinstance(name, str):
                declared.add(name)
        elif part == "propertyNames":
            names_failed = True
    return declared, names_failed


def _field(error: ValidationError) -> str:
    declared, names_failed = _schema_steps(error)
    text = "arguments"
    for part in error.absolute_path:
        if isinstance(part, int):
            text += f"[{part}]"
        else:
            text += f".{part}" if part in declared else ".*"
    if len(text) > _MAX_FIELD:
        text = text[:_MAX_FIELD] + "..."
    return f"a field name in {text}" if names_failed else text


def _expected(error: ValidationError) -> str | None:
    """What the schema asks for, when it is short enough to help."""
    rule, wanted = error.validator, error.validator_value
    if rule == "required" and isinstance(error.instance, Mapping):
        wanted = [name for name in wanted if name not in error.instance]
    elif rule == "unevaluatedProperties" and wanted is False:
        return None  # the allowed fields can come from several subschemas
    elif rule == "additionalProperties" and wanted is False:
        if "patternProperties" in error.schema:
            return None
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


def first_failure(schema: Mapping[str, Any], value: Any) -> str | None:
    """Describe the first failure, or return None when the value is valid.

    Stops at the first one: a large value can fail in millions of places.
    """
    error = next(Draft202012Validator(schema).iter_errors(value), None)
    return None if error is None else describe(error)


__all__ = ["describe", "first_failure"]
