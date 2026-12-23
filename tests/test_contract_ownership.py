"""Who owns what, and who may import whom (docs/architecture/contract-ownership.md).

A new package or import fails here until its owner and direction are declared.
"""
from __future__ import annotations

import ast
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]

# TypeSpec package -> packages it may import.
CONTRACTS = {
    "primitives": set(),
    "domain": set(),
    "http": {"primitives"},
    "operator-requests": set(),
}

# Python unit -> (responsibility, units it may import).
# vuoro-service has two units: the shell and types adapters register with, and
# the composition root that loads released adapters into that shell.
UNITS = {
    "vuoro-contracts": ("contracts", set()),
    "vuoro-adapter-kit": ("contracts", {"sprintctl", "auditctl", "actionq", "kctl"}),
    "vuoro-schema-runtime": ("contracts", set()),
    "vuoro-client": ("transport", set()),
    "vuoro-service": ("shell", set()),
    "vuoro-service:composition": ("composition", {
        "vuoro-service", "vuoro-client", "vuoro-workspace", "sprintctl", "auditctl"}),
    "vuoro-evidence": ("evidence", set()),
    "vuoro-knowledge": ("knowledge", set()),
    "vuoro-workspace": ("knowledge", {"vuoro-adapter-kit", "vuoro-schema-runtime", "vuoro-service"}),
    "vuoro-reconciler": ("authority", set()),
    "vuoro-workflow": ("execution", set()),
    "vuoro-worker": ("execution", {"vuoro-service", "vuoro-evidence"}),
    "vuoro-mcp-edge": ("ui", {"vuoro-service", "vuoro-service:composition", "vuoro-evidence"}),
    "vuoro-demo": ("composition", {
        "vuoro-client", "vuoro-service", "vuoro-service:composition", "sprintctl"}),
}
OWNERS = {"sprintctl": "work", "auditctl": "evidence", "actionq": "execution", "kctl": "knowledge"}
COMPOSITION = re.compile(r"vuoro_service/(?:composition|cli)\.py|vuoro_service/ops/")
# Only these may bring domains together.
INTEGRATORS = {"composition", "ui", "execution"}
DOMAINS = {"work", "evidence", "authority", "knowledge", "ui", "execution"}


def unit_of(relative: str) -> str:
    package = relative.split("/")[0].replace("_", "-")
    return "vuoro-service:composition" if COMPOSITION.match(relative) else package


def python_graph(packages: Path) -> dict[str, set[str]]:
    """Every import, including those inside functions."""
    graph: dict[str, set[str]] = {}
    for source in sorted(packages.glob("*/src")):
        for path in sorted(source.rglob("*.py")):
            relative = path.relative_to(source).as_posix()
            unit = unit_of(relative)
            edges = graph.setdefault(unit, set())
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = relative.removesuffix(".py").split("/")[:-node.level] if node.level else []
                    name = ".".join([*base, *([node.module] if node.module else [])])
                    modules = [f"{name}.{alias.name}" for alias in node.names]
                else:
                    continue
                for module in modules:
                    root = module.split(".")[0]
                    if root.startswith("vuoro_"):
                        parts = module.split(".")
                        target = (root.replace("_", "-") if len(parts) == 1 else
                                  unit_of("/".join(parts[:2]) + ("/" if parts[1] == "ops" else ".py")))
                    elif root in OWNERS:
                        target = root
                    else:
                        continue
                    if target != unit:
                        edges.add(target)
    return graph


def contract_graph(contracts: Path) -> dict[str, set[str]]:
    graph = {}
    for package in CONTRACTS:
        edges = graph.setdefault(package, set())
        for path in (contracts / package).rglob("*.tsp"):
            for target in re.findall(r'^\s*import\s+"([^"]+)"', path.read_text(encoding="utf-8"), re.M):
                if target.startswith("."):
                    name = (path.parent / target).resolve().relative_to(contracts.resolve()).parts[0]
                elif target.startswith("@vuoro/contracts"):
                    name = target.removeprefix("@vuoro/contracts").strip("/") or "."
                else:
                    continue
                if name != package:
                    edges.add(name)
    return graph


def check(graph: dict[str, set[str]], allowed: dict[str, set[str]]) -> None:
    assert set(graph) == set(allowed), "undeclared or missing package"
    extra = {name: edges - allowed[name] for name, edges in graph.items() if edges - allowed[name]}
    assert not extra, f"undeclared imports: {extra}"
    tuple(TopologicalSorter(graph).static_order())


def test_contract_packages_are_declared_and_acyclic():
    exports = json.loads((ROOT / "contracts/package.json").read_text())["exports"]
    assert {name.removeprefix("./") for name in exports if name != "."} == set(CONTRACTS)
    check(contract_graph(ROOT / "contracts"), CONTRACTS)


def test_python_imports_are_declared_and_acyclic():
    check(python_graph(ROOT / "packages"), {name: allowed for name, (_, allowed) in UNITS.items()})


def test_declared_dependencies_follow_the_same_directions():
    for project in sorted((ROOT / "packages").glob("*/pyproject.toml")):
        metadata = tomllib.loads(project.read_text())["project"]
        allowed = UNITS[metadata["name"]][1] | (
            UNITS["vuoro-service:composition"][1] if metadata["name"] == "vuoro-service" else set())
        for requirement in metadata.get("dependencies", []):
            name = re.split(r"[^A-Za-z0-9_-]", requirement)[0]
            if name.startswith("vuoro-") or name in OWNERS:
                assert name in allowed, f"{metadata['name']} depends on {name}"


def test_domains_meet_only_where_they_are_composed():
    role = {**{name: responsibility for name, (responsibility, _) in UNITS.items()}, **OWNERS}
    for name, (responsibility, allowed) in UNITS.items():
        # The adapter kit's shims each load one owner; see its package README.
        if responsibility in INTEGRATORS or name == "vuoro-adapter-kit":
            continue
        foreign = {role[target] for target in allowed} & DOMAINS - {responsibility}
        assert not foreign, f"{name} ({responsibility}) reaches into {foreign}"


@pytest.mark.parametrize("package,line,error", [
    ("vuoro_contracts", "import vuoro_service.catalog", AssertionError),
    ("vuoro_evidence", "def late():\n    from vuoro_reconciler import intents", AssertionError),
    ("vuoro_unknown", "x = 1", AssertionError),
    ("vuoro_service", "from vuoro_workspace import store", AssertionError),
    ("vuoro_service", "from .composition import compose", AssertionError),
])
def test_a_wrong_import_is_reported(tmp_path, package, line, error):
    for name in UNITS:
        folder = tmp_path / name.split(":")[0] / "src" / name.split(":")[0].replace("-", "_")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ("composition.py" if ":" in name else "__init__.py")).write_text("")
    allowed = {name: edges for name, (_, edges) in UNITS.items()}
    check(python_graph(tmp_path), allowed)
    target = tmp_path / package.replace("_", "-") / "src" / package
    target.mkdir(parents=True, exist_ok=True)
    (target / "extra.py").write_text(line)
    with pytest.raises(error):
        check(python_graph(tmp_path), allowed)


def test_a_declared_cycle_is_reported():
    with pytest.raises(CycleError):
        check({"a": {"b"}, "b": {"a"}}, {"a": {"b"}, "b": {"a"}})
