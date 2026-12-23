"""VU-K03: versioned context, end to end, then one regression per defect it exposed.

The qualification uses only public interfaces: the served ``knowledge.*``
operations, the ``WorkspaceStore`` export/import/rebuild methods (operator
operations that are not served) and the ``vuoro-knowledge`` CLI, which alone
answers for Git-authored sources.

Already covered elsewhere and not repeated: role and publication filters
(``test_s6_*``), workspace isolation (``test_s11_*``), tampered and crafted
bundles (``test_s10_import_rejects_*``, ``test_import_*``), orphan reconciliation
(``test_s9_*``) and manifest rechecks (vuoro-knowledge ``test_consumption.py``).
"""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from test_vuoro_adapter_served import EVERY, _connect_as, _runtime_role, serve, served  # noqa: F401  (fixture)
from test_workspace_failure_scenarios import MD, codes, publish_item, sha, upload
from vuoro_knowledge.cli import main as knowledge_cli
from vuoro_workspace import FsObjectStore, Principal, WorkspaceError, WorkspaceStore, migrate_schema
from workspace_fixtures import clock, env, pg_conn, pg_dsn, schema  # noqa: F401  (fixtures)

ADMIN = Principal("test:admin:0", EVERY)
DOC = "---\ndoc_id: churn-method\npurpose: reference\n---\n\n# Churn method\n\nCount accounts, not seats.\n"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _publish(s: Any, data: bytes, **target: Any) -> dict[str, Any]:
    """Begin, upload, finalize and approve one artifact version over the served operations."""
    begun = s.ok("t-contrib", "knowledge.artifact.begin-v1", {
        "workspace_id": s.ws, "expected_sha256": sha(data), "expected_size": len(data),
        "media_type": "text/markdown", **target})
    version = {"workspace_id": s.ws, "version_id": begun["version_id"]}
    s.ok("t-contrib", "knowledge.artifact.upload-v1", {**version, "content_base64": base64.b64encode(data).decode()})
    s.ok("t-contrib", "knowledge.artifact.finalize-v1", version)
    s.ok("t-reviewer", "knowledge.artifact.review-v1", {**version, "decision": "approve", "note": "zanzibar checked"})
    return begun


def _publish_revision(s: Any, revision_id: str, base: str | None) -> None:
    prop = s.ok("t-contrib", "knowledge.proposal.submit-v1", {
        "workspace_id": s.ws, "revision_id": revision_id, "expected_base_revision_id": base})
    s.ok("t-reviewer", "knowledge.proposal.review-v1", {
        "workspace_id": s.ws, "proposal_id": prop["proposal_id"], "decision": "approve"})


def _history(manifest: dict[str, Any], origin_map: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    """Everything a rebuild must preserve, with imported ids mapped back to their source ids."""
    back = {local: source for ids in (origin_map or {}).values() for source, local in ids.items()}

    def original(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: original(v) for k, v in value.items() if k not in ("path", "extraction_state")}
        if isinstance(value, list):
            return sorted((original(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
        return back.get(value, value) if isinstance(value, str) else value

    keys = ("items", "artifacts", "proposals", "relations", "publication_history", "missing")
    return {k: original(manifest[k]) for k in keys}


def test_versioned_context_from_retrieval_to_rebuild(served, pg_dsn, pg_conn, schema, tmp_path, capsys):
    s = served
    store = WorkspaceStore(_connect_as(pg_dsn, s.role)(), FsObjectStore(s.objects_root), schema=schema, runtime_role=s.role)

    def export(name: str, of: WorkspaceStore = store, ws: str = s.ws) -> tuple[Path, dict[str, Any]]:
        out = tmp_path / name
        of.export(ADMIN, ws, str(out))
        return out, json.loads((out / "manifest.json").read_text())

    # -- publish a report derived from a Git document and a reviewed item
    repo = tmp_path / "methods"
    repo.mkdir()
    (repo / "method.md").write_text(DOC)
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "one")
    commit = _git(repo, "rev-parse", "HEAD")
    basis = s.ok("t-contrib", "knowledge.item.create-v1", {
        "workspace_id": s.ws, "title": "Basis", "body_md": "Quagga cohort basis v1"})
    _publish_revision(s, basis["revision_id"], None)
    v1_bytes = "# Report\r\n\r\nQuagga retention improved.\n\u2028 \u00e9\n".encode()
    report = _publish(s, v1_bytes, name="report.md", relations=[
        {"kind": "derived_from", "target_kind": "revision", "target_id": basis["revision_id"]},
        {"kind": "derived_from", "target_kind": "repository_document",
         "target_ref": {"repository": "methods", "commit": commit, "path": "method.md"}}])
    lost = _publish(s, b"quagga appendix\n", name="appendix.md")
    withdrawn = _publish(s, b"quagga confidential figures\n", name="confidential.md")

    # -- a fresh session (a new service over the same store, only the workspace id) retrieves the exact allowed bytes
    fresh = serve(pg_dsn, schema, s.role, s.objects_root.parent)
    download = {"workspace_id": s.ws, "artifact_id": report["artifact_id"]}
    hits = fresh.ok("t-reader", "knowledge.workspace.search-v1", {"workspace_id": s.ws, "query": "quagga improved"})
    assert [(h["id"], h["version_id"]) for h in hits["results"]] == [(report["artifact_id"], report["version_id"])]
    assert "retention" in hits["results"][0]["snippet"] and hits["index_complete"] is True
    got = fresh.ok("t-reader", "knowledge.artifact.download-v1", {**download, "version": hits["results"][0]["version_id"]})
    assert base64.b64decode(got["content_base64"]) == v1_bytes and got["sha256"] == sha(v1_bytes)
    assert got["review_state"] == "approved"

    # -- its original sources are pinned; nothing has changed yet
    sources = {r["target_kind"]: r for r in got["relations"]}
    assert sources["revision"]["target_id"] == basis["revision_id"] and sources["revision"]["target_changed"] is False
    cited = sources["repository_document"]
    assert cited["target_ref"]["commit"] == commit and cited["target_changed"] is None

    # -- changed sources are explicit: the workspace answers for its own versions, Git for its documents
    basis2 = s.ok("t-contrib", "knowledge.revision.draft-v1", {
        "workspace_id": s.ws, "item_id": basis["item_id"], "title": "Basis", "body_md": "Quagga cohort basis v2"})
    _publish_revision(s, basis2["revision_id"], basis["revision_id"])
    (repo / "method.md").write_text(DOC.replace("accounts, not seats", "seats"))
    _git(repo, "commit", "-qam", "two")
    after = fresh.ok("t-reader", "knowledge.artifact.download-v1", download)
    assert after["content_base64"] == got["content_base64"]
    assert {r["target_kind"]: r["target_changed"] for r in after["relations"]} == {
        "revision": True, "repository_document": None}
    capsys.readouterr()
    assert knowledge_cli(["get", "churn-method", "--root", str(repo), "--revision", cited["target_ref"]["commit"]]) == 0
    original = json.loads(capsys.readouterr().out)
    assert "Count accounts, not seats." in original["content"]
    assert original["source"]["revision"] == commit and original["source"]["sha256"] == sha(DOC.encode())
    assert "source-changed" in {n["code"] for n in original["notices"]}
    # Superseded exact versions stay readable as original history.
    old = {"workspace_id": s.ws, "item_id": basis["item_id"], "version": basis["revision_id"]}
    assert fresh.ok("t-reader", "knowledge.item.read-v1", old)["publication_state"] == "superseded"

    # -- withdrawing one artifact removes it from every way out
    feed = {"workspace_id": s.ws}
    secret = {"workspace_id": s.ws, "query": "confidential"}
    assert fresh.ok("t-reader", "knowledge.workspace.search-v1", secret)["total"] == 1
    s.ok("t-admin", "knowledge.artifact.delete-v1", {"workspace_id": s.ws, "artifact_id": withdrawn["artifact_id"]})
    for token, scopes in (("t-reader", ("approved",)), ("t-contrib", ("approved", "working", "history"))):
        for scope in scopes:
            found = fresh.ok(token, "knowledge.workspace.search-v1", {**secret, "scope": scope})
            assert (found["results"], found["total"]) == ([], 0)
        for version in ("latest-approved", withdrawn["version_id"]):
            assert fresh.code(token, "knowledge.artifact.download-v1", {
                "workspace_id": s.ws, "artifact_id": withdrawn["artifact_id"], "version": version,
            }) == (404, "knowledge-not-found")
        changes = [c for c in fresh.ok(token, "knowledge.workspace.changes-v1", feed)["changes"]
                   if c["entity_id"] == withdrawn["artifact_id"]]
        assert changes[-1]["tombstone"] and all(c["payload"] == {} for c in changes[:-1]) and len(changes) > 1
    bundle, _ = export("withdrawn")
    assert withdrawn["artifact_id"] in {t["id"] for t in json.loads((bundle / "manifest.json").read_text())["tombstones"]}
    assert not any(b"confidential" in f.read_bytes() for f in bundle.rglob("*") if f.is_file())

    # -- revoking the principal refuses every way out on the next call
    cursor = fresh.ok("t-reader", "knowledge.workspace.changes-v1", feed)["cursor"]
    s.ok("t-admin", "knowledge.member.set-v1", {
        "workspace_id": s.ws, "principal_id": "test:reader:0", "role": None})
    for operation, arguments in (
            ("knowledge.workspace.search-v1", {"workspace_id": s.ws, "query": "quagga"}),
            ("knowledge.item.read-v1", old),
            ("knowledge.artifact.download-v1", {**download, "version": report["version_id"]}),
            ("knowledge.workspace.changes-v1", feed),
            ("knowledge.workspace.changes-v1", {**feed, "cursor": cursor})):
        assert fresh.code("t-reader", operation, arguments) == (403, "knowledge-forbidden")
    refused = tmp_path / "refused"
    assert codes(lambda: store.export(Principal("test:reader:0", EVERY), s.ws, str(refused))) == "forbidden"
    assert not refused.exists()

    # -- missing bytes are explicit
    (s.objects_root / "ws" / s.ws / "art" / lost["artifact_id"] / lost["version_id"]).unlink()
    gone = {"workspace_id": s.ws, "artifact_id": lost["artifact_id"]}
    assert fresh.code("t-contrib", "knowledge.artifact.download-v1", gone) == (409, "knowledge-object-missing")

    # -- rebuilding the index changes the projection, never the history
    bundle, before = export("before")
    assert [(m["version_id"], m["reason"]) for m in before["missing"]] == [(lost["version_id"], "object-missing")]
    rebuilt = store.rebuild_index(ADMIN, s.ws)
    assert rebuilt["rebuilt"] == [report["version_id"]]
    assert [m["version_id"] for m in rebuilt["missing_objects"]] == [lost["version_id"]]
    again = fresh.ok("t-contrib", "knowledge.workspace.search-v1", {"workspace_id": s.ws, "query": "quagga improved"})
    assert [(h["version_id"], h["snippet"]) for h in again["results"]] == [
        (h["version_id"], h["snippet"]) for h in hits["results"]]
    _, reindexed = export("reindexed")
    assert _history(reindexed) == _history(before)

    # -- export, then import into an empty store: same bytes, same history, same gaps
    empty = f"{schema}_i"
    migrate_schema(pg_conn, empty)
    role = _runtime_role(pg_conn, empty)
    try:
        target = WorkspaceStore(_connect_as(pg_dsn, role)(), FsObjectStore(tmp_path / "second" / "objects"),
                                schema=empty, runtime_role=role)
        imported = target.import_bundle(ADMIN, str(bundle))
        ws, ids = imported["workspace_id"], imported["origin_map"]
        target.member_set(ADMIN, ws, "test:reader:0", "reader")
        _, copy = export("copy", target, ws)
        assert _history(copy, ids) == _history(before)

        moved = serve(pg_dsn, empty, role, tmp_path / "second")
        dl = moved.ok("t-reader", "knowledge.artifact.download-v1", {
            "workspace_id": ws, "artifact_id": ids["artifact"][report["artifact_id"]]})
        assert base64.b64decode(dl["content_base64"]) == v1_bytes
        assert {r["target_kind"]: (r["target_changed"], r["target_ref"]) for r in dl["relations"]} == {
            "revision": (True, None), "repository_document": (None, cited["target_ref"])}
        assert moved.code("t-reader", "knowledge.artifact.download-v1", {
            "workspace_id": ws, "artifact_id": ids["artifact"][lost["artifact_id"]],
        }) == (409, "knowledge-object-missing")
        found = moved.ok("t-reader", "knowledge.workspace.search-v1", {"workspace_id": ws, "query": "appendix"})
        assert found["index_complete"] is False  # the lost text cannot be searched here, and that is said
        assert moved.ok("t-reader", "knowledge.workspace.search-v1", {
            "workspace_id": ws, "query": "confidential"})["total"] == 0
        target.close()
    finally:
        pg_conn.execute(f'DROP SCHEMA IF EXISTS "{empty}" CASCADE')
        pg_conn.execute(f'DROP OWNED BY "{role}"')
        pg_conn.execute(f'DROP ROLE IF EXISTS "{role}"')
        store.close()


# --------------------------------------------------- one regression per defect


def test_feed_drops_the_payload_of_deleted_entities_but_keeps_their_ids(env):
    e = env
    item = e.store.item_create(e.p["contrib"], e.ws, "Secret title", "body")
    keep = e.store.item_create(e.p["contrib"], e.ws, "Kept title", "body")
    art, _ = upload(e, "contrib")
    e.store.artifact_review(e.p["reviewer"], e.ws, art["version_id"], "approve", note="secret note")
    e.store.delete(e.admin, e.ws, "item", item["item_id"])
    e.store.delete(e.admin, e.ws, "artifact", art["artifact_id"])
    for who in ("reader", "contrib"):
        changes = e.store.changes_since(e.p[who], e.ws)["changes"]
        assert "ecret" not in json.dumps(changes)
        assert [c["payload"].keys() for c in changes if c["tombstone"]][-1] == {"deleted_at"}
    created = {c["entity_id"]: c["payload"] for c in changes if c["kind"] == "item.created"}
    assert created == {item["item_id"]: {}, keep["item_id"]: {"title": "Kept title", "state": "draft"}}


def test_relations_say_when_the_pinned_target_was_replaced(env):
    e = env
    item = publish_item(e)
    source, _ = upload(e, "contrib")
    e.store.artifact_review(e.p["reviewer"], e.ws, source["version_id"], "approve")
    rel = [{"kind": "derived_from", "target_kind": "revision", "target_id": item["revision_id"]},
           {"kind": "derived_from", "target_kind": "artifact_version", "target_id": source["version_id"]}]
    data = b"derived\n"
    derived = e.store.artifact_begin(e.p["contrib"], e.ws, expected_sha256=sha(data), expected_size=len(data),
                                     media_type="text/plain", name="derived.txt", relations=rel)
    e.store.artifact_upload(e.p["contrib"], e.ws, derived["version_id"], data)
    e.store.artifact_finalize(e.p["contrib"], e.ws, derived["version_id"])
    e.store.artifact_review(e.p["reviewer"], e.ws, derived["version_id"], "approve")

    def changed():
        got = e.store.download(e.p["reader"], e.ws, derived["artifact_id"])
        return [r["target_changed"] for r in got["relations"]]

    assert changed() == [False, False]
    e.clock.advance(minutes=1)
    draft = e.store.revision_draft(e.p["contrib"], e.ws, item["item_id"], "t", "newer")
    newer, _ = upload(e, "contrib", data=b"newer source\n", artifact_id=source["artifact_id"])
    assert changed() == [False, False]  # unpublished work is not a published change
    prop = e.store.proposal_submit(e.p["contrib"], e.ws, draft["revision_id"], item["revision_id"])
    e.store.proposal_review(e.p["reviewer"], e.ws, prop["proposal_id"], "approve")
    e.store.artifact_review(e.p["reviewer"], e.ws, newer["version_id"], "approve")
    assert changed() == [True, True]


def test_index_reports_and_repairs_missing_text(env, monkeypatch):
    import vuoro_workspace.store as store_module
    from vuoro_workspace.extraction import Extraction

    e = env
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "extract", lambda *_: Extraction("failed", error="boom"))
        art, final = upload(e, "contrib")
    assert final["extraction_state"] == "failed"
    # The reader is not told about an unpublished version; the contributor is told once it is in scope.
    assert e.store.search(e.p["reader"], e.ws, "churn")["index_complete"] is True
    before = e.store.search(e.p["contrib"], e.ws, "churn", scope="working")
    assert (before["total"], before["index_complete"]) == (0, False)
    assert codes(lambda: e.store.rebuild_index(e.p["reviewer"], e.ws)) == "forbidden"
    assert e.store.rebuild_index(e.admin, e.ws)["rebuilt"] == [art["version_id"]]
    after = e.store.search(e.p["contrib"], e.ws, "churn", scope="working")
    assert (after["total"], after["index_complete"]) == (1, True)
    # Lost bytes are reported, and the text already extracted stays searchable.
    (e.objects.root / art["object_key"]).unlink()
    assert e.store.rebuild_index(e.admin, e.ws)["missing_objects"] == [
        {"version_id": art["version_id"], "reason": "object-missing"}]
    assert e.store.search(e.p["contrib"], e.ws, "churn", scope="working")["total"] == 1


def test_import_keeps_the_reason_a_version_was_rejected(env):
    e = env
    bad, final = upload(e, "contrib", expected_sha="0" * 64)
    assert final["reject_reasons"] == ["checksum-mismatch"]
    out = e.tmp / "bundle"
    e.store.export(e.admin, e.ws, str(out))
    copy = e.store.import_bundle(e.admin, str(out))
    version = copy["origin_map"]["artifact_version"][bad["version_id"]]
    assert e.store.artifact_finalize(e.admin, copy["workspace_id"], version)["reject_reasons"] == ["checksum-mismatch"]


def test_import_of_missing_bytes_needs_a_checksum_and_never_trusts_an_active_type(env):
    e = env
    art, _ = upload(e, "contrib")
    (e.objects.root / art["object_key"]).unlink()
    out = e.tmp / "bundle"
    e.store.export(e.admin, e.ws, str(out))
    path = out / "manifest.json"
    manifest = json.loads(path.read_text())
    version = manifest["artifacts"][0]["versions"][0]
    version["media_type"] = "text/html"
    path.write_text(json.dumps(manifest))
    copy = e.store.import_bundle(e.admin, str(out))
    ws, ids = copy["workspace_id"], copy["origin_map"]
    aid, vid = ids["artifact"][art["artifact_id"]], ids["artifact_version"][art["version_id"]]
    # Restoring the exact bytes heals the version; the claimed active type was not kept.
    e.objects.put(f"ws/{ws}/art/{aid}/{vid}", b"other bytes")
    assert codes(lambda: e.store.download(e.admin, ws, aid, vid)) == "object-missing"
    e.objects.put(f"ws/{ws}/art/{aid}/{vid}", MD)
    healed = e.store.download(e.admin, ws, aid, vid)
    assert healed["data"] == MD and healed["media_type"] == "application/octet-stream"
    assert healed["extraction_state"] == "pending"  # the bundle's text did not travel with the lost bytes
    version["sha256"] = None
    path.write_text(json.dumps(manifest))
    with pytest.raises(WorkspaceError) as info:
        e.store.import_bundle(e.admin, str(out))
    assert info.value.code == "import-invalid"


@pytest.mark.parametrize("fate", ["draft", "proposed", "rejected", "withdrawn"])
def test_a_never_approved_target_is_changed_once_a_newer_revision_is_approved(env, fate):
    e, c = env, env.p["contrib"]
    item = publish_item(e)
    base = item["revision_id"]
    e.clock.advance(minutes=1)
    pinned = e.store.revision_draft(c, e.ws, item["item_id"], "t", "D1")["revision_id"]
    if fate != "draft":
        prop = e.store.proposal_submit(c, e.ws, pinned, base)["proposal_id"]
        if fate == "rejected":
            e.store.proposal_review(e.p["reviewer"], e.ws, prop, "reject")
        elif fate == "withdrawn":
            e.store.proposal_withdraw(c, e.ws, prop)
    data = b"derived\n"
    art = e.store.artifact_begin(c, e.ws, expected_sha256=sha(data), expected_size=len(data), media_type="text/plain",
                                 name="d.txt", relations=[
                                     {"kind": "derived_from", "target_kind": "revision", "target_id": pinned}])
    e.store.artifact_upload(c, e.ws, art["version_id"], data)
    e.store.artifact_finalize(c, e.ws, art["version_id"])
    e.store.artifact_review(e.p["reviewer"], e.ws, art["version_id"], "approve")

    def changed(who="contrib"):
        return [r["target_changed"] for r in e.store.download(e.p[who], e.ws, art["artifact_id"])["relations"]]

    assert changed() == [False]  # the approved revision is older than the pinned one
    e.clock.advance(minutes=1)
    newer = e.store.revision_draft(c, e.ws, item["item_id"], "t", "D2")["revision_id"]
    assert changed() == [False]  # not published yet
    prop = e.store.proposal_submit(c, e.ws, newer, base)["proposal_id"]
    e.store.proposal_review(e.p["reviewer"], e.ws, prop, "approve")
    assert changed() == [True]
    assert changed("reader") == []  # a reader still never learns of the unpublished target


def test_rebuild_keeps_working_text_when_the_extractor_is_unavailable(env, monkeypatch):
    import sys

    import vuoro_workspace.store as store_module
    from vuoro_workspace.extraction import Extraction

    e = env
    pdf = b"%PDF-1.4\nnot really a pdf\n"
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "extract", lambda *_: Extraction("ready", "quagga census"))
        art, _ = upload(e, "contrib", data=pdf, media="application/pdf", name="a.pdf")

    def search():
        found = e.store.search(e.p["contrib"], e.ws, "quagga", scope="working")
        return found["total"], found["index_complete"]

    assert search() == (1, True)
    monkeypatch.setitem(sys.modules, "pypdf", None)  # import pypdf now raises ImportError
    report = e.store.rebuild_index(e.admin, e.ws)
    assert search() == (1, True)
    assert e.store.download(e.p["contrib"], e.ws, art["artifact_id"], art["version_id"])["extraction_state"] == "ready"
    assert (report["rebuilt"], report["not_rebuilt"]) == ([], [
        {"version_id": art["version_id"], "reason": "unsupported"}])
    # An insert that fails keeps the old text as well.
    with monkeypatch.context() as patch:
        patch.setattr(store_module, "extract", lambda *_: Extraction("ready", "nul \x00 is refused"))
        assert e.store.rebuild_index(e.admin, e.ws)["not_rebuilt"][0]["reason"] == "failed"
    assert search() == (1, True)


def test_index_is_incomplete_for_a_pdf_without_an_extractor_but_not_for_an_image(env, monkeypatch):
    import sys

    e = env
    monkeypatch.setitem(sys.modules, "pypdf", None)
    upload(e, "contrib", data=b"\x89PNG\r\n\x1a\n rest", media="image/png", name="a.png")
    assert e.store.search(e.p["contrib"], e.ws, "quagga", scope="working")["index_complete"] is True
    _, final = upload(e, "contrib", data=b"%PDF-1.4\nx\n", media="application/pdf", name="a.pdf")
    assert final["extraction_state"] == "unsupported"
    assert e.store.search(e.p["contrib"], e.ws, "quagga", scope="working")["index_complete"] is False


def test_rebuild_skips_an_artifact_deleted_meanwhile(env, monkeypatch):
    e = env
    art, _ = upload(e, "contrib")
    other = e.new_store()
    read = e.objects.get

    def delete_then_read(key):
        data = read(key)
        other.delete(e.admin, e.ws, "artifact", art["artifact_id"])
        other.conn.execute("DELETE FROM extraction WHERE version_id = %s", (art["version_id"],))  # a later purge
        return data

    monkeypatch.setattr(e.objects, "get", delete_then_read)
    report = e.store.rebuild_index(e.admin, e.ws)
    left = e.store.conn.execute("SELECT count(*) AS n FROM extraction WHERE version_id = %s", (art["version_id"],))
    assert left.fetchone()["n"] == 0
    assert (report["rebuilt"], report["not_rebuilt"]) == ([], [])


def _bundle_with_missing_bytes(e: Any, data: bytes = MD, media: str = "text/markdown", **changes: Any):
    art, _ = upload(e, "contrib", data=data, media=media)
    (e.objects.root / art["object_key"]).unlink()
    out = e.tmp / "bundle"
    e.store.export(e.admin, e.ws, str(out))
    manifest = json.loads((out / "manifest.json").read_text())
    manifest["artifacts"][0]["versions"][0].update(changes)
    (out / "manifest.json").write_text(json.dumps(manifest))
    return art, out


@pytest.mark.parametrize("changes", [
    {"reject_reason": 7}, {"reject_reason": ["checksum-mismatch"]}, {"reject_reason": "nul\x00"},
    {"size": -1}, {"size": True}, {"size": 2**63}, {"size": None}, {"media_type": None}])
def test_import_refuses_malformed_version_metadata(env, changes):
    _, out = _bundle_with_missing_bytes(env, **changes)
    with pytest.raises(WorkspaceError) as info:
        env.store.import_bundle(env.admin, str(out))
    assert info.value.code == "import-invalid"


@pytest.mark.parametrize(("claimed", "stored"), [
    ("application/pdf; x=<script>", "application/pdf"), ("image/png;\r\nX-Evil: 1", "image/png"),
    ("IMAGE/PNG", "image/png"), ("image/png\r\nX-Evil: 1", "application/octet-stream")])
def test_import_normalizes_the_type_of_missing_bytes_and_checks_it_when_restored(env, claimed, stored):
    e = env
    art, out = _bundle_with_missing_bytes(e, media_type=claimed)
    copy = e.store.import_bundle(e.admin, str(out))
    ws, ids = copy["workspace_id"], copy["origin_map"]
    aid, vid = ids["artifact"][art["artifact_id"]], ids["artifact_version"][art["version_id"]]

    def exported(name):
        e.store.export(e.admin, ws, str(e.tmp / name))
        return json.loads((e.tmp / name / "manifest.json").read_text())["artifacts"][0]["versions"][0]["media_type"]

    assert exported("still-missing") == stored
    # The restored bytes match the checksum but are Markdown, not the claimed binary type.
    e.objects.put(f"ws/{ws}/art/{aid}/{vid}", MD)
    assert e.store.download(e.admin, ws, aid, vid)["media_type"] == "application/octet-stream"
    assert exported("restored") == "application/octet-stream"
    e.store.import_bundle(e.admin, str(e.tmp / "restored"))
