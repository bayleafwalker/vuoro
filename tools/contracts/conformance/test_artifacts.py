"""ER-008 and ER-047: exact artifacts, refusal of tampering, open sourcing."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib

import build_typescript_sdk
from conftest import EDGE, ROOT, TOOLS, digest, load
import generate
import pytest
from vuoro_contracts import ContractError

NODE = Path(os.environ["VUORO_CONTRACT_NODE"])


def test_typescript_package_is_deterministic_and_self_contained(tmp_path, edge, edge_typescript):
    again = build_typescript_sdk.build(edge, tmp_path / "again", TOOLS, NODE)
    assert again.read_bytes() == edge_typescript.tarball.read_bytes()
    installed = edge_typescript.consumer / "node_modules" / edge_typescript.package
    metadata = json.loads((installed / "package.json").read_text())
    assert "dependencies" not in metadata
    assert metadata["vuoroContract"] == {"contractId": "edge/v1", "contractVersion": "1.0.0",
                                         "integritySha256": digest(edge)}
    notices = (installed / "THIRD-PARTY-LICENCES.txt").read_text()
    assert "ajv 8.20.0 (MIT)" in notices
    with pytest.raises(FileExistsError):
        build_typescript_sdk.build(edge, tmp_path / "again", TOOLS, NODE)


def test_typescript_package_does_not_depend_on_where_it_is_built(
        tmp_path, monkeypatch, edge, edge_typescript):
    parent = tmp_path / "a/much/deeper/directory"
    shutil.copytree(edge, parent / "bundle")
    # esbuild looks for both files above its input: this target rewrites class fields, and
    # sideEffects lets it drop modules.
    (parent / "tsconfig.json").write_text(json.dumps({"compilerOptions": {
        "target": "ES2015", "useDefineForClassFields": False, "alwaysStrict": True}}))
    (parent / "package.json").write_text(json.dumps({"sideEffects": False, "type": "commonjs"}))
    monkeypatch.setattr(tempfile, "tempdir", str(parent))  # these files are above the build too
    moved = build_typescript_sdk.build(parent / "bundle", tmp_path / "moved", TOOLS, NODE)
    assert moved.read_bytes() == edge_typescript.tarball.read_bytes()
    with tarfile.open(moved) as package:
        javascript = package.extractfile("package/index.js").read().decode()
    comments = [line for line in javascript.splitlines() if line.startswith("// ")]
    assert any(line.startswith("// node_modules/ajv/") for line in comments)
    assert not [line for line in comments if "../" in line or str(TOOLS) in line]


def test_typescript_package_does_not_depend_on_the_python_version(
        tmp_path, monkeypatch, edge, edge_typescript):
    compress = build_typescript_sdk.gzip.compress

    def older(data, **options):  # Python 3.12 names the operating system in the header
        packed = compress(data, **options)
        return packed[:9] + b"\x03" + packed[10:]

    monkeypatch.setattr(build_typescript_sdk.gzip, "compress", older)
    again = build_typescript_sdk.build(edge, tmp_path / "again", TOOLS, NODE)
    assert again.read_bytes() == edge_typescript.tarball.read_bytes()


@pytest.fixture
def moved_dependency(tmp_path, monkeypatch):
    """Tools whose ajv finds fast-uri only in the directory that the test chooses."""
    modules, installed = tmp_path / "tools/node_modules", TOOLS / "node_modules"
    modules.mkdir(parents=True)
    (modules / "esbuild").symlink_to(installed / "esbuild")
    for name in ("ajv", "fast-deep-equal", "json-schema-traverse"):
        shutil.copytree(installed / name, modules / name)
    monkeypatch.setattr(generate, "_verify_tools", lambda *_: None)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def move(directory: str) -> Path:
        shutil.copytree(installed / "fast-uri", tmp_path / directory / "node_modules/fast-uri")
        return tmp_path / "tools"

    return move


def test_typescript_package_names_the_licence_of_a_nested_module(tmp_path, edge, moved_dependency):
    tools = moved_dependency("tools/node_modules/ajv")
    with tarfile.open(build_typescript_sdk.build(edge, tmp_path / "output", tools, NODE)) as package:
        notices = package.extractfile("package/THIRD-PARTY-LICENCES.txt").read().decode()
    assert re.findall(r"^(\S+) [\d.]+ \(", notices, re.M) == [
        "ajv", "fast-uri", "fast-deep-equal", "json-schema-traverse"]


def test_typescript_package_refuses_a_module_from_outside_the_tools(tmp_path, edge, moved_dependency):
    with pytest.raises(ContractError, match="integrity"):
        build_typescript_sdk.build(edge, tmp_path / "output", moved_dependency("."), NODE)


def test_typescript_consumer_typechecks(tmp_path, edge_typescript):
    (edge_typescript.consumer / "use.ts").write_text(
        f'import {{createValidatedClient}} from "{edge_typescript.package}";\n'
        f'import type {{EdgeInput}} from "{edge_typescript.package}/types";\n'
        "declare const body: EdgeInput;\n"
        'const client = createValidatedClient({baseUrl: "https://x.invalid", fetch});\n'
        "export const status: Promise<number> = client.put({body}).then((result) => result.status);\n"
        "// @ts-expect-error unknown operations do not exist\nclient.remove;\n"
        '// @ts-expect-error a counter is text\nexport const wrong: EdgeInput["counter"] = 1;\n')
    (edge_typescript.consumer / "tsconfig.json").write_text(json.dumps({"files": ["use.ts"], "compilerOptions": {
        "noEmit": True, "strict": True, "target": "ES2022", "module": "NodeNext",
        "lib": ["ES2022", "DOM"], "types": []}}))
    result = subprocess.run(
        [str(NODE), str(TOOLS / "node_modules/typescript/bin/tsc"), "--project", "tsconfig.json"],
        cwd=edge_typescript.consumer, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout


def test_changed_tarball_is_refused_by_a_locked_install(tmp_path, edge_typescript):
    consumer = tmp_path / "locked"
    shutil.copytree(edge_typescript.consumer, consumer, ignore=shutil.ignore_patterns("node_modules"))
    shutil.copy(edge_typescript.tarball, consumer / "sdk.tgz")
    npm = [str(NODE.with_name("npm"))]
    options = ["--offline", "--ignore-scripts", "--no-audit", "--no-fund"]
    environment = {**edge_typescript.environment, "npm_config_cache": str(tmp_path / "cache")}

    def run(*arguments):
        return subprocess.run([*npm, *arguments, *options], cwd=consumer, env=environment,
                              capture_output=True, text=True, timeout=180)

    (consumer / "package.json").write_text('{"name":"consumer","private":true,"type":"module"}')
    (consumer / "package-lock.json").unlink()
    assert run("install", "./sdk.tgz").returncode == 0
    assert run("ci").returncode == 0
    shutil.rmtree(tmp_path / "cache")
    other = build_typescript_sdk.gzip.compress(
        build_typescript_sdk.gzip.decompress((consumer / "sdk.tgz").read_bytes()).replace(b"schema_value", b"schema_valve"))
    (consumer / "sdk.tgz").write_bytes(other)
    result = run("ci")
    assert result.returncode != 0 and "EINTEGRITY" in result.stderr


def test_builder_refuses_a_changed_bundle(tmp_path, edge):
    changed = tmp_path / "bundle"
    shutil.copytree(edge, changed)
    sdk = changed / "clients/typescript/validated-sdk.ts"
    sdk.write_text(sdk.read_text() + "\n// changed\n")
    with pytest.raises(ContractError):
        build_typescript_sdk.build(changed, tmp_path / "output", TOOLS, NODE)
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("artifact", [
    "node_modules/@typespec/compiler/dist/src/core/parser.js",
    "node_modules/@typespec/json-schema/dist/src/index.js",
    "node_modules/@hey-api/openapi-ts/package.json",
    "node_modules/esbuild/lib/main.js",
    ".venv/lib/python3.13/site-packages/openapi_python_client/__init__.py",
    "added-plugin",
])
def test_changed_compiler_or_plugin_stops_generation(tmp_path, artifact):
    """One changed byte, or one added file, in the installed tools is refused."""
    root = tmp_path / "checkout"
    tools = root / "tools/contracts"
    shutil.copytree(TOOLS, tools, symlinks=True)
    for relative in ("contracts", "scripts/contracts", "packages/vuoro-contracts"):
        shutil.copytree(ROOT / relative, root / relative)
    target = tools / artifact
    if artifact == "added-plugin":
        target = tools / "node_modules/@typespec/emitter-extra/index.js"
        target.parent.mkdir()
        target.write_text("export const $onEmit = () => {};\n")
    else:
        before = target.read_bytes()
        target.unlink()
        target.write_bytes(before + b"\n")
    python = tools / ".venv/bin/python"
    generate._verify_tools(TOOLS, NODE, TOOLS / ".venv/bin/python")
    with pytest.raises(ContractError):
        generate._verify_tools(tools, NODE, python)


def test_generation_is_byte_identical_and_drift_is_refused(tmp_path, edge):
    again = tmp_path / "again"
    arguments = ["--source", str(EDGE), "--output", str(again), "--contract-id", "edge/v1"]
    assert generate.main([*arguments, "--write"]) == 0
    assert generate.inventory_tree(again) == generate.inventory_tree(edge)
    assert generate.main(arguments) == 0
    tool = again / "mcp-tools.json"
    tool.write_text(tool.read_text().replace("Propose an edge record", "Hand-written title"))
    with pytest.raises(ContractError):
        generate.main(arguments)
    with pytest.raises(ContractError):
        load(again)


def test_every_locked_source_is_public_and_hashed():
    """No paid registry, private index or hosted generator is needed."""
    lock = json.loads((TOOLS / "package-lock.json").read_text())
    packages = {name: item for name, item in lock["packages"].items() if name and not item.get("link")}
    # The shared TypeSpec source is the only local package.
    assert packages.pop("node_modules/@vuoro/contracts")["resolved"] == "file:../../contracts"
    remote = {name: item for name, item in packages.items() if "resolved" in item}
    assert len(remote) > 100
    for name, item in remote.items():
        assert item["resolved"].startswith("https://registry.npmjs.org/") and item["integrity"], name
    assert not [name for name, item in packages.items() if name not in remote and not item.get("inBundle")]
    python = tomllib.loads((TOOLS / "uv.lock").read_text())["package"]
    for item in python:
        if item["source"] == {"virtual": "."}:
            continue
        assert item["source"] == {"registry": "https://pypi.org/simple"}, item["name"]
        for wheel in item["wheels"]:
            assert wheel["url"].startswith("https://files.pythonhosted.org/") and wheel["hash"].startswith("sha256:")
    flake = json.loads((TOOLS / "toolchain/flake.lock").read_text())
    assert flake["nodes"]["nixpkgs"]["locked"]["narHash"]


def test_usage_page_names_the_pinned_versions():
    """The published support table cannot drift from the locks."""
    usage = (TOOLS / "USAGE.md").read_text()
    package = json.loads((TOOLS / "package.json").read_text())
    pins = json.loads((TOOLS / "toolchain/source-pins.json").read_text())["versions"]
    python = dict(item.split("==") for item in
                  tomllib.loads((TOOLS / "pyproject.toml").read_text())["project"]["dependencies"])
    runtime = tomllib.loads((ROOT / "packages/vuoro-contracts/pyproject.toml").read_text())["project"]
    wanted = {"@typespec/compiler": package["dependencies"]["@typespec/compiler"],
              "@typespec/json-schema": package["dependencies"]["@typespec/json-schema"],
              "@typespec/openapi3": package["dependencies"]["@typespec/openapi3"],
              "@hey-api/openapi-ts": package["dependencies"]["@hey-api/openapi-ts"],
              "ajv": package["dependencies"]["ajv"], "esbuild": package["devDependencies"]["esbuild"],
              "openapi-python-client": python["openapi-python-client"], "jsonschema": python["jsonschema"],
              "Node": pins["node"], "Python": pins["python"], "vuoro-contracts": runtime["version"]}
    for name, version in wanted.items():
        assert re.search(rf"^\| `?{re.escape(name)}`?[^|]*\| {re.escape(version)} \|", usage, re.M), (name, version)
