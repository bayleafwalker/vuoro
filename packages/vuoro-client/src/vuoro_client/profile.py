"""Loading and validation for versioned Vuoro client profiles."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

PROFILE_SCHEMA_VERSION = "vuoro-client-profile/v1"
STRICT_PROFILE_SCHEMA_VERSION = "vuoro-client-profile/v2"
STRICT_TRANSPORT = "strict-transport/v1"


class ProfileError(ValueError):
    """A client profile could not be read or did not satisfy its contract."""


@dataclass(frozen=True)
class Profile:
    name: str
    endpoint: str
    credential_ref: str
    expected_environment: str | None = None


@dataclass(frozen=True)
class StrictProfile:
    """The choice of the strict transport for one target.

    It wraps a `Profile` instead of extending it, so that the default client
    cannot be started with it and silently use the /v1 routes.
    """

    target: Profile


def _profile_schema() -> dict[str, Any]:
    resource = files("vuoro_client").joinpath("profile.schema.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def _strict_profile_schema() -> dict[str, Any]:
    """Version 2 is version 1 plus the transport it selects."""
    schema = _profile_schema()
    schema["$id"] = "https://vuoro.dev/schemas/client-profile/v2"
    schema["properties"]["schema_version"] = {"const": STRICT_PROFILE_SCHEMA_VERSION}
    schema["properties"]["transport"] = {"const": STRICT_TRANSPORT}
    schema["required"].append("transport")
    return schema


def load_profile(path: str | Path) -> Profile:
    """Load and reduce a ``vuoro-client-profile/v1`` document."""
    return _load(path, _profile_schema())


def load_strict_profile(path: str | Path) -> StrictProfile:
    """Load a ``vuoro-client-profile/v2`` document, which names the strict transport."""
    return StrictProfile(_load(path, _strict_profile_schema()))


def _load(path: str | Path, schema: dict[str, Any]) -> Profile:
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProfileError(f"cannot read Vuoro client profile {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ProfileError(f"invalid JSON in Vuoro client profile {source}: {exc}") from exc

    errors = sorted(
        Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(raw),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        error = errors[0]
        location = ".".join(str(part) for part in error.absolute_path) or "<root>"
        raise ProfileError(f"invalid Vuoro client profile {source} at {location}: {error.message}")

    target = raw["target"]
    if target["environment_class"] == "production" and raw["production_endpoint_denied"]:
        raise ProfileError(f"invalid Vuoro client profile {source}: production target is denied by profile")
    return Profile(
        name=raw["id"], endpoint=target["endpoint"],
        credential_ref=raw["credential_ref"],
        expected_environment=target["environment_id"],
    )
