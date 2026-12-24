"""Schema failures name the field and the rule, never what the caller sent."""
from __future__ import annotations

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
import pytest

from vuoro_service.schema_errors import describe

TYPED = "typed-by-caller-73"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name"],
    "properties": {
        "name": {"type": "string", "maxLength": 5, "pattern": "^[a-z]+$"},
        "count": {"type": "integer", "minimum": 1},
        "mode": {"enum": ["read", "write"]},
        "kind": {"const": "note"},
        "tags": {"type": "array", "uniqueItems": True, "items": {"type": "integer"}},
        "labels": {"type": "object", "additionalProperties": {"type": "integer"},
                   "propertyNames": {"pattern": "^[a-z-]+$"}},
        "inner": {"$ref": "#/$defs/inner"},
        "choice": {"anyOf": [{"type": "integer"}, {"type": "boolean"}]},
        "properties": {"type": "object", "properties": {"deep": {"type": "null"}}},
        "closed": {"type": "object", "unevaluatedProperties": False},
        "never": {"not": {"type": "string"}},
        "long": {"enum": ["x" * 400]},
        "gone": False,
    },
    "$defs": {"inner": {"type": "object", "properties": {"value": {"type": "boolean"}}}},
}


@pytest.mark.parametrize("arguments,expected", [
    (TYPED, 'arguments does not satisfy the schema rule type: "object"'),
    ({}, 'arguments does not satisfy the schema rule required: ["name"]'),
    ({"name": 7, "count": 1}, 'arguments.name does not satisfy the schema rule type: "string"'),
    ({"name": "a", "count": TYPED}, 'arguments.count does not satisfy the schema rule type: "integer"'),
    ({"name": "a", "count": -73}, "arguments.count does not satisfy the schema rule minimum: 1"),
    ({"name": "a", "mode": TYPED}, 'arguments.mode does not satisfy the schema rule enum: ["read", "write"]'),
    ({"name": "a", "kind": TYPED}, 'arguments.kind does not satisfy the schema rule const: "note"'),
    ({"name": "a", "tags": [1, TYPED]}, 'arguments.tags[1] does not satisfy the schema rule type: "integer"'),
    ({"name": "a", "tags": [73, 73]}, "arguments.tags does not satisfy the schema rule uniqueItems: true"),
    ({"name": "a", "labels": {"typed-by-caller": "x"}},
     'arguments.labels.* does not satisfy the schema rule type: "integer"'),
    ({"name": "a", "labels": {TYPED: 1}},
     'arguments.labels does not satisfy the schema rule pattern: "^[a-z-]+$"'),
    ({"name": "a", "inner": {"value": TYPED}},
     'arguments.inner.value does not satisfy the schema rule type: "boolean"'),
    ({"name": "a", "properties": {"deep": TYPED}},
     'arguments.properties.deep does not satisfy the schema rule type: "null"'),
    ({"name": "a", "closed": {TYPED: 1}},
     "arguments.closed does not satisfy the schema rule unevaluatedProperties: allowed fields []"),
    ({"name": "a", "never": TYPED}, "arguments.never does not satisfy the schema rule not"),
    ({"name": "a", "gone": TYPED}, "arguments contains a value that is not allowed"),
    ({"name": "a", "long": TYPED}, "arguments.long does not satisfy the schema rule enum"),
])
def test_the_message_comes_from_the_schema(arguments, expected):
    Draft202012Validator.check_schema(SCHEMA)
    assert describe(best_match(Draft202012Validator(SCHEMA).iter_errors(arguments))) == expected


def test_an_undeclared_field_is_not_named_but_the_allowed_ones_are():
    text = describe(best_match(Draft202012Validator(SCHEMA).iter_errors({"name": "a", TYPED: 1})))
    assert TYPED not in text
    assert text.startswith("arguments does not satisfy the schema rule additionalProperties: allowed fields [")
    assert '"count"' in text


def test_every_branch_of_a_choice_stays_free_of_the_value():
    text = describe(best_match(Draft202012Validator(SCHEMA).iter_errors({"name": "a", "choice": TYPED})))
    assert text.startswith("arguments.choice does not satisfy the schema rule ") and TYPED not in text
