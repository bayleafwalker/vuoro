"""VU-K05: the pilot acceptance of each planned workspace extension (product plan C2).

One section per row of ``docs/plans/2026-12-23-knowledge-extension-decisions.md``,
which gives the observed misses and the decision. The rows that Git answers for
are in ``packages/vuoro-knowledge/tests/test_selected_sources.py``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from test_context_kinds import DECISION, affected, approve, draft, names, publish
from test_vuoro_adapter_served import served  # noqa: F401  (fixture)
from test_workspace_failure_scenarios import codes, sha, upload
from vuoro_knowledge.cli import main as knowledge_cli
from vuoro_workspace.extraction import Extraction, extract, locate
from workspace_fixtures import clock, env, pg_conn, pg_dsn, schema  # noqa: F401  (fixtures)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP = b"PK\x03\x04" + b"\x00" * 60


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _approved(e: Any, data: bytes, media: str, name: str) -> dict[str, Any]:
    begun, _ = upload(e, "contrib", data=data, media=media, name=name)
    e.store.artifact_review(e.p["reviewer"], e.ws, begun["version_id"], "approve")
    return begun


# ----------------------------------------------------- precise file anchors


def test_search_says_where_in_the_exact_version_the_match_is(env) -> None:  # noqa: F811
    report = ("# Report\n\nIntro.\n\n```sh\n# not a heading\n```\n\n## Costs ##\n\nFirst line.\n"
              "The <i>quagga</i> budget doubled.\n\n## Risks\n\nNone.\n").encode()
    _approved(env, report, "text/markdown", "report.md")
    _approved(env, b"team,region,spend\nalpha,north,10\nbeta,wombat,20\n", "text/csv", "spend.csv")
    publish(env, "Titled okapi")
    item = env.store.item_create(env.p["contrib"], env.ws, "Note", "# Top\n\ntext\n\n## Deep\n\nA numbat here.")
    approve(env, item)

    def anchor(query: str) -> Any:
        hits = env.store.search(env.p["reader"], env.ws, query)["results"]
        assert len(hits) == 1, query
        return hits[0]["anchor"]

    assert anchor("quagga") == {"page": None, "line": 12, "heading": "Costs"}
    # A data row is cited by its line; line 1 is the header.
    assert anchor("wombat") == {"page": None, "line": 3, "heading": None}
    assert anchor("numbat") == {"page": None, "line": 7, "heading": "Deep"}
    # The name matched, not the content: no location is made up.
    assert anchor("spend.csv") is None


def test_a_paged_document_is_cited_by_page(env, monkeypatch) -> None:  # noqa: F811
    text = "first page\nsecond quagga page"
    pages = [{"kind": "page", "page": 1, "offset": 0}, {"kind": "page", "page": 2, "offset": 11}]
    monkeypatch.setattr("vuoro_workspace.store.extract", lambda media, data: Extraction("ready", text, pages))
    _approved(env, b"%PDF-1.4\n", "application/pdf", "scan.pdf")
    hit = env.store.search(env.p["reader"], env.ws, "quagga")["results"][0]
    assert hit["anchor"] == {"page": 2, "line": None, "heading": None}


def test_a_page_or_a_repeated_heading_is_located_and_an_unplaced_snippet_is_not() -> None:
    pages = [{"kind": "page", "page": 1, "offset": 0}, {"kind": "page", "page": 2, "offset": 10}]
    assert locate("page one.\nsecond quagga page", "second <b>quagga</b> page", stored=pages) == {
        "page": 2, "line": None, "heading": None}
    text = "# A\n\n## Same\n\nx\n\n## Same\n\nquagga C#\n\n# About C#\n\nlast\n"
    assert locate(text, "<b>quagga</b>", markdown=True) == {"page": None, "line": 9, "heading": "Same"}
    assert locate(text, "<b>last</b>", markdown=True)["heading"] == "About C#"
    assert locate(text, "<b>absent</b>") is None and locate(text, "last") is None and locate(text, None) is None


@pytest.mark.parametrize("fence", ["```", "~~~~", "   ```"])
def test_code_comments_are_not_headings(fence) -> None:
    text = f"# Real\n{fence}sh\n# comment\n~~\n{fence}\n# After\n"
    assert [a["text"] for a in extract("text/markdown", text.encode()).anchors] == ["Real", "After"]


def test_a_hostile_heading_line_does_not_stall_search() -> None:
    line = "# a" + " " * 150_000 + "b" + "#" * 40_000 + "x quagga"
    assert locate(line, "<b>quagga</b>", markdown=True)["line"] == 1


# --------------------------------------------- rich extraction: not selected


def test_unsupported_files_stay_visible_and_exact(env) -> None:  # noqa: F811
    e = env
    begun, done = upload(e, "contrib", data=ZIP, media=XLSX, name="budget.xlsx")
    assert done["extraction_state"] == "unsupported"
    # A reader is not told about a version that is not published.
    assert e.store.search(e.p["reader"], e.ws, "quagga")["artifacts_without_text"] == 0
    assert e.store.search(e.p["contrib"], e.ws, "quagga", scope="working")["artifacts_without_text"] == 1
    e.store.artifact_review(e.p["reviewer"], e.ws, begun["version_id"], "approve")
    empty = e.store.search(e.p["reader"], e.ws, "quagga")
    # No extractor failed, so the index is complete, but one file was never searched.
    assert (empty["total"], empty["index_complete"], empty["artifacts_without_text"]) == (0, True, 1)
    hit = e.store.search(e.p["reader"], e.ws, "budget.xlsx")["results"][0]
    assert (hit["extraction_state"], hit["anchor"]) == ("unsupported", None)
    got = e.store.download(e.p["reader"], e.ws, begun["artifact_id"], begun["version_id"])
    assert got["data"] == ZIP and got["sha256"] == sha(ZIP)
    e.store.delete(e.admin, e.ws, "artifact", begun["artifact_id"])
    assert e.store.search(e.p["reader"], e.ws, "quagga")["artifacts_without_text"] == 0


@pytest.mark.parametrize("kind", ["artifact", "item"])
def test_a_text_searched_only_in_part_is_reported(env, kind) -> None:  # noqa: F811
    e, reader = env, env.p["reader"]
    # Multi-byte text: more bytes than the limit is not by itself more characters.
    _approved(e, ("\u00e4" * 9 + " ").encode() * 15_000, "text/markdown", "short.md")
    fits = e.store.search(reader, e.ws, "quagga")
    assert (fits["index_complete"], fits["texts_partly_indexed"]) == (True, 0)
    body = "wombat\n" + "filler words\n" * 16_000 + "quagga\n"
    if kind == "artifact":
        begun, _ = upload(e, "contrib", data=body.encode(), media="text/markdown", name="long.md")
    else:
        item = e.store.item_create(e.p["contrib"], e.ws, "Long", body)
    # A reader is not told about a version that is not published.
    assert e.store.search(reader, e.ws, "quagga")["texts_partly_indexed"] == 0
    assert e.store.search(e.p["contrib"], e.ws, "quagga", scope="working")["texts_partly_indexed"] == 1
    if kind == "artifact":
        e.store.artifact_review(e.p["reviewer"], e.ws, begun["version_id"], "approve")
        entity = begun["artifact_id"]
    else:
        approve(e, item)
        entity = item["item_id"]
    assert e.store.search(reader, e.ws, "wombat")["total"] == 1
    # The word is there, past the searched part: the empty answer is not proof of absence.
    missed = e.store.search(reader, e.ws, "quagga")
    assert (missed["total"], missed["index_complete"], missed["texts_partly_indexed"]) == (0, False, 1)
    e.store.delete(e.admin, e.ws, kind, entity)
    assert e.store.search(reader, e.ws, "quagga")["texts_partly_indexed"] == 0


# ----------------------------------------- Git sources: cited, never mirrored


def test_served_a_git_source_is_cited_by_section_and_stays_exact(served, tmp_path, capsys) -> None:  # noqa: F811
    s = served
    repo = tmp_path / "methods"
    repo.mkdir()
    doc = "---\ndoc_id: churn-method\npurpose: reference\n---\n\n# Method\n\n## Unit of count\n\nCount accounts.\n\n## Other\n\nX.\n"
    (repo / "method.md").write_text(doc)
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")

    def cli(*args: str) -> dict[str, Any]:
        capsys.readouterr()
        assert knowledge_cli([*args, "--root", str(repo)]) == 0
        return json.loads(capsys.readouterr().out)

    hit = cli("search", "count accounts")["results"][0]
    ref = {"repository": hit["source"]["repo"], "commit": hit["source"]["revision"], "path": hit["source"]["path"],
           "section": hit["match"]["section"]}
    assert ref["section"] == "unit-of-count"
    made = s.ok("t-contrib", "knowledge.item.create-v1", {
        "workspace_id": s.ws, "title": "Finding", "body_md": "Churn counts accounts.",
        "relations": [{"kind": "derived_from", "target_kind": "repository_document", "target_ref": ref}]})
    prop = s.ok("t-contrib", "knowledge.proposal.submit-v1", {
        "workspace_id": s.ws, "revision_id": made["revision_id"], "expected_base_revision_id": None})
    s.ok("t-reviewer", "knowledge.proposal.review-v1", {
        "workspace_id": s.ws, "proposal_id": prop["proposal_id"], "decision": "approve"})
    (repo / "method.md").write_text(doc.replace("accounts", "seats"))
    _git(repo, "commit", "-qam", "two")

    read = s.ok("t-reader", "knowledge.item.read-v1", {"workspace_id": s.ws, "item_id": made["item_id"]})
    cited = read["relations"][0]["target_ref"]
    assert cited == ref
    original = cli("get", "churn-method", "--revision", cited["commit"], "--section", cited["section"])
    assert "Count accounts." in original["content"] and "Other" not in original["content"]
    assert "source-changed" in {n["code"] for n in original["notices"]}
    # The document is still found as a source when only a section of it is cited.
    found = s.ok("t-reader", "knowledge.workspace.affected-v1", {
        "workspace_id": s.ws, "target": {"kind": "repository_document", "repository": "methods", "path": "method.md"}})
    assert [r["id"] for r in found["affected"]] == [made["item_id"]]
    # Citing copies nothing: the document's own words are not in the workspace.
    assert s.ok("t-reader", "knowledge.workspace.search-v1", {"workspace_id": s.ws, "query": "method"})["total"] == 0


@pytest.mark.parametrize("section", ["", "  ", 3, None])
def test_a_section_that_names_nothing_is_refused(env, section) -> None:  # noqa: F811
    ref = {"repository": "vuoro", "commit": "c" * 40, "path": "a.md", "section": section}
    assert codes(lambda: env.store.item_create(env.p["contrib"], env.ws, "T", "b", relations=[
        {"kind": "cites", "target_kind": "repository_document", "target_ref": ref}])) == "invalid-argument"


# ------------------------------------------ Git export: the bundle in a commit


def test_a_bundle_survives_a_git_commit_and_clone(env, tmp_path) -> None:  # noqa: F811
    e = env
    data = b"team,spend\r\nalpha,10\r\n"
    sheet = _approved(e, data, "text/csv", "spend.csv")
    one = publish(e, "Rule", DECISION, [names(sheet["version_id"], "derived_from", "artifact_version")])
    two = publish(e, "Rule, edited", DECISION, item=one["item_id"], base=one["revision_id"])
    repo, clone = tmp_path / "review", tmp_path / "clone"
    e.store.export(e.admin, e.ws, str(repo))
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "export")
    _git(tmp_path, "clone", "-q", str(repo), str(clone))
    manifest = json.loads((clone / "manifest.json").read_text())
    states = {r["revision_id"]: r["state"] for i in manifest["items"] for r in i["revisions"]}
    assert states == {one["revision_id"]: "superseded", two["revision_id"]: "approved"}

    made = e.store.import_bundle(e.admin, str(clone), name="From Git")
    ids = made["origin_map"]
    old = e.store.read(e.admin, made["workspace_id"], ids["item"][one["item_id"]], ids["revision"][one["revision_id"]])
    assert old["relations"][0]["target_id"] == ids["artifact_version"][sheet["version_id"]]
    got = e.store.download(e.admin, made["workspace_id"], ids["artifact"][sheet["artifact_id"]])
    assert (got["data"], got["review_state"]) == (data, "approved")
    # Vuoro stays the authority: an edit made in Git is refused, not merged.
    page = next(p for p in clone.rglob("*.md") if "Rule, edited." in p.read_text())
    page.write_text("Changed in Git.")
    assert codes(lambda: e.store.import_bundle(e.admin, str(clone), name="Edited")) == "import-invalid"


# ------------------------------------------------- reminders: a cursor, no push


def test_a_changed_source_is_reported_once_and_rewrites_nothing(env) -> None:  # noqa: F811
    e = env
    fact = publish(e, "Load is 10 rps", {"kind": "observation", "basis": "inferred"})
    rule = publish(e, "One replica", DECISION, [names(fact["revision_id"])])
    publish(e, "Unrelated", DECISION)
    reader = e.p["reader"]
    cursor = e.store.changes_since(reader, e.ws)["cursor"]

    def due(cursor: str) -> tuple[list[tuple[str, dict[str, Any]]], str]:
        """What a session start would show: each changed record with what rests on it."""
        feed = e.store.changes_since(reader, e.ws, cursor)
        changed = {c["entity_id"]: c["entity_kind"] for c in feed["changes"] if c["entity_kind"] in ("item", "artifact")}
        rows = [(i, r) for i, kind in changed.items()
                for r in affected(e, {"kind": kind, "id": i})[1].values() if r["basis_changed"]]
        return rows, feed["cursor"]

    assert due(cursor)[0] == []
    # A draft is not a change to what is published, so it reminds nobody.
    draft(e, "Load is 900 rps", {"kind": "observation", "basis": "inferred"}, item=fact["item_id"])
    assert due(cursor)[0] == []
    publish(e, "Load is 900 rps", {"kind": "observation", "basis": "inferred"}, item=fact["item_id"],
            base=fact["revision_id"])
    rows, later = due(cursor)
    # The source, the affected record and the owner of the decision to revisit.
    assert [(source, r["id"], r["authority"]["owner"]) for source, r in rows] == [
        (fact["item_id"], rule["item_id"], "sprintctl")]
    assert due(later)[0] == []  # once per cursor: the reader sets the frequency
    kept = e.store.read(reader, e.ws, rule["item_id"])
    assert (kept["revision_id"], kept["publication_state"], kept["in_force"]["use"]) == (
        rule["revision_id"], "approved", "governs")


# --------------------------------- item permissions: refused, not ignored


@pytest.mark.parametrize("operation,arguments", [
    ("knowledge.item.create-v1", {"title": "T", "body_md": "b", "readers": ["test:reader:0"]}),
    ("knowledge.artifact.begin-v1", {"name": "a.md", "expected_sha256": sha(b"a"), "expected_size": 1,
                                     "media_type": "text/markdown", "visibility": "private"}),
    ("knowledge.member.set-v1", {"principal_id": "test:x:0", "role": "reader", "item_id": "0" * 26}),
])
def test_served_an_item_permission_is_refused_not_ignored(served, operation, arguments) -> None:  # noqa: F811
    token = "t-admin" if "member" in operation else "t-contrib"
    status, _ = served.code(token, operation, {"workspace_id": served.ws, **arguments})
    assert status in (400, 422)
    assert served.ok("t-contrib", "knowledge.workspace.search-v1", {
        "workspace_id": served.ws, "query": "T", "scope": "working"})["total"] == 0


# ------------------------------- collaboration: recovery from a conflict


def test_the_losing_edit_is_recovered_from_the_conflict(env, tmp_path) -> None:  # noqa: F811
    e = env
    base = publish(e, "Summary")
    texts = {"contrib": "Edit A", "contrib2": "Edit B"}
    drafts = {who: e.store.revision_draft(e.p[who], e.ws, base["item_id"], "Summary", text) for who, text in texts.items()}
    props = {who: e.store.proposal_submit(e.p[who], e.ws, d["revision_id"], base["revision_id"])["proposal_id"]
             for who, d in drafts.items()}
    e.store.proposal_review(e.p["reviewer"], e.ws, props["contrib"], "approve")
    assert codes(lambda: e.store.proposal_review(e.p["reviewer"], e.ws, props["contrib2"], "approve")) == "stale-base"

    # Nothing is lost: the author rereads both texts, merges, and proposes on the current base.
    current = e.store.read(e.p["contrib2"], e.ws, base["item_id"])
    mine = e.store.read(e.p["contrib2"], e.ws, base["item_id"], drafts["contrib2"]["revision_id"])
    assert (current["body_md"], mine["body_md"]) == ("Edit A", "Edit B")
    e.store.proposal_withdraw(e.p["contrib2"], e.ws, props["contrib2"])
    merged = e.store.revision_draft(e.p["contrib2"], e.ws, base["item_id"], "Summary", "Edit A\n\nEdit B",
                                    parent_revision_id=current["revision_id"])
    prop = e.store.proposal_submit(e.p["contrib2"], e.ws, merged["revision_id"], current["revision_id"])
    e.store.proposal_review(e.p["reviewer"], e.ws, prop["proposal_id"], "approve")
    assert e.store.read(e.p["reader"], e.ws, base["item_id"])["body_md"] == "Edit A\n\nEdit B"

    # Each version keeps its author and state, also in the export.
    e.store.export(e.admin, e.ws, str(tmp_path / "b"))
    manifest = json.loads((tmp_path / "b" / "manifest.json").read_text())
    revisions = {r["revision_id"]: r for i in manifest["items"] for r in i["revisions"]}
    assert {revisions[r]["state"] for r in (base["revision_id"], drafts["contrib"]["revision_id"])} == {"superseded"}
    assert revisions[drafts["contrib2"]["revision_id"]]["state"] == "withdrawn"
    assert revisions[merged["revision_id"]]["state"] == "approved"
    assert len(revisions) == 4
