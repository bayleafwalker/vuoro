from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from vuoro_knowledge.catalog import build_catalog
from vuoro_knowledge.cli import main
from vuoro_knowledge.evidence import evidence_item_draft, evidence_ref
from vuoro_knowledge.resolve import resolve_context
from vuoro_knowledge.retrieval import get, search

from knowledge_fixtures import estate, write  # noqa: F401  (pytest fixtures)

def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def test_every_catalog_command_requires_explicit_root(tmp_path: Path, monkeypatch, capsys, estate) -> None:
    monkeypatch.chdir(tmp_path)
    for args in (["build"], ["search", "lease"], ["get", "doc"], ["resolve"], ["recheck", "manifest.json"]):
        if args[0] == "recheck":
            manifest = resolve_context(
                build_catalog([estate["vuoro"]]), {"subjects": ["knowledge-resolution"], "as_of": "2026-10-05"}
            )
            Path("manifest.json").write_text(json.dumps(manifest))
        with pytest.raises(SystemExit) as exc:
            main(list(args))
        assert exc.value.code == 2
        assert "pass --root <repository>" in capsys.readouterr().err


def test_top_level_help_is_grouped_and_wrapped(monkeypatch, capsys) -> None:
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "Start here:" in output and "Examples:" in output
    assert "Find documents by text and metadata" in output
    assert "knowledge.search" not in output and "knowledge.get" not in output
    assert all(len(line) <= 80 for line in output.splitlines())


RUNBOOK = """---
doc_id: rb-doc
purpose: runbook
lifecycle: ratified
ratified_at: 2026-09-01
applies_to:
  environments: [poc]
---

# Rotate the gateway token

## Prerequisites

Tunnel up.

## Verification

Read the running pod imageID.

## Failure handling

Roll back.
"""


def test_search_explains_matches_and_honours_filters(estate):
    catalog = build_catalog([estate["vuoro"], estate["kctl"], estate["agentops"]])
    result = search(catalog, "kctl knowledge")
    top = result["results"][0]
    assert top["doc_id"] == "kctl-vuoro-served-knowledge-alignment"
    assert "title" in top["match"]["fields"]
    filtered = search(catalog, "kctl", filters={"purpose": ["proposal"]})
    assert [r["doc_id"] for r in filtered["results"]] == ["agentops-s4-evidence-home-preparation"]


def test_get_section_keeps_the_notices(tmp_path, write):
    write("r/rb.md", RUNBOOK)
    catalog = build_catalog([tmp_path / "r"])
    result = get(catalog, "rb-doc", section="verification")
    assert result["content"].startswith("## Verification")
    assert "Roll back" not in result["content"]
    assert {"applicability", "declared-lifecycle"} <= {n["code"] for n in result["notices"]}


def test_get_is_bounded(tmp_path, write):
    write("r/rb.md", RUNBOOK)
    result = get(build_catalog([tmp_path / "r"]), "rb-doc", max_lines=3)
    assert result["truncated"] is True and len(result["content"].splitlines()) == 3


def test_exact_revision_is_retrievable_after_the_file_changes(tmp_path, write):
    root = tmp_path / "r"
    write("r/rb.md", RUNBOOK)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    first = git(root, "rev-parse", "HEAD")
    catalog = build_catalog([root])
    original = catalog.documents["rb-doc"].source_ref()
    assert original["revision"] == first and original["dirty"] is False and original["blob"]

    (root / "rb.md").write_text(RUNBOOK.replace("Roll back.", "Escalate."))
    git(root, "commit", "-qam", "two")
    result = get(build_catalog([root]), "rb-doc", revision=first, section="failure-handling")
    assert "Roll back." in result["content"]
    assert result["source"]["sha256"] == original["sha256"]


def test_exact_revision_comes_from_git_and_discloses_a_changed_source(tmp_path, write):
    root = tmp_path / "r"
    committed = RUNBOOK.encode() + b"\nlatin-1: \xe9\n"
    write("r/rb.md", "")
    (root / "rb.md").write_bytes(committed)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    first = git(root, "rev-parse", "HEAD")
    clean = get(build_catalog([root]), "rb-doc", revision=first)
    assert "source-changed" not in {n["code"] for n in clean["notices"]}

    # Same commit, but the working tree has moved on: the commit's bytes are returned, not the edit.
    (root / "rb.md").write_bytes(committed.replace(b"Roll back.", b"Escalate."))
    dirty = get(build_catalog([root]), "rb-doc", revision=first)
    assert "Roll back." in dirty["content"] and "Escalate." not in dirty["content"]
    assert dirty["source"] == clean["source"] and dirty["source"]["dirty"] is False
    assert "source-changed" in {n["code"] for n in dirty["notices"]}

    # A symbolic revision is reported as the commit it named; the digest is of the exact bytes.
    git(root, "commit", "-qam", "two")
    symbolic = get(build_catalog([root]), "rb-doc", revision="HEAD~1")
    assert symbolic["source"] == clean["source"]
    assert symbolic["source"]["sha256"] == hashlib.sha256(committed).hexdigest()

    with pytest.raises(KeyError, match="not retrievable"):
        get(build_catalog([root]), "rb-doc", revision="0" * 40)


def test_exact_revision_ignores_checkout_conversion(tmp_path, write):
    root = tmp_path / "r"
    write("r/rb.md", RUNBOOK)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    git(root, "config", "core.autocrlf", "true")
    (root / "rb.md").unlink()
    git(root, "checkout", "--", "rb.md")
    assert b"\r\n" in (root / "rb.md").read_bytes()
    catalog = build_catalog([root])
    assert catalog.documents["rb-doc"].dirty is False
    result = get(catalog, "rb-doc", revision="HEAD")
    assert result["source"]["sha256"] == hashlib.sha256(RUNBOOK.encode()).hexdigest()
    # Git calls this checkout clean, so the source has not changed.
    assert "source-changed" not in {n["code"] for n in result["notices"]}


@pytest.mark.parametrize("revision", ["^HEAD", "HEAD..HEAD", "", "HEAD:rb.md"])
def test_a_revision_that_is_not_one_commit_is_an_explicit_error(tmp_path, write, capsys, revision):
    root = tmp_path / "r"
    write("r/rb.md", RUNBOOK)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    assert main(["get", "rb-doc", "--root", str(root), "--revision", revision]) == 2
    assert "not retrievable" in capsys.readouterr().err


def test_dirty_source_is_disclosed(tmp_path, write):
    root = tmp_path / "r"
    write("r/rb.md", RUNBOOK)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    (root / "rb.md").write_text(RUNBOOK + "\nlocal edit\n")
    result = resolve_context(build_catalog([root]), {"topic": "rotate gateway token", "environments": ["poc"], "as_of": "2026-10-05"})
    assert any(w["code"] == "uncommitted-source" for w in result["warnings"])


def test_evidence_binding_uses_existing_shapes(estate):
    catalog = build_catalog([estate["vuoro"], estate["kctl"], estate["agentops"]])
    manifest = resolve_context(catalog, {"subjects": ["knowledge-resolution"], "as_of": "2026-10-05"})
    data = json.dumps(manifest).encode()
    ref = evidence_ref(data, "artifact://manifests/m.json")
    assert ref["kind"] == "artifact" and ref["revision"].startswith("sha256:")
    item = evidence_item_draft(manifest, data, "artifact://manifests/m.json", item_id="ev-1", generated_at="2026-10-05T00:00:00Z")
    assert item["validity"]["basis"] == "until_inputs_change"
    assert set(item) == {"item_id", "kind", "ref", "digest", "collector", "validity", "claims", "provenance"}
    assert "transition-not-evidenced" in item["claims"][0]["detail"]["unresolved"]


def test_cli_resolve_and_recheck(estate, tmp_path, capsys):
    roots = [arg for name in ("vuoro", "kctl", "agentops") for arg in ("--root", str(estate[name]))]
    out = tmp_path / "manifest.json"
    assert main(["resolve", *roots, "--subject", "knowledge-resolution", "--as-of", "2026-10-05", "--out", str(out), "--item-id", "ev-1"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["evidence_ref"]["source"] == str(out)
    assert "disposition-changed" in summary["conflicts"]
    assert main(["recheck", *roots, str(out)]) == 0
    capsys.readouterr()
    plan = estate["kctl"] / "docs/plans/vuoro-served-knowledge-alignment.md"
    plan.write_text(plan.read_text() + "\nAmended.\n")
    assert main(["recheck", *roots, str(out)]) == 3


def test_cli_validate_exit_code(tmp_path, write, capsys):
    write("r/a.md", "---\ndoc_id: a-doc\npurpose: wiki\n---\n")
    assert main(["validate", "--root", str(tmp_path / "r")]) == 1
    assert f"Reading knowledge root: {tmp_path / 'r'}" in capsys.readouterr().err


def test_cli_validate_requires_explicit_root_outside_knowledge_root(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as error:
        main(["validate"])
    assert error.value.code == 2
    assert "pass --root <repository>" in capsys.readouterr().err


def test_cli_validate_still_requires_explicit_root_when_marked(tmp_path, monkeypatch, write, capsys):
    monkeypatch.chdir(tmp_path)
    write("knowledge.toml", 'schema = "vuoro-knowledge-repo/v1"\n')
    with pytest.raises(SystemExit) as error:
        main(["validate"])
    assert error.value.code == 2
    assert "pass --root <repository>" in capsys.readouterr().err


def test_tampered_manifest_is_refused(estate):
    from vuoro_knowledge.resolve import recheck

    catalog = build_catalog([estate["vuoro"], estate["kctl"], estate["agentops"]])
    manifest = resolve_context(catalog, {"subjects": ["knowledge-resolution"], "as_of": "2026-10-05"})
    manifest["conflicts"] = []
    with pytest.raises(ValueError):
        recheck(catalog, manifest)


def test_cli_help_lists_unmapped_commands_under_other():
    from vuoro_knowledge.cli import build_parser

    parser = build_parser()
    parser._subparsers._group_actions[0].add_parser("extra", help="An unmapped command")
    text = parser.format_help()
    assert "Other:" in text
    assert "extra     An unmapped command" in text


def test_a_symlinked_document_at_a_revision_is_its_content(tmp_path):
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "real.txt").write_text("---\ndoc_id: linked\npurpose: reference\n---\n\n# Linked\n\nCount accounts.\n")
    (root / "docs" / "linked.md").symlink_to("../src/real.txt")
    (root / "docs" / "twice.md").symlink_to("linked.md")
    (root / "knowledge.toml").write_text('[[documents]]\npath = "docs/twice.md"\ndoc_id = "twice"\npurpose = "reference"\n')
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    catalog = build_catalog([root])
    for doc_id in ("linked", "twice"):
        assert catalog.documents[doc_id].dirty is False
        out = get(catalog, doc_id, revision="HEAD")
        assert "Count accounts." in out["content"]
        assert not [n for n in out["notices"] if n["code"] == "source-changed"]
