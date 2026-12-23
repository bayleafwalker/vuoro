import json
from pathlib import Path
import runpy

import pytest

main = runpy.run_path(
    str(Path(__file__).parents[1] / "scripts/adopt_repository_authorities.py")
)["main"]
A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"


def _manifest(directory, name, uuid, *, version=1, repo_id=None):
    directory.mkdir(exist_ok=True)
    path = directory / f"{name}.dispatch.json"
    body = ({"schema_version": 1, "repo_id": repo_id or name, "authority_repo_uuid": uuid}
            if version == 1 else {"schema_version": 2, "repo_id": uuid})
    path.write_text(json.dumps(body))
    return str(path)


def test_proposes_one_authority_per_repository_across_manifest_versions(tmp_path, capsys):
    paths = [_manifest(tmp_path / "main", "alpha", A), _manifest(tmp_path / "worktree", "alpha", A),
             _manifest(tmp_path / "main", "beta", B, version=2)]
    assert main(["--environment", "test", *paths]) == 0
    assert json.loads(capsys.readouterr().out)["repositories"] == [
        {"authority_repo_uuid": A, "owner_repo_id": "alpha", "names": ["alpha"]},
        {"authority_repo_uuid": B, "owner_repo_id": "beta", "names": ["beta"]},
    ]


@pytest.mark.parametrize("second", [("beta", A, None), ("alpha", B, None), ("beta", B, "alpha"), ("beta", "nope", None)])
def test_refuses_conflicting_or_malformed_assertions(tmp_path, capsys, second):
    name, uuid, repo_id = second
    paths = [_manifest(tmp_path / "one", "alpha", A), _manifest(tmp_path / "two", name, uuid, repo_id=repo_id)]
    assert main(["--environment", "test", *paths]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("refused:")


def test_reads_every_committed_manifest_form(tmp_path, capsys):
    named = tmp_path / "gamma.dispatch.json"
    named.write_text(json.dumps({"schema_version": 2, "repo_id": "gamma", "authority_repo_uuid": A}))
    bare = [tmp_path / "delta.dispatch.json", tmp_path / "epsilon.dispatch.json"]
    for version, path in enumerate(bare, start=1):
        path.write_text(json.dumps({"schema_version": version, "repo_id": path.name.split(".")[0]}))
    assert main(["--environment", "test", str(named), *map(str, bare)]) == 0
    captured = capsys.readouterr()
    assert [row["owner_repo_id"] for row in json.loads(captured.out)["repositories"]] == ["gamma"]
    assert "delta:" in captured.err and "epsilon:" in captured.err


def test_reports_drift_from_the_issued_map_without_changing_it(tmp_path, capsys):
    alpha = _manifest(tmp_path / "one", "alpha", A)
    assert main(["--environment", "test", alpha]) == 0
    issued = tmp_path / "issued.json"
    issued.write_text(capsys.readouterr().out)
    before = issued.read_bytes()
    command = ["--environment", "test", "--issued", str(issued)]
    assert main([*command, alpha]) == 0
    assert capsys.readouterr().out == ""
    moved = _manifest(tmp_path / "two", "alpha", B)
    unknown = _manifest(tmp_path / "two", "gamma", A)
    assert main([*command, moved]) == 2
    assert f"issued {A}, manifest asserts {B}" in capsys.readouterr().out
    assert main([*command, unknown]) == 2
    assert "not an issued name" in capsys.readouterr().out
    # A worktree that predates a rename disagrees with the current one.
    both = [_manifest(tmp_path / "three", "alpha", B), _manifest(tmp_path / "three", "beta", B)]
    assert main([*command, alpha, *both]) == 2
    assert len(capsys.readouterr().out.splitlines()) == 2
    assert issued.read_bytes() == before
