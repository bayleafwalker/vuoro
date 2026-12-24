"""Spend-control inventory: one row per provider and execution route.

The loader refuses a control claim that its evidence does not support. Evidence
names the one control it is about, so proof of a monthly limit cannot carry a
claim about a per-attempt cap. An alert never supports a cap or a quota.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from typing import Any

SCHEMA = "vuoro-spend-controls/v1"
#: Control type -> the evidence kind that alone can support it.
CONTROL_EVIDENCE = {"enforced_cap": "enforcement", "quota": "quota", "alert": "alert", "none": "absence"}
CONTROL_TYPES = (*CONTROL_EVIDENCE, "unknown")
EVIDENCE_KINDS = {*CONTROL_EVIDENCE.values(), "configuration", "delay", "use"}
#: What evidence can be about, besides the ids of a row's configurable controls.
ROUTE, IN_EFFECT, ATTEMPT_CAP = "route", "in-effect", "attempt-cap"
#: How far spend can pass a per-attempt cap: for a time, by requests already admitted, or not documented.
#: Only the first can be turned into an amount.
OVERSHOOT_KINDS = ("time", "requests", "undocumented")
USE_STATES = ("in-use", "code-only", "not-evidenced")

_ROW_KEYS = {"id", "provider", "route", "use", "control_type", "scope", "reporting_delay_seconds",
             "enforcement_delay_seconds", "configurable_controls", "attempt_cap", "bypass_paths", "unknowns",
             "evidence"}
_LABELS = {
    "quota": "usage quota, not a money cap",
    "alert": "alert only, does not stop spend",
    "none": "no spend control",
    "unknown": "control unknown",
}


class InventoryError(ValueError):
    """The inventory claims something its evidence does not support, or is malformed."""


def control_label(control_type: str, scope: str | None) -> str:
    """The only place a control is turned into words. Only ``enforced_cap`` may read as a hard cap."""
    if control_type == "enforced_cap":
        return f"hard cap ({scope})"
    if control_type not in _LABELS:
        raise InventoryError(f"unknown control type {control_type!r}")
    return _LABELS[control_type]


@dataclass(frozen=True)
class Inventory:
    rows: Mapping[tuple[str, str], Mapping[str, Any]]
    digest: str

    def get(self, provider: str, route: str) -> Mapping[str, Any] | None:
        return self.rows.get((provider, route))


def _need(ok: Any, message: str) -> None:
    if not ok:
        raise InventoryError(message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _seconds(value: Any) -> bool:
    return value is None or (type(value) is int and value >= 0)


def parse_inventory(document: Mapping[str, Any]) -> Inventory:
    _need(isinstance(document, Mapping) and set(document) == {"schema", "rows"} and document["schema"] == SCHEMA,
          f"inventory must be a {SCHEMA} document")
    rows: dict[tuple[str, str], Mapping[str, Any]] = {}
    ids: set[str] = set()
    for row in document["rows"]:
        _need(isinstance(row, Mapping) and set(row) == _ROW_KEYS, f"row keys must be exactly {sorted(_ROW_KEYS)}")
        name = row["id"]
        _need(_text(name) and _text(row["provider"]) and _text(row["route"]) and _text(row["scope"]),
              "id, provider, route and scope must be text")
        _need(row["use"] in USE_STATES, f"{name}: use must be one of {USE_STATES}")
        _need(_seconds(row["reporting_delay_seconds"]) and _seconds(row["enforcement_delay_seconds"]),
              f"{name}: delays are whole seconds or null for unknown")
        for key in ("bypass_paths", "unknowns"):
            _need(isinstance(row[key], list) and all(map(_text, row[key])), f"{name}: {key} must be a list of text")
        _need(row["bypass_paths"], f"{name}: name at least one bypass path, or say it was not checked")

        controls = row["configurable_controls"]
        for control in controls:
            _need(isinstance(control, Mapping) and set(control) == {"id", "control_type", "scope", "how"}
                  and all(map(_text, (control["id"], control["scope"], control["how"]))),
                  f"{name}: malformed configurable control")
        control_ids = [control["id"] for control in controls]
        _need(len({*control_ids, ROUTE, IN_EFFECT, ATTEMPT_CAP}) == len(control_ids) + 3,
              f"{name}: configurable control ids must be unique and not reserved")
        kinds: dict[str, set[str]] = {about: set() for about in (ROUTE, IN_EFFECT, ATTEMPT_CAP, *control_ids)}
        _need(isinstance(row["evidence"], list) and row["evidence"], f"{name}: evidence is required")
        for item in row["evidence"]:
            _need(isinstance(item, Mapping) and set(item) == {"source", "observed_on", "about", "supports", "statement"}
                  and _text(item["source"]) and _text(item["statement"]), f"{name}: malformed evidence")
            try:
                date.fromisoformat(item["observed_on"])
            except (TypeError, ValueError):
                raise InventoryError(f"{name}: evidence needs an ISO observed_on date") from None
            _need(isinstance(item["supports"], list) and set(item["supports"]) <= EVIDENCE_KINDS,
                  f"{name}: evidence supports must be drawn from {sorted(EVIDENCE_KINDS)}")
            _need(isinstance(item["about"], str) and item["about"] in kinds,
                  f"{name}: evidence is about {item['about']!r}, which this row does not have")
            kinds[item["about"]] |= set(item["supports"])

        def supported(control: Any, about: str) -> None:
            _need(control in CONTROL_TYPES, f"{name}: {about} has an unknown control type {control!r}")
            need = CONTROL_EVIDENCE.get(control)
            _need(need is None or need in kinds[about],
                  f"{name}: {about} claims {control} without evidence of kind {need!r}")
            _need(control != "enforced_cap" or not kinds[about] & {"alert", "absence"},
                  f"{name}: {about} claims a cap, but its own evidence says it only alerts or does not exist")

        supported(row["control_type"], IN_EFFECT)
        # A documented capability is not a configured one.
        _need(row["control_type"] != "enforced_cap" or "configuration" in kinds[IN_EFFECT],
              f"{name}: an enforced cap in effect needs evidence that it is configured")
        _need(row["control_type"] != "unknown" or row["unknowns"], f"{name}: say what is unknown")
        for control in controls:
            supported(control["control_type"], control["id"])
        cap = row["attempt_cap"]
        if cap is not None:
            _need(isinstance(cap, Mapping) and set(cap) == {"mechanism", "currency", "overshoot_kind", "overshoot"}
                  and all(map(_text, cap.values())), f"{name}: malformed attempt_cap")
            _need(cap["overshoot_kind"] in OVERSHOOT_KINDS, f"{name}: overshoot_kind must be one of {OVERSHOOT_KINDS}")
            supported("enforced_cap", ATTEMPT_CAP)
        for key, about in (("reporting_delay_seconds", ROUTE), ("enforcement_delay_seconds", IN_EFFECT)):
            _need(row[key] is None or "delay" in kinds[about],
                  f"{name}: {key} needs evidence of kind 'delay' about {about}")

        key = (row["provider"], row["route"])
        _need(key not in rows and name not in ids, f"{name}: duplicate id or provider and route")
        rows[key] = row
        ids.add(name)
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return Inventory(rows, hashlib.sha256(canonical.encode()).hexdigest())


def load_inventory(text: str | None = None) -> Inventory:
    """Parse the packaged inventory, or a deployment's own document."""
    if text is None:
        text = files(__package__).joinpath("spend-controls.json").read_text(encoding="utf-8")
    return parse_inventory(json.loads(text))


def _delay(value: int | None) -> str:
    if value is None:
        return "unknown"
    return f"up to {value // 3600} h" if value and value % 3600 == 0 else f"up to {value} s"


def render_markdown(inventory: Inventory) -> str:
    """The table and per-route notes embedded in docs/operations/spend-controls.md."""
    lines = ["| Provider | Route | Use | Control in effect | Scope | Reporting delay | Per-attempt cap available |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in inventory.rows.values():
        lines.append("| " + " | ".join((
            row["provider"], row["route"], row["use"], control_label(row["control_type"], row["scope"]),
            row["scope"], _delay(row["reporting_delay_seconds"]),
            row["attempt_cap"]["mechanism"] if row["attempt_cap"] else "none known")) + " |")
    for row in inventory.rows.values():
        lines += ["", f"### {row['provider']}: {row['route']}", ""]
        for control in row["configurable_controls"]:
            label = control_label(control["control_type"], control["scope"])
            lines.append(f"- Can be configured (`{control['id']}`): {label}. "
                         f"{control['how']}")
        if row["attempt_cap"]:
            lines.append(f"- Overshoot of the per-attempt cap: {row['attempt_cap']['overshoot']}")
        lines += [f"- Bypass: {path}" for path in row["bypass_paths"]]
        lines += [f"- Unknown: {gap}" for gap in row["unknowns"]]
        lines += [f"- Evidence ({item['observed_on']}, about {item['about']}): {item['statement']} "
                  f"Source: {item['source']}"
                  for item in row["evidence"]]
    return "\n".join(lines) + "\n"
