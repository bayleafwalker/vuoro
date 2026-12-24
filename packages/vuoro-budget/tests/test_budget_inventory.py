"""The spend-control inventory: an alert is never a hard cap, and unknown stays unknown."""

from __future__ import annotations

import copy
import json
from importlib.resources import files
from pathlib import Path

import pytest

from vuoro_budget.cli import main
from vuoro_budget.inventory import (
    CONTROL_TYPES,
    InventoryError,
    control_label,
    load_inventory,
    parse_inventory,
    render_markdown,
)

ROOT = Path(__file__).resolve().parents[3]
PACKAGED = json.loads(files("vuoro_budget").joinpath("spend-controls.json").read_text())


def evidence(about, *supports, **changes):
    return {"source": "s", "observed_on": "2026-12-23", "about": about, "supports": list(supports), "statement": "x",
            **changes}


CAP = {"mechanism": "flag", "currency": "USD", "overshoot_kind": "undocumented", "overshoot": "unknown"}


def document(**changes):
    row = {"id": "r", "provider": "p", "route": "x", "use": "in-use", "control_type": "alert", "scope": "account",
           "reporting_delay_seconds": None, "enforcement_delay_seconds": None, "configurable_controls": [],
           "attempt_cap": None, "bypass_paths": ["another key"], "unknowns": [],
           "evidence": [evidence("in-effect", "alert")]}
    return {"schema": "vuoro-spend-controls/v1", "rows": [{**row, **changes}]}


def test_only_an_enforced_cap_is_worded_as_a_hard_cap():
    labels = {t: control_label(t, "attempt") for t in CONTROL_TYPES}
    assert [t for t, label in labels.items() if "hard cap" in label] == ["enforced_cap"]
    assert labels["alert"] == "alert only, does not stop spend"
    with pytest.raises(InventoryError):
        control_label("soft_cap", "attempt")


@pytest.mark.parametrize("change", [
    {"control_type": "enforced_cap"},
    {"control_type": "quota"},
    {"control_type": "none"},
    {"configurable_controls": [{"id": "limit", "control_type": "enforced_cap", "scope": "project", "how": "a limit"}]},
    {"attempt_cap": CAP},
])
def test_alert_evidence_supports_nothing_but_an_alert(change):
    parse_inventory(document())
    with pytest.raises(InventoryError, match="without evidence of kind"):
        parse_inventory(document(**change))


def test_a_documented_capability_is_not_a_cap_in_effect():
    with pytest.raises(InventoryError, match="configured"):
        parse_inventory(document(control_type="enforced_cap", evidence=[evidence("in-effect", "enforcement")]))


def test_evidence_for_a_monthly_limit_does_not_support_an_attempt_cap():
    """The case an earlier version accepted: an email alert as a per-attempt cap on a route with a monthly limit."""
    changed = copy.deepcopy(PACKAGED)
    row = next(r for r in changed["rows"] if r["id"] == "anthropic-messages-api")
    row["attempt_cap"] = {**CAP, "mechanism": "email alert"}
    with pytest.raises(InventoryError, match="attempt-cap claims enforced_cap without evidence"):
        parse_inventory(changed)
    row["evidence"].append(evidence("attempt-cap", "alert", "enforcement"))
    with pytest.raises(InventoryError, match="only alerts"):
        parse_inventory(changed)


def test_configuration_of_another_control_does_not_put_a_cap_in_effect():
    limit = {"id": "limit", "control_type": "enforced_cap", "scope": "project", "how": "a limit"}
    with pytest.raises(InventoryError, match="configured"):
        parse_inventory(document(control_type="enforced_cap", configurable_controls=[limit], evidence=[
            evidence("in-effect", "enforcement"), evidence("limit", "enforcement", "configuration")]))


@pytest.mark.parametrize("change", [
    {"evidence": [evidence("somewhere", "alert")]},
    {"configurable_controls": [{"id": "attempt-cap", "control_type": "unknown", "scope": "s", "how": "h"}]},
    {"attempt_cap": {**CAP, "overshoot_kind": "none"}, "evidence": [
        evidence("in-effect", "alert"), evidence("attempt-cap", "enforcement")]},
    {"reporting_delay_seconds": 60, "evidence": [evidence("in-effect", "alert", "delay")]},
])
def test_evidence_must_be_about_something_the_row_has(change):
    with pytest.raises(InventoryError):
        parse_inventory(document(**change))


@pytest.mark.parametrize("change", [
    {"control_type": "unknown"}, {"reporting_delay_seconds": 60}, {"evidence": []}, {"bypass_paths": []},
    {"control_type": "soft_cap"},
    {"evidence": [evidence("in-effect", "alert", observed_on="recently")]},
])
def test_unsupported_or_undated_claims_are_refused(change):
    with pytest.raises(InventoryError):
        parse_inventory(document(**change))


def test_packaged_inventory_claims_no_cap_in_effect_and_covers_the_known_routes():
    rows = load_inventory().rows
    assert {"claude-code-headless", "claude-code-interactive", "claude-code-cloud", "codex-cli", "codex-cloud",
            "messages-api", "opencode-go", "proxy", "llama-swap"} <= {route for _, route in rows}
    # Caps that providers offer were not observed as configured here.
    assert not [key for key, row in rows.items() if row["control_type"] == "enforced_cap"]


def test_duplicate_routes_are_refused():
    twice = copy.deepcopy(PACKAGED)
    twice["rows"].append({**twice["rows"][0], "id": "other"})
    with pytest.raises(InventoryError, match="duplicate"):
        parse_inventory(twice)


def test_the_document_matches_the_data(capsys):
    assert main(["inventory"]) == 0
    printed = capsys.readouterr().out
    assert printed == render_markdown(load_inventory())
    text = (ROOT / "docs/operations/spend-controls.md").read_text()
    assert text.split("<!-- inventory:start -->\n")[1].split("<!-- inventory:end -->")[0] == printed


def test_cli_refuses_an_unsupported_claim(tmp_path, capsys):
    path = tmp_path / "controls.json"
    path.write_text(json.dumps(document(control_type="enforced_cap")))
    assert main(["inventory", "--file", str(path)]) == 2
    assert "without evidence" in capsys.readouterr().err
