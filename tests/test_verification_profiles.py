"""Named verification profiles: superset order, escalation, and refusals.

The end-to-end cases build a small repository whose `main` holds the policy
and whose candidate branch tries to obtain a cheaper gate than it is owed.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("verification_profile", ROOT / "scripts/verification_profile.py")
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)

POLICY = json.loads((ROOT / vp.POLICY_PATH).read_text())
MANIFEST = json.loads((ROOT / vp.MANIFEST_PATH).read_text())
CI = yaml.safe_load((ROOT / POLICY["workflow"]).read_text())
JOB_STEPS = [s for s in CI["jobs"][POLICY["job"]]["steps"] if "run" in s]
PROFILES = POLICY["profiles"]
CHEAPER = PROFILES[:-1]


def names(profile: str, changed: list[str]) -> list[str]:
    return [s["name"] for s in vp.select_steps(profile, changed, POLICY, CI)]


def test_every_label_names_a_real_uniquely_named_step() -> None:
    present = [s.get("name") for s in JOB_STEPS]
    assert None not in present and len(present) == len(set(present))
    assert set(POLICY["steps"]) | set(POLICY["setup"]) <= set(present)
    assert {label["profile"] for label in POLICY["steps"].values()} <= set(PROFILES)


@pytest.mark.parametrize("changed", [
    ["packages/vuoro-client/src/x.py"], ["packages/vuoro-knowledge/src/x.py", "docs/a.md"], ["tests/x.py"],
])
def test_each_profile_is_a_superset_of_the_one_before_it(changed: list[str]) -> None:
    selected = [set(names(profile, changed)) for profile in PROFILES]
    assert all(low <= high for low, high in zip(selected, selected[1:]))
    # Strictly more is checked at each boundary, so no two names are aliases.
    assert all(low < high for low, high in zip(selected, selected[1:]))
    assert names(vp.FULL, changed) == [s["name"] for s in JOB_STEPS]


def test_focused_runs_the_changed_package_and_no_other() -> None:
    selected = names(vp.FOCUSED, ["packages/vuoro-knowledge/src/x.py"])
    assert "Test vuoro-knowledge" in selected
    assert not {"Test vuoro-client", "Test vuoro-service"} & set(selected)


def test_an_undeclared_step_runs_only_in_repository_full() -> None:
    workflow = {"jobs": {POLICY["job"]: {"steps": [{"name": "brand new gate", "run": "true"}]}}}
    picked = [[s["name"] for s in vp.select_steps(p, ["docs/a.md"], POLICY, workflow)] for p in PROFILES]
    assert picked == [[], [], [], ["brand new gate"]]


def test_pull_requests_still_run_every_job_unconditionally() -> None:
    """Main loses no coverage: no path filter, no conditional job or step."""
    for path in [POLICY["workflow"], *POLICY["hosted_only_workflows"]]:
        flow = yaml.safe_load((ROOT / path).read_text())
        triggers = flow[True]  # YAML 1.1 reads the key `on` as a boolean
        assert triggers["pull_request"] is None and triggers["push"] == {"branches": ["main"]}
        assert not [name for name, job in flow["jobs"].items() if "if" in job]
    assert not [s["name"] for s in JOB_STEPS if "if" in s or "continue-on-error" in s]


def test_the_hosted_workflow_reuses_the_pull_request_workflows() -> None:
    flow = yaml.safe_load((ROOT / ".github/workflows/verification-profile.yml").read_text())
    called = {job["uses"] for job in flow["jobs"].values() if "uses" in job}
    assert called == {f"./{path}" for path in [POLICY["workflow"], *POLICY["hosted_only_workflows"]]}
    assert flow["permissions"] == {"contents": "read"}
    assert flow[True]["workflow_dispatch"]["inputs"]["profile"]["options"] == PROFILES


def _concrete(pattern: str) -> str:
    return pattern.replace("**", "some/file.py")


@pytest.mark.parametrize("requested", CHEAPER)
@pytest.mark.parametrize("pattern", sorted(
    {p for s in MANIFEST["risk_surfaces"] if s["required_on_change"] for p in s["paths"]}
    | set(MANIFEST["hybrid"]["protected_paths"]) | set(POLICY["escalate_paths"])
))
def test_a_risk_path_gets_the_full_gate_whatever_was_requested(requested: str, pattern: str) -> None:
    profile, reasons = vp.select_profile(requested, ["docs/a.md", _concrete(pattern)], POLICY, MANIFEST)
    assert profile == vp.FULL and any(_concrete(pattern) in r for r in reasons)


def test_uncovered_and_empty_changes_are_not_narrowed() -> None:
    assert vp.select_profile(vp.FOCUSED, ["docs/a.md"], POLICY, MANIFEST) == (vp.FOCUSED, [])
    assert vp.select_profile(vp.FOCUSED, ["docs/a.md", "tests/x.py"], POLICY, MANIFEST)[0] == vp.BROAD
    assert vp.select_profile(vp.FOCUSED, [], POLICY, MANIFEST)[0] == vp.FULL
    with pytest.raises(vp.Refused):
        vp.select_profile("focused-only", ["docs/a.md"], POLICY, MANIFEST)


# -- end to end against a real repository -----------------------------------

MINI_POLICY = {
    "workflow": "ci.yml", "job": "test", "hosted_only_workflows": [], "profiles": PROFILES,
    "setup": {"prepare": {"hosted_only": False}},
    "steps": {
        "focused": {"profile": "worker-focused", "paths": ["docs/**"]},
        "review": {"profile": "candidate-review"},
        "broad": {"profile": "integration-broad"},
    },
    "escalate_paths": [".github/**"],
}
MINI_MANIFEST = {
    "risk_surfaces": [{"id": "authority", "paths": ["core/**"], "required_on_change": True}],
    "hybrid": {"protected_paths": ["vuoro.dispatch.json"]},
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-C", str(root), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in vp.WRITE_CREDENTIALS + ("GITHUB_ACTIONS",):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-qb", "main")
    steps = [{"uses": "actions/checkout@v4"}] + [
        {"name": n, "run": f"echo {n} >> \"$TRACE\"\n" + ("test ! -e docs/broken" if n == "review" else "")}
        for n in ("prepare", "focused", "review", "broad", "released")
    ]
    _commit(root, {
        vp.POLICY_PATH: json.dumps(MINI_POLICY), vp.MANIFEST_PATH: json.dumps(MINI_MANIFEST),
        "ci.yml": yaml.safe_dump({"jobs": {"test": {"steps": steps}, "images": {}}}), "core/a.py": "a = 1\n",
    })
    _git(root, "switch", "-qc", "candidate")
    monkeypatch.setenv("TRACE", str(tmp_path / "trace"))
    return root


def _run(root: Path, profile: str) -> tuple[int, list[str], dict]:
    trace, receipt = root.parent / "trace", root.parent / "receipt.json"
    code = vp.main(["run", profile, "--root", str(root), "--policy-ref", "main", "--receipt", str(receipt)])
    ran = trace.read_text().split() if trace.exists() else []
    return code, ran, json.loads(receipt.read_text()) if receipt.exists() else {}


@pytest.mark.parametrize(("profile", "expected"), [
    ("worker-focused", ["prepare", "focused"]),
    ("candidate-review", ["prepare", "focused", "review"]),
    ("integration-broad", ["prepare", "focused", "review", "broad"]),
])
def test_each_cheaper_profile_is_separately_invocable(repo: Path, profile: str, expected: list[str]) -> None:
    _commit(repo, {"docs/a.md": "a"})
    code, ran, receipt = _run(repo, profile)
    assert (code, ran, receipt["status"]) == (0, expected, "passed")
    assert receipt["candidate_tree"] == _git(repo, "rev-parse", "HEAD^{tree}")


def test_repository_full_never_reports_a_plain_pass_outside_the_host(repo: Path) -> None:
    _commit(repo, {"docs/a.md": "a"})
    code, ran, receipt = _run(repo, vp.FULL)
    assert ran == ["prepare", "focused", "review", "broad", "released"]
    assert (code, receipt["status"]) == (3, "incomplete-hosted-jobs-remain")
    assert receipt["hosted_jobs_not_run_here"] == ["images"]


def test_a_candidate_cannot_relabel_itself_into_a_cheaper_gate(repo: Path) -> None:
    lax = {**MINI_POLICY, "escalate_paths": []}
    tame = {**MINI_MANIFEST, "risk_surfaces": [], "hybrid": {"protected_paths": []}}
    _commit(repo, {"core/a.py": "a = 2\n", vp.POLICY_PATH: json.dumps(lax), vp.MANIFEST_PATH: json.dumps(tame)})
    code, ran, receipt = _run(repo, vp.FOCUSED)
    assert receipt["profile"] == vp.FULL and "released" in ran and code == 3


def test_moving_a_risk_file_elsewhere_still_escalates(repo: Path) -> None:
    (repo / "docs").mkdir()
    _git(repo, "mv", "core/a.py", "docs/a.py")
    _git(repo, "commit", "-qm", "move")
    assert vp.resolve(repo, vp.FOCUSED, "main")[0]["profile"] == vp.FULL


def test_an_earlier_risk_commit_is_not_hidden_by_a_later_harmless_one(repo: Path) -> None:
    _commit(repo, {"core/a.py": "a = 3\n"})
    _commit(repo, {"docs/a.md": "a"})
    assert vp.resolve(repo, vp.FOCUSED, "main")[0]["profile"] == vp.FULL


def test_a_stale_base_is_recorded(repo: Path) -> None:
    _commit(repo, {"docs/a.md": "a"})
    assert vp.resolve(repo, vp.FOCUSED, "main")[0]["stale_base"] is False
    _git(repo, "switch", "-q", "main")
    _commit(repo, {"docs/other.md": "b"})
    _git(repo, "switch", "-q", "candidate")
    plan = vp.resolve(repo, vp.FOCUSED, "main")[0]
    assert plan["stale_base"] is True and plan["changed_paths"] == ["docs/a.md"]


def test_a_failing_step_stops_the_profile_as_a_candidate_failure(repo: Path) -> None:
    _commit(repo, {"docs/broken": ""})
    code, ran, receipt = _run(repo, "integration-broad")
    assert (code, receipt["status"]) == (1, "candidate-failure") and "broad" not in ran


def test_a_preparation_failure_is_not_blamed_on_the_candidate(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit(repo, {"docs/a.md": "a"})
    monkeypatch.setenv("TRACE", "/nonexistent/trace")
    code, _, receipt = _run(repo, vp.FOCUSED)
    assert (code, receipt["status"]) == (4, "infrastructure-failure")


def test_a_dirty_checkout_is_refused(repo: Path) -> None:
    _commit(repo, {"docs/a.md": "a"})
    (repo / "docs/a.md").write_text("edited")
    assert _run(repo, vp.FOCUSED) == (2, [], {})


@pytest.mark.parametrize("name", vp.WRITE_CREDENTIALS)
def test_a_write_credential_stops_the_run_before_any_candidate_code(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    _commit(repo, {"docs/a.md": "a"})
    monkeypatch.setenv(name, "secret-value")
    assert _run(repo, vp.FOCUSED) == (2, [], {})
    captured = capsys.readouterr()
    assert name in captured.err and "secret-value" not in captured.err + captured.out


def test_ambient_git_and_agent_credentials_do_not_reach_a_step(tmp_path: Path) -> None:
    env = vp.step_environment(
        {"PATH": "/bin", "SSH_AUTH_SOCK": "/a", "DBUS_SESSION_BUS_ADDRESS": "b", "GIT_CONFIG_COUNT": "1"},
        {"VUORO_PG_BIN": "/pg"}, str(tmp_path),
    )
    assert not {"SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS", "GIT_CONFIG_COUNT"} & set(env)
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null" and env["VUORO_PG_BIN"] == "/pg"
    assert not Path(env["GH_CONFIG_DIR"]).exists()
