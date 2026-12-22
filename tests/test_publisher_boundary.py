"""Only the publisher may hold push authority (docs/architecture/publisher-boundary.md)."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import re
import tomllib

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
PUBLISHER = "vuoro-reconciler"
#: git verbs that write to a remote, and the broker capabilities that vend a
#: credential able to write to a repository or its pull requests.
WRITE_LITERALS = {
    "push", "send-pack", "repo.write", "repo.admin", "pr.manage", "pr.merge", "release.publish",
}
OTHER_PACKAGES = sorted(p.name for p in (ROOT / "packages").iterdir() if p.is_dir() and p.name != PUBLISHER)


def write_authority_uses(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            words = set(node.value.split()) if node.value.startswith(("git ", "credctl ")) else {node.value}
            found += sorted(words & WRITE_LITERALS)
        modules = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
        found += [m for m in modules if m.split(".")[0] == "vuoro_reconciler"]
    return found


@pytest.mark.parametrize("package", OTHER_PACKAGES)
def test_no_other_package_can_push_or_request_write_authority(package: str) -> None:
    offenders = {
        str(path.relative_to(ROOT)): uses
        for path in (ROOT / "packages" / package).glob("src/**/*.py")
        if (uses := write_authority_uses(path.read_text(encoding="utf-8")))
    }
    assert not offenders


@pytest.mark.parametrize("planted", [
    'subprocess.run(["git", "-C", root, "push", url, "HEAD"])',
    'os.system("git push origin main")',
    'run(["credctl", "exec", "repo.write", "--repository", r])',
    "from vuoro_reconciler.git_ops import push_branch",
    "import vuoro_reconciler",
])
def test_the_scan_detects_planted_write_authority(planted: str) -> None:
    assert write_authority_uses(planted)


def test_the_scan_finds_the_publisher_itself() -> None:
    source = (ROOT / "packages" / PUBLISHER / "src/vuoro_reconciler/git_ops.py").read_text(encoding="utf-8")
    assert "push" in write_authority_uses(source)


def test_no_package_or_image_brings_the_publisher_along() -> None:
    for package in OTHER_PACKAGES:
        project = tomllib.loads((ROOT / "packages" / package / "pyproject.toml").read_text())["project"]
        declared = [*project.get("dependencies", []), *sum(project.get("optional-dependencies", {}).values(), [])]
        assert not [d for d in declared if re.split(r"[^\w-]", d)[0].replace("_", "-") == PUBLISHER], package
    images = [ROOT / "Dockerfile", *ROOT.glob("packages/*/Dockerfile"), *ROOT.glob("deploy/**/Dockerfile*")]
    assert len(images) >= 2
    for image in images:
        text = image.read_text(encoding="utf-8")
        assert PUBLISHER not in text and not re.search(r"^COPY\s+(\./)?(packages/?|\.)\s", text, re.M), image


def test_workflows_running_candidate_code_hold_no_write_permission() -> None:
    """Write permission exists only where a tag or an operator starts the run."""
    writers = set()
    for path in sorted((ROOT / ".github/workflows").iterdir()):
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        granted = [flow.get("permissions"), *(job.get("permissions") for job in flow["jobs"].values())]
        assert flow.get("permissions") is not None, f"{path.name} inherits the repository default"
        assert not {"write-all"} & {g for g in granted if isinstance(g, str)}
        assert "git push" not in path.read_text(encoding="utf-8")
        writes = {k for g in granted if isinstance(g, dict) for k, v in g.items() if v == "write"}
        triggers = flow[True]
        if "pull_request_target" in triggers or "workflow_run" in triggers:
            pytest.fail(f"{path.name} runs with elevated authority on an untrusted event")
        if writes & {"contents", "packages", "pull-requests", "actions"}:
            writers.add(path.name)
            assert "pull_request" not in triggers and "branches" not in (triggers.get("push") or {}), path.name
    assert writers == {
        "publish-contracts.yaml", "publish-lane-service-image.yaml",
        "publish-python-packages.yaml", "publish-service-image.yaml",
    }


def test_both_refusing_entrypoints_name_the_same_credentials() -> None:
    def load(name: str, path: str):
        spec = importlib.util.spec_from_file_location(name, ROOT / path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    runner = load("verification_profile_boundary", "scripts/verification_profile.py")
    worker = load("vuoro_worker_cli_boundary", "packages/vuoro-worker/src/vuoro_worker/cli.py")
    assert runner.WRITE_CREDENTIALS == worker.REPOSITORY_WRITE_CREDENTIALS
