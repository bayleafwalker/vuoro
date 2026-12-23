"""Typed references with tenant and repository scope.

Formats come from formats/domain.schema.json, generated from
contracts/domain. This module adds the rules a schema cannot state.
"""
from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from importlib import resources
import json
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from .errors import ContractError
from .profile import validate_bundle


@cache
def _domain_schemas() -> tuple[dict[str, Any], Registry]:
    bundle = json.loads(resources.files(__package__).joinpath("formats", "domain.schema.json")
                        .read_text(encoding="utf-8"))
    validate_bundle(bundle)
    schemas = {item["$id"]: item for item in bundle["$defs"].values()}
    return schemas, Registry().with_resources(
        (name, Resource.from_contents(schema)) for name, schema in schemas.items())


@cache
def _validator(name: str) -> Draft202012Validator:
    schemas, registry = _domain_schemas()
    if name + ".json" not in schemas:
        raise ContractError("schema_profile")
    return Draft202012Validator(schemas[name + ".json"], registry=registry)


def check_domain_value(name: str, value: Any) -> Any:
    """Validate ``value`` against one generated domain type, unchanged."""
    if not _validator(name).is_valid(value):
        raise ContractError("schema_value")
    return value


_KINDS = {
    "work-item": "WorkItemRef", "operator-request": "OperatorRequestRef", "run": "RunRef",
    "sprintctl-event": "SprintctlEventRef", "sprintctl-record": "SprintctlRecordRef",
    "auditctl-event": "AuditctlEventRef", "artifact": "ArtifactRef", "provider-reference": "ProviderRef",
}


def check_reference(value: Any, *, kind: str, scope: Mapping[str, Any]) -> Any:
    """Accept only a reference of ``kind`` inside ``scope``.

    ``scope`` must come from the authenticated request, not from the reference.
    """
    if kind not in _KINDS:
        raise ContractError("reference_kind")
    check_domain_value("Scope", scope)
    if not isinstance(value, Mapping) or value.get("kind") != kind:
        raise ContractError("reference_kind")
    check_domain_value(_KINDS[kind], value)
    if value["scope"] != scope:
        raise ContractError("reference_scope")
    return value


def check_attempt(value: Any, *, scope: Mapping[str, Any]) -> Any:
    """Accept one work attempt whose references all lie inside ``scope``."""
    check_domain_value("WorkAttempt", value)
    check_reference(value["work"], kind="work-item", scope=scope)
    check_reference(value["run"], kind="run", scope=scope)
    if value["predecessor"] is not None:
        check_reference(value["predecessor"], kind="run", scope=scope)
        if value["predecessor"] == value["run"]:
            raise ContractError("continuation")
    return value


def check_continuation(previous: Any, following: Any, *, scope: Mapping[str, Any]) -> Any:
    """Accept ``following`` as a continuation: same work, new run, named predecessor.

    The harness may change. The work owner still decides whether the
    predecessor is eligible, and only it can see a run reused further back
    than ``previous``.
    """
    check_attempt(previous, scope=scope)
    check_attempt(following, scope=scope)
    # check_attempt refuses a run that names itself, so the run is a new one.
    if (following["work"] != previous["work"] or following["predecessor"] != previous["run"]
            or following["run"] == previous["predecessor"]):
        raise ContractError("continuation")
    return following
