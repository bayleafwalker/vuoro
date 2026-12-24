"""Only the publisher may hold push authority (docs/architecture/publisher-boundary.md)."""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import re
import tomllib

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
PUBLISHER = "vuoro-reconciler"
#: How this estate writes to a forge: git, the gh CLI, a broker capability, or
#: the publisher package itself. Matched on strings and on joined argv lists.
WRITE_TEXT = re.compile(
    r"\bgit\b.*\b(push|send-pack)\b"
    r"|\bgh\s+(pr|api|release|workflow|repo)\b"
    r"|\b(repo\.(write|admin|create|delete)|pr\.(manage|merge)|release\.publish)\b"
    r"|\bvuoro[-_]reconciler\b", re.S)
WRITE_ROUTE = re.compile(r"/(pulls|git/refs|contents|merges)\b")
WRITE_VERBS = {"post", "put", "patch"}
OTHER_PACKAGES = sorted(p.name for p in (ROOT / "packages").iterdir() if p.is_dir() and p.name != PUBLISHER)


def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def write_authority_uses(source: str) -> list[str]:
    """Accidental write authority. A lint, not a proof: indirection evades it."""
    tree = ast.parse(source)
    prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}  # docstrings
    found = []
    for node in ast.walk(tree):
        texts: list[str] = []
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            texts = [node.value]
        elif isinstance(node, (ast.List, ast.Tuple)):
            texts = [" ".join(_strings(node))]
        elif isinstance(node, ast.Import):
            texts = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            texts = [node.module or ""]
        elif isinstance(node, ast.Call):
            verb = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            strings = _strings(node)
            if WRITE_VERBS & {verb.lower(), *(s.lower() for s in strings)}:
                found += [s for s in strings if WRITE_ROUTE.search(s)]
        found += [text for text in texts if WRITE_TEXT.search(text)]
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
    'os.system("cd /r && git push origin main")',
    'os.system("/usr/bin/git push origin main")',
    'run(["credctl", "exec", "repo.write", "--repository", r])',
    'os.system("env X=1 credctl exec repo.write -- true")',
    'subprocess.run(["gh", "pr", "create", "--fill"])',
    'os.system("gh pr create --fill")',
    'run(["gh", "api", "-X", "POST", "repos/o/r/pulls"])',
    'httpx.post("https://api.github.com/repos/o/r/pulls", json={})',
    'Request("https://api.github.com/repos/o/r/git/refs", method="POST")',
    "from vuoro_reconciler.git_ops import push_branch",
    "import vuoro_reconciler",
    'importlib.import_module("vuoro_reconciler.git_ops")',
    'run([sys.executable, "-m", "vuoro_reconciler.cli"])',
    'run(["vuoro-reconciler", "run"])',
])
def test_the_scan_detects_planted_write_authority(planted: str) -> None:
    assert write_authority_uses(planted)


def test_the_scan_finds_the_publisher_itself() -> None:
    source = (ROOT / "packages" / PUBLISHER / "src/vuoro_reconciler/git_ops.py").read_text(encoding="utf-8")
    assert any("push" in use for use in write_authority_uses(source))


@pytest.mark.parametrize("innocent", [
    '"""Never runs git push; vuoro-reconciler does."""',
    'client.get("https://api.github.com/repos/o/r/pulls")',
    'run([git, "ls-remote", "--refs", remote])',
])
def test_the_scan_leaves_reads_and_prose_alone(innocent: str) -> None:
    assert not write_authority_uses(innocent)


def image_copies_publisher(dockerfile: str) -> list[str]:
    """Instructions that would bring the publisher, or all packages, into an image."""
    found = []
    for line in re.sub(r"\\\n", " ", dockerfile).splitlines():
        words = line.split("#", 1)[0].split(None, 1)
        if len(words) < 2:
            continue
        verb, rest = words[0].upper(), re.sub(r"--\S+\s+", "", words[1])
        if re.search(r"vuoro[-_]reconciler", rest):
            found.append(line)
        elif verb in {"COPY", "ADD"} and "--from=" not in words[1]:
            sources = [w for w in re.split(r"[\s\[\],\"]+", rest) if w][:-1]
            wide = {s.removeprefix("./").rstrip("/") for s in sources}
            if any(s in {"", ".", "*", "packages"} or re.match(r"packages/[^/]*\*", s) for s in wide):
                found.append(line)
    return found


@pytest.mark.parametrize("line", [
    "COPY packages/vuoro-reconciler ./x", "COPY ./ ./", "COPY . /srv", "copy packages/ ./packages/",
    "COPY --chown=65532:65532 packages ./packages", "COPY README.md packages ./", "COPY packages/* ./packages/",
    'COPY ["packages", "./packages"]', "ADD . /srv", "RUN pip install vuoro_reconciler",
])
def test_the_image_check_detects_a_planted_publisher(line: str) -> None:
    assert image_copies_publisher(f"FROM python\n{line}\n")


def test_no_package_or_image_brings_the_publisher_along() -> None:
    for package in OTHER_PACKAGES:
        text = (ROOT / "packages" / package / "pyproject.toml").read_text(encoding="utf-8")
        project = tomllib.loads(text)
        assert "reconciler" not in json.dumps([
            project["project"].get("dependencies"), project["project"].get("optional-dependencies"),
            project.get("dependency-groups"),
        ]), package
    images = [ROOT / "Dockerfile", *ROOT.glob("packages/*/Dockerfile"), *ROOT.glob("deploy/**/Dockerfile*")]
    assert len(images) >= 2
    assert not {str(i): c for i in images if (c := image_copies_publisher(i.read_text(encoding="utf-8")))}
    requirements = (ROOT / "deploy/image/requirements.txt").read_text(encoding="utf-8")
    assert not re.search(r"vuoro[-_]reconciler", requirements)


def workflow_violations(text: str) -> list[str]:
    flow = yaml.safe_load(text)
    triggers = flow[True]  # YAML 1.1 reads the key `on` as a boolean
    granted = [flow.get("permissions"), *(job.get("permissions") for job in flow["jobs"].values())]
    writes = {k for g in granted if isinstance(g, dict) for k, v in g.items() if v == "write"}
    found = []
    if flow.get("permissions") is None:
        found.append("inherits the repository default permissions")
    if any(isinstance(g, str) and g != "read-all" for g in granted):
        found.append("blanket permissions")
    if {"pull_request_target", "workflow_run"} & set(triggers):
        found.append("elevated authority on an untrusted event")
    if re.search(r"\bgit\s+push\b", text):
        found.append("pushes with git")
    if {"pull_request", "workflow_call"} & set(triggers):
        if writes or "secrets." in text or "secrets: inherit" in text:
            found.append("candidate code with write permission or a secret")
    if writes & {"contents", "packages", "pull-requests", "actions"}:
        if not set(triggers) <= {"push", "workflow_dispatch"} or set(triggers.get("push") or {}) != {"tags"}:
            found.append("writer started by something other than a tag or an operator")
    return found


def test_workflows_running_candidate_code_hold_no_write_authority() -> None:
    texts = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / ".github/workflows").iterdir()}
    assert not {name: v for name, text in texts.items() if (v := workflow_violations(text))}
    assert {name for name, text in texts.items() if re.search(r"^\s+(contents|packages): write", text, re.M)} == {
        "publish-contracts.yaml", "publish-lane-service-image.yaml", "publish-budget-service-image.yaml",
        "publish-python-packages.yaml", "publish-service-image.yaml",
    }


@pytest.mark.parametrize(("on", "permissions", "extra"), [
    ("pull_request:", "{contents: write}", ""), ("pull_request:", "{contents: read, issues: write}", ""),
    ("pull_request:", "{id-token: write}", ""), ("pull_request:", "write-all", ""),
    ("pull_request:", "{contents: read}", "env: {GH_TOKEN: '${{ secrets.PAT }}'}"),
    ("pull_request_target:", "{contents: read}", ""), ("push:", "{contents: write}", ""),
    ("push: {branches-ignore: [x]}", "{contents: write}", ""), ("schedule: [{cron: '0 0 * * *'}]", "{packages: write}", ""),
    ("push: {tags: [v*]}\n  issue_comment:", "{contents: write}", ""),
])
def test_the_workflow_check_detects_planted_authority(on: str, permissions: str, extra: str) -> None:
    assert workflow_violations(f"on:\n  {on}\npermissions: {permissions}\njobs: {{a: {{steps: []}}}}\n{extra}\n")


def test_both_refusing_entrypoints_name_the_same_credentials() -> None:
    def load(name: str, path: str):
        spec = importlib.util.spec_from_file_location(name, ROOT / path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    runner = load("verification_profile_boundary", "scripts/verification_profile.py")
    worker = load("vuoro_worker_cli_boundary", "packages/vuoro-worker/src/vuoro_worker/cli.py")
    assert runner.WRITE_CREDENTIALS == worker.REPOSITORY_WRITE_CREDENTIALS
