"""Schema failures name the field and the rule, never what the caller sent."""
from __future__ import annotations

from jsonschema import Draft202012Validator
import pytest

from vuoro_service.schema_errors import first_failure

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
    ({"count": 1, "mode": "read"}, 'arguments does not satisfy the schema rule required: ["name"]'),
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
     'a field name in arguments.labels does not satisfy the schema rule pattern: "^[a-z-]+$"'),
    ({"name": "a", "inner": {"value": TYPED}},
     'arguments.inner.value does not satisfy the schema rule type: "boolean"'),
    ({"name": "a", "properties": {"deep": TYPED}},
     'arguments.properties.deep does not satisfy the schema rule type: "null"'),
    ({"name": "a", "closed": {TYPED: 1}},
     "arguments.closed does not satisfy the schema rule unevaluatedProperties"),
    ({"name": "a", "never": TYPED}, "arguments.never does not satisfy the schema rule not"),
    ({"name": "a", "gone": TYPED}, "arguments contains a value that is not allowed"),
    ({"name": "a", "long": TYPED}, "arguments.long does not satisfy the schema rule enum"),
])
def test_the_message_comes_from_the_schema(arguments, expected):
    Draft202012Validator.check_schema(SCHEMA)
    assert first_failure(SCHEMA, arguments) == expected


def test_an_undeclared_field_is_not_named_but_the_allowed_ones_are():
    text = first_failure(SCHEMA, {"name": "a", TYPED: 1})
    assert TYPED not in text
    assert text.startswith("arguments does not satisfy the schema rule additionalProperties: allowed fields [")
    assert '"count"' in text


def test_every_branch_of_a_choice_stays_free_of_the_value():
    text = first_failure(SCHEMA, {"name": "a", "choice": TYPED})
    assert text.startswith("arguments.choice does not satisfy the schema rule ") and TYPED not in text


def test_only_the_missing_fields_are_listed():
    schema = {"type": "object", "required": ["one", "two"]}
    assert first_failure(schema, {"one": 1}) == 'arguments does not satisfy the schema rule required: ["two"]'


def test_allowed_fields_are_not_listed_when_patterns_allow_more():
    schema = {"properties": {"name": {}}, "patternProperties": {"^x-": {}}, "additionalProperties": False}
    assert first_failure(schema, {TYPED: 1}) == "arguments does not satisfy the schema rule additionalProperties"


def test_a_field_called_property_names_is_an_ordinary_field():
    schema = {"properties": {"propertyNames": {"type": "integer"}}}
    assert first_failure(schema, {"propertyNames": TYPED}) == (
        'arguments.propertyNames does not satisfy the schema rule type: "integer"')


def test_a_deep_path_is_shortened():
    schema = {"properties": {"child": {"$ref": "#"}, "leaf": {"type": "integer"}}}
    value = {"leaf": TYPED}
    for _ in range(60):
        value = {"child": value}
    text = first_failure(schema, value)
    assert len(text) < 300 and "..." in text and TYPED not in text


def test_the_first_failure_in_schema_order_is_reported():
    schema = {"properties": {"name": {"type": "string"}}, "required": ["other"]}
    assert first_failure(schema, {"name": 7}).startswith("arguments.name does not")


def test_validation_stops_at_the_first_failure():
    class Values(list):
        read = 0

        def __getitem__(self, index):
            Values.read += 1
            return super().__getitem__(index)

    first_failure({"items": {"type": "string"}}, Values([1] * 1000))
    assert Values.read == 1


def test_a_valid_value_has_no_failure():
    assert first_failure(SCHEMA, {"name": "a"}) is None
