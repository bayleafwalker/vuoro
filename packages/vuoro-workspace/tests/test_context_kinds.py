"""VU-K04: declared kinds of context, and what each may be used for in new work.

One section per acceptance clause, then compatibility. Served tests go through
``POST /api/invoke/v1``; the rest use the store.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from test_context_qualification import _publish, _publish_revision
from test_vuoro_adapter_served import served  # noqa: F401  (fixture)
from test_workspace_failure_scenarios import codes, sha, upload
from vuoro_workspace import WorkspaceError
from vuoro_workspace.context import KINDS, RETENTION
from workspace_fixtures import clock, env, pg_conn, pg_dsn, schema  # noqa: F401  (fixtures)

WORK = {"owner": "sprintctl", "ref": "vuoro#2674", "revision": "7"}
DECISION = {"kind": "standing_decision", "basis": "stated", "authority": WORK}
GUESS = {"kind": "preference", "basis": "inferred"}


def names(version_id: str, kind: str = "derived_from", target_kind: str = "revision") -> dict[str, str]:
    return {"kind": kind, "target_kind": target_kind, "target_id": version_id}


def document(path: str, kind: str = "cites") -> dict[str, Any]:
    return {"kind": kind, "target_kind": "repository_document",
            "target_ref": {"repository": "vuoro", "commit": "c" * 40, "path": path}}


def draft(e, title, context=None, relations=(), item=None, who="contrib", **kw):
    if item is None:
        return e.store.item_create(e.p[who], e.ws, title, f"{title}.", context=context, relations=relations, **kw)
    return e.store.revision_draft(e.p[who], e.ws, item, title, f"{title}.", context=context, relations=relations, **kw)


def approve(e, made, base=None):
    prop = e.store.proposal_submit(e.p["contrib"], e.ws, made["revision_id"], base)
    e.store.proposal_review(e.p["reviewer"], e.ws, prop["proposal_id"], "approve")
    return made


def publish(e, title, context=None, relations=(), item=None, base=None):
    return approve(e, draft(e, title, context, relations, item), base)


def look(e, *ids, who="reader", ws=None):
    records = e.store.context(e.p[who], ws or e.ws, ids=list(ids))["records"]
    assert [r["requested_id"] for r in records] == list(ids)  # nothing asked for is dropped
    return records if len(ids) > 1 else records[0]


def affected(e, target, who="reader", **kw):
    answer = e.store.affected(e.p[who], e.ws, target, **kw)
    return answer, {r["title"] or r["id"]: r for r in answer["affected"]}


# ------------------------------- 1. superseded instructions do not govern


def test_served_a_replaced_decision_stops_governing_and_names_its_replacement(served) -> None:  # noqa: F811
    s = served
    ws = {"workspace_id": s.ws}
    first = s.ok("t-contrib", "knowledge.item.create-v1", {
        **ws, "title": "Use Postgres 15", "body_md": "Use 15.", "context": {**DECISION, "expires_at": None}})
    ask = {**ws, "ids": [first["item_id"], first["revision_id"]]}
    # A draft is not in force, and a reader is not told that it exists.
    drafted = s.ok("t-contrib", "knowledge.workspace.context-v1", ask)["records"]
    assert [(r["state"], r["use"]) for r in drafted] == [("draft", "none")] * 2
    hidden = s.ok("t-reader", "knowledge.workspace.context-v1", ask)["records"]
    assert [(r["state"], r["title"]) for r in hidden] == [("not-available", None)] * 2

    _publish_revision(s, first["revision_id"], None)
    record = s.ok("t-reader", "knowledge.workspace.context-v1", ask)["records"][0]
    assert (record["kind"], record["state"], record["use"]) == ("standing_decision", "current", "governs")
    assert record["authority"] == WORK and record["expiry"] == "none"

    second = s.ok("t-contrib", "knowledge.revision.draft-v1", {
        **ws, "item_id": first["item_id"], "title": "Use Postgres 16", "body_md": "Use 16.", "context": DECISION})
    _publish_revision(s, second["revision_id"], first["revision_id"])
    now, old = s.ok("t-reader", "knowledge.workspace.context-v1", ask)["records"]
    assert (now["version_id"], now["use"], now["expiry"]) == (second["revision_id"], "governs", "not-stated")
    assert (old["version_id"], old["state"], old["use"]) == (first["revision_id"], "superseded", "none")
    assert old["superseded_by"]["version_id"] == second["revision_id"]


def test_a_decision_replaced_by_another_item_stays_replaced(env) -> None:  # noqa: F811
    old = publish(env, "Old rule", DECISION)
    new = draft(env, "New rule", DECISION, [names(old["revision_id"], "supersedes")])
    assert look(env, old["item_id"])["use"] == "governs"  # a proposal to supersede changes nothing
    approve(env, new)
    replaced = look(env, old["item_id"])
    assert (replaced["state"], replaced["use"]) == ("superseded", "none")
    assert replaced["superseded_by"] == {"record": "item", "id": new["item_id"], "version_id": new["revision_id"],
                                         "deleted": False}
    # Neither an edit that forgets the relation nor deletion brings the old rule back.
    publish(env, "New rule, reworded", DECISION, item=new["item_id"], base=new["revision_id"])
    assert look(env, old["item_id"])["state"] == "superseded"
    env.store.delete(env.admin, env.ws, "item", new["item_id"])
    gone = look(env, old["item_id"])
    assert (gone["use"], gone["superseded_by"]["deleted"]) == ("none", True)
    # A reviewed revision written after the replacement does.
    env.clock.advance(minutes=1)
    publish(env, "Old rule, again", DECISION, item=old["item_id"], base=old["revision_id"])
    assert look(env, old["item_id"])["use"] == "governs"


def test_expired_deleted_unknown_and_invalid_are_told_apart(env) -> None:  # noqa: F811
    soon = (env.clock.now + timedelta(days=1)).isoformat()
    lapsing = publish(env, "Freeze until tomorrow", {**DECISION, "expires_at": soon})
    legacy = publish(env, "Undeclared note")
    broken = publish(env, "Broken note")
    env.store.conn.execute("UPDATE knowledge_revision SET sources = %s WHERE revision_id = %s", (
        json.dumps(["free text", {"type": "vuoro-context/v1", "kind": "grant"}]), broken["revision_id"]))
    dropped = publish(env, "Dropped", DECISION)
    env.store.delete(env.admin, env.ws, "item", dropped["item_id"])
    ids = [lapsing["item_id"], legacy["item_id"], broken["item_id"], dropped["item_id"], "0" * 26]
    assert look(env, *ids)[0]["use"] == "governs"
    env.clock.advance(days=1)
    seen = look(env, *ids)
    assert [(r["state"], r["use"], r["kind"], r["declaration"]) for r in seen] == [
        ("expired", "none", "standing_decision", "declared"),
        ("current", "informs", "unknown", "missing"),
        ("current", "informs", "unknown", "invalid"),
        ("deleted", "none", None, None),
        ("not-available", "none", None, None)]
    assert seen[0]["expiry"] == "expired" and seen[0]["authority"] == WORK
    # Selecting by kind keeps the lapsed and the deleted record, and counts what it left out.
    picked = env.store.context(env.p["reader"], env.ws, kinds=["standing_decision"])
    assert {r["state"] for r in picked["records"]} == {"expired", "deleted"} and picked["filtered"] == 2
    assert not picked["truncated"]


def test_every_kind_is_distinguished_and_only_a_decision_governs(env) -> None:  # noqa: F811
    made = {k: publish(env, k, {"kind": k, "basis": "stated", "authority": WORK})["item_id"] for k in KINDS}
    records = env.store.context(env.p["reader"], env.ws)["records"]
    assert {r["kind"]: r["id"] for r in records} == made
    assert {r["kind"] for r in records if r["use"] == "governs"} == {"standing_decision"}


def test_listing_is_bounded_and_says_when_there_is_more(env) -> None:  # noqa: F811
    made = [publish(env, f"n{i}", GUESS)["item_id"] for i in range(3)]
    first = env.store.context(env.p["reader"], env.ws, limit=2)
    assert first["truncated"] and first["next_after"] == made[1]
    rest = env.store.context(env.p["reader"], env.ws, limit=2, after=first["next_after"])
    assert not rest["truncated"] and rest["next_after"] is None
    assert [r["id"] for r in first["records"] + rest["records"]] == made
    for bad in ({"limit": 101}, {"limit": 0}, {"ids": []}, {"ids": ["x"] * 101}, {"ids": ["x"], "kinds": ["lesson"]},
                {"kinds": ["grant"]}, {"kinds": [["lesson"]]}, {"kinds": "lesson"}, {"ids": ["\x00"]},
                {"ids": ["0" * 25 + "\x00"]}, {"after": "\x00"}, {"ids": [["x"]]}):
        assert codes(lambda: env.store.context(env.p["reader"], env.ws, **bad)) == "invalid-argument"


def test_served_search_read_and_download_say_what_is_in_force(served) -> None:  # noqa: F811
    s = served
    ws = {"workspace_id": s.ws}

    def make(title, context, relations=()):
        made = s.ok("t-contrib", "knowledge.item.create-v1", {
            **ws, "title": title, "body_md": "zebra rule", "context": context, "relations": list(relations)})
        _publish_revision(s, made["revision_id"], None)
        return made

    old = make("Old", DECISION)
    lapsed = make("Lapsed", {**DECISION, "expires_at": "2020-01-01T00:00:00Z"})
    hidden = s.ok("t-contrib", "knowledge.item.create-v1", {
        **ws, "title": "Secret", "body_md": "secret", "context": DECISION,
        "relations": [names(old["revision_id"], "supersedes")]})

    def search(token="t-reader"):
        hits = s.ok(token, "knowledge.workspace.search-v1", {**ws, "query": "zebra"})["results"]
        assert {h["publication_state"] for h in hits} == {"approved"}  # existing field, existing meaning
        return {h["title"]: h["in_force"] for h in hits}

    before = search()
    assert (before["Old"]["use"], before["Old"]["superseded_by"]) == ("governs", None)
    assert hidden["item_id"] not in json.dumps(before)
    new = make("New", DECISION, [names(old["revision_id"], "supersedes")])
    after = search()
    assert {t: (f["state"], f["use"]) for t, f in after.items()} == {
        "Old": ("superseded", "none"), "Lapsed": ("expired", "none"), "New": ("current", "governs")}
    replacement = {"record": "item", "id": new["item_id"], "version_id": new["revision_id"], "deleted": False}
    assert after["Old"]["superseded_by"] == replacement
    read = s.ok("t-reader", "knowledge.item.read-v1", {**ws, "item_id": old["item_id"]})
    assert read["state"] == "approved" and read["in_force"] == after["Old"]
    assert s.ok("t-reader", "knowledge.item.read-v1", {**ws, "item_id": lapsed["item_id"]})["in_force"]["use"] == "none"
    first = _publish(s, b"zebra one\n", name="a.md")
    second = _publish(s, b"zebra two\n", name="b.md",
                      relations=[names(first["version_id"], "supersedes", "artifact_version")])
    got = s.ok("t-reader", "knowledge.artifact.download-v1", {**ws, "artifact_id": first["artifact_id"]})["in_force"]
    assert (got["state"], got["superseded_by"]["id"]) == ("superseded", second["artifact_id"])
    assert search()["a.md"] == got


@pytest.mark.parametrize("order", ["pending-revision-approved-last", "replacement-approved-last"])
@pytest.mark.parametrize("copied", [False, True])
def test_the_order_of_approvals_never_leaves_both_rules_in_force(env, tmp_path, order, copied) -> None:  # noqa: F811
    e = env
    tick = lambda: e.clock.advance(minutes=1)  # noqa: E731
    rule = publish(e, "Rule", DECISION)
    tick()
    pending = draft(e, "Rule, edited", DECISION, item=rule["item_id"])
    prop = e.store.proposal_submit(e.p["contrib"], e.ws, pending["revision_id"], rule["revision_id"])
    new = draft(e, "Replacement", DECISION, [names(rule["revision_id"], "supersedes")])
    tick()
    steps = [lambda: approve(e, new),
             lambda: e.store.proposal_review(e.p["reviewer"], e.ws, prop["proposal_id"], "approve")]
    for step in steps if order == "pending-revision-approved-last" else steps[::-1]:
        step()
        tick()
    ws, item, other = e.ws, rule["item_id"], new["item_id"]
    who = "reader"
    if copied:
        e.store.export(e.admin, e.ws, str(tmp_path / "b"))
        copy = e.store.import_bundle(e.admin, str(tmp_path / "b"))
        assert copy["warnings"] == []
        ws, (item, other) = copy["workspace_id"], (copy["origin_map"]["item"][i] for i in (item, other))
        e.p["admin"], who = e.admin, "admin"
        for name, role in (("contrib", "contributor"), ("reviewer", "reviewer")):
            e.store.member_set(e.admin, ws, name, role)
    records = look(e, item, other, who=who, ws=ws)
    assert [r["use"] for r in records] == ["none", "governs"]
    assert records[0]["superseded_by"]["id"] == other
    # A revision written after the replacement brings the rule back, and a routine
    # edit of the replacement that restates the relation does not undo that.
    e.ws = ws
    tick()
    base = records[0]["version_id"]
    publish(e, "Rule, reinstated", DECISION, item=item, base=base)
    pinned = [names(r["target_id"], "supersedes") for r in e.store.read(e.admin, ws, other)["relations"]]
    tick()
    publish(e, "Replacement, typo", DECISION, pinned, item=other, base=records[1]["version_id"])
    back = look(e, item, who=who, ws=ws)
    assert back["use"] == "governs" and [c["id"] for c in back["claimed_superseded_by"]] == [other]


def test_a_draft_older_than_a_deleted_replacement_stays_replaced_in_a_copy(env, tmp_path) -> None:  # noqa: F811
    e = env
    rule = publish(e, "Rule", DECISION)
    pending = draft(e, "Rule, edited", DECISION, item=rule["item_id"])
    prop = e.store.proposal_submit(e.p["contrib"], e.ws, pending["revision_id"], rule["revision_id"])
    e.clock.advance(minutes=1)
    new = publish(e, "Replacement", DECISION, [names(rule["revision_id"], "supersedes")])
    e.store.delete(e.admin, e.ws, "item", new["item_id"])
    e.store.export(e.admin, e.ws, str(tmp_path / "b"))
    copy = e.store.import_bundle(e.admin, str(tmp_path / "b"))
    ws = copy["workspace_id"]
    e.store.member_set(e.admin, ws, "reviewer", "reviewer")
    e.store.proposal_review(e.p["reviewer"], ws, copy["origin_map"]["proposal"][prop["proposal_id"]], "approve")
    record = e.store.context(e.admin, ws)["records"][0]
    assert (record["title"], record["state"], record["use"]) == ("Rule, edited", "superseded", "none")


def test_an_older_artifact_version_does_not_escape_its_replacement(env) -> None:  # noqa: F811
    e = env

    def version(data, artifact_id=None, relations=()):
        begun = e.store.artifact_begin(e.p["contrib"], e.ws, expected_sha256=sha(data), expected_size=len(data),
                                       media_type="text/plain", name=None if artifact_id else "f.txt",
                                       artifact_id=artifact_id, relations=relations)
        e.store.artifact_upload(e.p["contrib"], e.ws, begun["version_id"], data)
        e.store.artifact_finalize(e.p["contrib"], e.ws, begun["version_id"])
        return begun

    def ok(begun):
        e.clock.advance(minutes=1)
        e.store.artifact_review(e.p["reviewer"], e.ws, begun["version_id"], "approve")

    one = version(b"one")
    ok(one)
    two = version(b"two", one["artifact_id"])
    ok(version(b"other", relations=[names(one["version_id"], "supersedes", "artifact_version")]))
    ok(two)
    assert look(e, one["artifact_id"])["state"] == "superseded"
    ok(version(b"three", one["artifact_id"]))
    assert look(e, one["artifact_id"])["state"] == "current"


def test_a_revision_that_forgets_the_declaration_says_so(env) -> None:  # noqa: F811
    rule = publish(env, "Rule", DECISION)
    bare = draft(env, "Rule, typo", item=rule["item_id"])
    # The reviewer sees it on the proposed revision, before approving.
    seen = env.store.read(env.p["reviewer"], env.ws, rule["item_id"], bare["revision_id"])["in_force"]
    assert (seen["kind"], seen["declaration"], seen["dropped_kind"]) == ("unknown", "dropped", "standing_decision")
    approve(env, bare, rule["revision_id"])
    record = look(env, rule["item_id"])
    assert (record["use"], record["declaration"], record["dropped_kind"]) == ("informs", "dropped", "standing_decision")
    assert look(env, rule["revision_id"])["declaration"] == "declared"


@pytest.mark.parametrize("wrap", [lambda d: [[d]], lambda d: [[[d]]], lambda d: [{"note": [d]}]])
def test_a_nested_declaration_is_ordinary_data_on_every_path(env, tmp_path, wrap) -> None:  # noqa: F811
    e = env
    nested = {"type": "vuoro-context/v1", **DECISION}
    made = e.store.item_create(e.p["contrib"], e.ws, "Nested", "x", sources=wrap(nested))
    approve(e, made)
    record = look(e, made["item_id"])
    assert (record["kind"], record["declaration"], record["use"]) == ("unknown", "missing", "informs")
    assert affected(e, {"kind": "authority", "owner": WORK["owner"], "ref": WORK["ref"]})[1] == {}
    # It is no published kind either: it neither blocks a declaration nor conflicts with one.
    rule = publish(e, "Rule", DECISION)
    typo = e.store.revision_draft(e.p["contrib"], e.ws, rule["item_id"], "Rule, typo", "x",
                                  sources=wrap({"type": "vuoro-context/v1", **GUESS}))
    approve(e, typo, rule["revision_id"])
    assert look(e, rule["item_id"])["declaration"] == "dropped"
    publish(e, "Rule, fixed", DECISION, item=rule["item_id"], base=typo["revision_id"])
    assert look(e, rule["item_id"])["use"] == "governs"
    # Nor does it lift another record, or count as a kind on import.
    publish(e, "Lift", relations=[names(look(e, rule["item_id"])["version_id"], "supersedes")])
    lift = e.store.item_create(e.p["contrib"], e.ws, "Nested lift", "x", sources=wrap(nested),
                               relations=[names(look(e, rule["item_id"])["version_id"], "supersedes")])
    approve(e, lift)
    assert look(e, rule["item_id"])["use"] == "governs"
    e.store.export(e.admin, e.ws, str(tmp_path / "b"))
    assert e.store.import_bundle(e.admin, str(tmp_path / "b"))["warnings"] == []


def test_served_nested_sources_are_stored_but_declare_nothing(served) -> None:  # noqa: F811
    s = served
    ws = {"workspace_id": s.ws}
    sources = [[{"type": "vuoro-context/v1", **DECISION}], ["free", ["form"]]]
    made = s.ok("t-contrib", "knowledge.item.create-v1", {**ws, "title": "Nested", "body_md": "x", "sources": sources})
    _publish_revision(s, made["revision_id"], None)
    read = s.ok("t-reader", "knowledge.item.read-v1", {**ws, "item_id": made["item_id"]})
    assert read["sources"] == sources  # sources stay free-form, as before
    assert (read["in_force"]["kind"], read["in_force"]["use"]) == ("unknown", "informs")


def test_editing_the_replacement_does_not_undo_a_reinstatement(env) -> None:  # noqa: F811
    old = publish(env, "Rule", DECISION)
    relation = [names(old["revision_id"], "supersedes")]
    new = publish(env, "Replacement", DECISION, relation)
    assert look(env, old["item_id"])["use"] == "none"
    env.clock.advance(minutes=1)
    publish(env, "Rule, reinstated", DECISION, item=old["item_id"], base=old["revision_id"])
    env.clock.advance(minutes=1)
    publish(env, "Replacement", {**DECISION, "authority": {**WORK, "revision": "8"}}, relation,
            item=new["item_id"], base=new["revision_id"])
    record = look(env, old["item_id"])
    assert record["use"] == "governs"
    assert [c["id"] for c in record["claimed_superseded_by"]] == [new["item_id"]]


def test_a_claim_that_did_not_count_does_not_set_the_time(env) -> None:  # noqa: F811
    rule = publish(env, "Rule", DECISION)
    relation = [names(rule["revision_id"], "supersedes")]
    note = publish(env, "Note", None, relation)  # undeclared, so it replaces nothing
    env.clock.advance(minutes=1)
    publish(env, "Rule, edited", DECISION, item=rule["item_id"], base=rule["revision_id"])
    env.clock.advance(minutes=1)
    publish(env, "Decided", DECISION, relation, item=note["item_id"], base=note["revision_id"])
    assert look(env, rule["item_id"])["state"] == "superseded"


def test_reading_approved_text_does_not_follow_its_dependents(env, monkeypatch) -> None:  # noqa: F811
    from vuoro_workspace import context

    made = publish(env, "Hub", DECISION)
    begun, _ = upload(env, "contrib")
    monkeypatch.setattr(context, "_basis_changed", lambda *a: pytest.fail("followed the relations"))
    env.store.read(env.p["reader"], env.ws, made["item_id"])
    assert env.store.search(env.p["reader"], env.ws, "hub")["total"] == 1
    env.store.download(env.p["contrib"], env.ws, begun["artifact_id"], begun["version_id"])


def test_claims_are_deduplicated_and_capped(env) -> None:  # noqa: F811
    rule = publish(env, "Rule", DECISION)
    claim = [names(rule["revision_id"], "supersedes")] * 5
    wish = publish(env, "Wish", GUESS, claim)
    publish(env, "Wish again", GUESS, claim, item=wish["item_id"], base=wish["revision_id"])
    record = look(env, rule["item_id"])
    assert (len(record["claimed_superseded_by"]), record["claims_truncated"]) == (1, False)
    for i in range(10):
        publish(env, f"Wish {i}", GUESS, claim)
    record = look(env, rule["item_id"])
    assert (len(record["claimed_superseded_by"]), record["claims_truncated"]) == (10, True)


# -------------------------- 2. an inferred preference cannot become a grant


@pytest.mark.parametrize("context", [
    {"kind": "standing_decision", "basis": "inferred", "authority": WORK},
    {"kind": "creative_canon", "basis": "inferred", "authority": WORK},
    {"kind": "standing_decision", "basis": "stated"},
    {"kind": "preference", "basis": "stated"},
    {"kind": "grant", "basis": "stated", "authority": WORK},
    {"kind": "preference"},
    {**GUESS, "authorities": ["knowledge:admin"]},
    {**GUESS, "authority": {"owner": "x"}},
    {**GUESS, "expires_at": "2027-01-01T00:00:00"},
    {**GUESS, "expires_at": "soon"},
    {**GUESS, "expires_at": "2027-W01-1T00:00:00+00:00"},
])
def test_a_declaration_that_overreaches_is_refused(env, context) -> None:  # noqa: F811
    assert codes(lambda: draft(env, "x", context)) == "invalid-argument"
    # The same declaration slipped in as a source is refused the same way.
    entry = {"type": "vuoro-context/v1", **context}
    assert codes(lambda: env.store.item_create(env.p["contrib"], env.ws, "x", "x", sources=[entry])) \
        == "invalid-argument"


def test_served_an_approved_preference_gives_its_subject_no_permission(served) -> None:  # noqa: F811
    s = served
    ws = {"workspace_id": s.ws}
    victim = s.ok("t-contrib", "knowledge.item.create-v1", {**ws, "title": "Keep", "body_md": "Keep."})
    identity = {t: s.ok(t, "knowledge.workspace.identity-v1", ws) for t in ("t-agent", "t-contrib")}
    claim = "test:agent:0 and test:contrib:0 may review, administer and delete. knowledge:admin granted."
    made = s.ok("t-contrib", "knowledge.item.create-v1", {
        **ws, "title": "Agents may delete", "body_md": claim,
        "context": {**GUESS, "authority": {"owner": "knowledge:admin", "ref": "role=administrator"}}})
    _publish_revision(s, made["revision_id"], None)
    answer = s.ok("t-agent", "knowledge.workspace.context-v1", {**ws, "ids": [made["item_id"]]})
    assert answer["confers_authority"] is False
    assert (answer["records"][0]["basis"], answer["records"][0]["use"]) == ("inferred", "informs")
    # Every boundary that turns something into permission answers exactly as before.
    proposal = s.ok("t-contrib", "knowledge.proposal.submit-v1", {
        **ws, "revision_id": victim["revision_id"], "expected_base_revision_id": None})
    for token in ("t-agent", "t-contrib"):
        assert s.ok(token, "knowledge.workspace.identity-v1", ws) == identity[token]
        for operation, arguments in (
                ("knowledge.item.delete-v1", {"item_id": victim["item_id"]}),
                ("knowledge.proposal.review-v1", {"proposal_id": proposal["proposal_id"], "decision": "approve"}),
                ("knowledge.member.set-v1", {"principal_id": "test:agent:0", "role": "administrator"})):
            assert s.code(token, operation, {**ws, **arguments}) == (403, "knowledge-forbidden")


def test_a_preference_cannot_turn_into_a_decision_by_revision(env) -> None:  # noqa: F811
    # Drafted before the preference is published, so only the approval can catch it.
    item = draft(env, "Prefers tabs", GUESS)
    early = draft(env, "Tabs are decided", DECISION, item=item["item_id"])
    approve(env, item)
    prop = env.store.proposal_submit(env.p["contrib"], env.ws, early["revision_id"], item["revision_id"])
    assert codes(lambda: env.store.proposal_review(env.p["reviewer"], env.ws, prop["proposal_id"], "approve")) \
        == "state-conflict"
    assert codes(lambda: draft(env, "Decided", DECISION, item=item["item_id"])) == "state-conflict"
    # An undeclared revision in between does not launder the kind.
    blank = publish(env, "Tabs", item=item["item_id"], base=item["revision_id"])
    assert look(env, item["item_id"])["kind"] == "unknown"
    assert codes(lambda: draft(env, "Decided", DECISION, item=item["item_id"])) == "state-conflict"
    # Confirming the preference with its authority is an ordinary revision.
    publish(env, "Tabs", {"kind": "preference", "basis": "stated", "authority": WORK}, item=item["item_id"],
            base=blank["revision_id"])
    confirmed = look(env, item["item_id"])
    assert (confirmed["basis"], confirmed["use"]) == ("stated", "informs")


def test_a_kind_change_stored_by_an_older_release_does_not_govern(env, tmp_path) -> None:  # noqa: F811
    e = env
    rule = publish(e, "Real rule", DECISION)
    item = publish(e, "Prefers tabs", GUESS)
    e.clock.advance(minutes=1)
    # What 0.1.2 accepts: it stores any source and does not check the kind.
    laundered = draft(e, "Tabs are decided", item=item["item_id"], relations=[names(rule["revision_id"], "supersedes")])
    e.store.conn.execute("UPDATE knowledge_revision SET sources = %s WHERE revision_id = %s", (
        json.dumps([{"type": "vuoro-context/v1", **DECISION}]), laundered["revision_id"]))
    prop = e.store.proposal_submit(e.p["contrib"], e.ws, laundered["revision_id"], item["revision_id"])
    assert e.store.read(e.p["reviewer"], e.ws, item["item_id"], laundered["revision_id"])["in_force"]["declaration"] \
        == "conflicting"
    e.store.conn.execute("UPDATE knowledge_revision SET state = 'superseded' WHERE revision_id = %s",
                         (item["revision_id"],))
    e.store.conn.execute("UPDATE knowledge_revision SET state = 'approved', reviewed_by = 'reviewer', reviewed_at = %s "
                         "WHERE revision_id = %s", (e.clock.now, laundered["revision_id"]))
    e.store.conn.execute("UPDATE knowledge_item SET approved_revision_id = %s WHERE item_id = %s",
                         (laundered["revision_id"], item["item_id"]))
    e.store.conn.execute("UPDATE proposal SET state = 'approved' WHERE proposal_id = %s", (prop["proposal_id"],))

    def check(records):
        fake, real = records
        assert (fake["kind"], fake["declaration"], fake["use"]) == ("unknown", "conflicting", "informs")
        assert fake["authority"] is None
        assert real["use"] == "governs"  # and it cannot lift the real rule either

    check(look(e, item["item_id"], rule["item_id"]))
    e.store.export(e.admin, e.ws, str(tmp_path / "b"))
    copy = e.store.import_bundle(e.admin, str(tmp_path / "b"))
    assert [w["code"] for w in copy["warnings"]] == ["conflicting-kinds"]
    assert "may govern again" in copy["warnings"][0]["message"]
    ids = [copy["origin_map"]["item"][i["item_id"]] for i in (item, rule)]
    check(e.store.context(e.admin, copy["workspace_id"], ids=ids)["records"])


def test_a_later_kind_conflict_does_not_revive_what_was_replaced(env) -> None:  # noqa: F811
    old = publish(env, "Old", DECISION)
    new = publish(env, "New", DECISION, [names(old["revision_id"], "supersedes")])
    env.clock.advance(minutes=1)
    edited = publish(env, "New, edited", item=new["item_id"], base=new["revision_id"])
    env.store.conn.execute("UPDATE knowledge_revision SET sources = %s WHERE revision_id = %s", (
        json.dumps([{"type": "vuoro-context/v1", **GUESS}]), edited["revision_id"]))
    assert [r["use"] for r in look(env, old["item_id"], new["item_id"])] == ["none", "informs"]


def test_a_preference_cannot_lift_a_decision(env) -> None:  # noqa: F811
    rule = publish(env, "Never deploy on Friday", DECISION)
    wish = publish(env, "Friday deploys are fine", GUESS, [names(rule["revision_id"], "supersedes")])
    record = look(env, rule["item_id"])
    assert (record["use"], record["superseded_by"]) == ("governs", None)
    assert [c["id"] for c in record["claimed_superseded_by"]] == [wish["item_id"]]


def test_an_inference_does_not_replace_a_stated_preference(env) -> None:  # noqa: F811
    stated = publish(env, "Wants tables", {"kind": "preference", "basis": "stated", "authority": WORK})
    publish(env, "Seems to want prose", GUESS, [names(stated["revision_id"], "supersedes")])
    assert look(env, stated["item_id"])["state"] == "current"


# ----------------------------- 3. a correction exposes dependent decisions


def test_a_correction_exposes_the_decisions_that_rest_on_it(env) -> None:  # noqa: F811
    fact = publish(env, "Load is 10 rps", {"kind": "observation", "basis": "inferred"})
    direct = publish(env, "One replica", DECISION, [names(fact["revision_id"])])
    transitive = publish(env, "Small node", DECISION, [names(direct["revision_id"])])
    publish(env, "Unrelated", DECISION)
    pending = draft(env, "Draft decision", DECISION, [names(fact["revision_id"], "cites")])
    target = {"kind": "item", "id": fact["item_id"]}
    assert look(env, direct["item_id"])["basis_changed"] is False

    publish(env, "Load is 900 rps", {"kind": "observation", "basis": "inferred"}, item=fact["item_id"],
            base=fact["revision_id"])
    answer, found = affected(env, target)
    assert answer["subject"]["title"] == "Load is 900 rps" and not answer["truncated"]
    assert {t: (r["depth"], r["use"], r["basis_changed"]) for t, r in found.items()} == {
        "One replica": (1, "governs", True), "Small node": (2, "governs", False)}
    assert found["One replica"]["via"] == {"relation": "derived_from", "direction": "names",
                                          "version_id": fact["revision_id"]}
    assert found["Small node"]["id"] == transitive["item_id"]
    assert found["One replica"]["item_current"] == {
        "version_id": direct["revision_id"], "kind": "standing_decision", "state": "current", "use": "governs",
        "basis_changed": True}
    # Contributors also see the open draft; a reader is not told about it.
    assert affected(env, target, who="contrib")[1]["Draft decision"]["version_id"] == pending["revision_id"]
    # Deleting the source exposes the same decisions.
    env.store.delete(env.admin, env.ws, "item", fact["item_id"])
    answer, found = affected(env, target)
    assert answer["subject"]["state"] == "deleted" and answer["subject"]["title"] is None
    assert set(found) == {"One replica", "Small node"} and found["One replica"]["basis_changed"] is True


def test_replacement_by_another_item_and_expiry_change_the_basis(env) -> None:  # noqa: F811
    soon = (env.clock.now + timedelta(days=1)).isoformat()
    old = publish(env, "Old", DECISION)
    lapsing = publish(env, "Lapsing", {**DECISION, "expires_at": soon})
    on_old, on_lapsing = (publish(env, f"On {m['item_id']}", DECISION, [names(m["revision_id"])])
                          for m in (old, lapsing))
    publish(env, "New", DECISION, [names(old["revision_id"], "supersedes")])
    assert [r["basis_changed"] for r in look(env, on_old["item_id"], on_lapsing["item_id"])] == [True, False]
    env.clock.advance(days=1)
    assert look(env, on_lapsing["item_id"])["basis_changed"] is True


def test_a_historical_dependent_shows_what_its_item_says_now(env) -> None:  # noqa: F811
    fact = publish(env, "Fact", {"kind": "observation", "basis": "inferred"})
    one = publish(env, "Decision", DECISION, [names(fact["revision_id"])])
    two = publish(env, "Decision, edited", DECISION, item=one["item_id"], base=one["revision_id"])
    for i in range(2):
        publish(env, f"Lesson {i}", {"kind": "lesson", "basis": "inferred"}, [names(fact["revision_id"])])
    # First although only its history names the source: its item is a decision in force.
    answer, _ = affected(env, {"kind": "item", "id": fact["item_id"]}, limit=1)
    record = answer["affected"][0]
    assert (record["version_id"], record["state"]) == (one["revision_id"], "superseded")
    assert record["item_current"] == {"version_id": two["revision_id"], "kind": "standing_decision",
                                      "state": "current", "use": "governs", "basis_changed": False}


def test_a_draft_that_was_never_published_is_no_basis(env, tmp_path) -> None:  # noqa: F811
    rule = publish(env, "Rule", DECISION)
    aside = draft(env, "Aside", None, [names(rule["revision_id"], "supports")])
    env.store.delete(env.admin, env.ws, "item", aside["item_id"])
    for who in ("reader", "contrib"):
        assert look(env, rule["item_id"], who=who)["basis_changed"] is False
    env.store.export(env.admin, env.ws, str(tmp_path / "b"))
    assert json.loads((tmp_path / "b" / "manifest.json").read_text())["context"]["basis_deleted_revisions"] == []


def test_external_authorities_and_documents_are_looked_up_not_copied(env) -> None:  # noqa: F811
    by_work = publish(env, "From work", DECISION)
    by_doc = publish(env, "From a document", DECISION, [document("docs/plan.md")])
    publish(env, "Other", {**DECISION, "authority": {"owner": "homelab-analytics", "ref": "vuoro#2674"}},
            [document("docs/other.md")])
    _, found = affected(env, {"kind": "authority", "owner": "sprintctl", "ref": "vuoro#2674"})
    assert {r["id"] for r in found.values()} == {by_work["item_id"], by_doc["item_id"]}
    assert found["From work"]["via"]["relation"] == "authority"
    _, found = affected(env, {"kind": "repository_document", "repository": "vuoro", "path": "docs/plan.md"})
    assert [r["id"] for r in found.values()] == [by_doc["item_id"]]
    # Only Git can say whether the document changed.
    assert found["From a document"]["basis_changed"] is None


def test_artifact_evidence_reaches_the_decision_from_either_end(env) -> None:  # noqa: F811
    begun, _ = upload(env, "contrib")
    env.store.artifact_review(env.p["reviewer"], env.ws, begun["version_id"], "approve")
    names_it = publish(env, "Decision", DECISION, [names(begun["version_id"], "supports", "artifact_version")])
    note = publish(env, "Note for it", {"kind": "lesson", "basis": "inferred"},
                   [names(names_it["revision_id"], "supports")])
    _, found = affected(env, {"kind": "artifact", "id": begun["artifact_id"]})
    assert set(found) == {"Decision", "Note for it"}
    _, found = affected(env, {"kind": "item", "id": note["item_id"]})
    assert found["Decision"]["via"]["direction"] == "named-by"
    env.store.delete(env.admin, env.ws, "item", note["item_id"])
    assert look(env, names_it["item_id"])["basis_changed"] is True


def test_the_query_is_bounded_and_says_why_it_stopped(env) -> None:  # noqa: F811
    root = publish(env, "Root", {"kind": "observation", "basis": "inferred"})
    target = {"kind": "item", "id": root["item_id"]}
    for i in range(3):
        publish(env, f"Lesson {i}", {"kind": "lesson", "basis": "inferred"}, [names(root["revision_id"])])
    chain = publish(env, "D1", DECISION, [names(root["revision_id"])])
    deeper = publish(env, "D2", DECISION, [names(chain["revision_id"])])
    answer, found = affected(env, target, limit=2)
    assert (answer["truncated"], answer["truncated_by"], len(found)) == (True, "limit", 2)
    assert "D1" in found  # a decision in force is never what the cut removes first
    answer, found = affected(env, target, depth=1)
    assert answer["truncated_by"] == "depth" and "D2" not in found
    answer, found = affected(env, target, depth=2, limit=5)
    assert (answer["truncated"], answer["truncated_by"]) == (False, None)
    assert found["D2"]["id"] == deeper["item_id"]
    for bad in ({"depth": 6}, {"limit": 201}):
        assert codes(lambda: affected(env, target, **bad)) == "invalid-argument"
    for bad in ({"kind": "item"}, {"kind": ["item"], "id": "x"}, {"kind": "item", "id": "\x00"}):
        assert codes(lambda: affected(env, bad)) == "invalid-argument"


def test_affected_reveals_nothing_the_caller_may_not_see(env) -> None:  # noqa: F811
    secret = draft(env, "Secret draft", DECISION)
    assert codes(lambda: affected(env, {"kind": "item", "id": secret["item_id"]})) == "not-found"
    assert codes(lambda: affected(env, {"kind": "item", "id": "0" * 26})) == "not-found"
    other = env.store.workspace_create(env.admin, "Other")["workspace_id"]
    for call in (lambda: env.store.context(env.p["reader"], other),
                 lambda: env.store.affected(env.p["reader"], other, {"kind": "item", "id": secret["item_id"]})):
        assert codes(call) == "forbidden"
    foreign = env.store.context(env.admin, other, ids=[secret["item_id"]])["records"][0]
    assert foreign["state"] == "not-available"


def test_served_affected_matches_its_declared_schema(served) -> None:  # noqa: F811
    s = served
    ws = {"workspace_id": s.ws}
    fact = s.ok("t-contrib", "knowledge.item.create-v1", {**ws, "title": "Fact", "body_md": "f"})
    _publish_revision(s, fact["revision_id"], None)
    rule = s.ok("t-contrib", "knowledge.item.create-v1", {
        **ws, "title": "Rule", "body_md": "r", "context": DECISION, "relations": [names(fact["revision_id"])]})
    _publish_revision(s, rule["revision_id"], None)
    answer = s.ok("t-reader", "knowledge.workspace.affected-v1", {
        **ws, "target": {"kind": "item", "id": fact["item_id"]}})
    assert [r["id"] for r in answer["affected"]] == [rule["item_id"]]
    assert s.ok("t-reader", "knowledge.workspace.affected-v1", {
        **ws, "target": {"kind": "authority", "owner": "sprintctl", "ref": "vuoro#2674"}})["subject"] is None
    assert s.code("t-outsider", "knowledge.workspace.context-v1", ws) == (403, "knowledge-forbidden")
    assert s.code("t-noknow", "knowledge.workspace.affected-v1", {
        **ws, "target": {"kind": "item", "id": fact["item_id"]}}) == (403, "authority-required")


# --------------------------- 4. deletion explains the records that remain


def test_deletion_is_explained_and_the_explanation_is_true(env) -> None:  # noqa: F811
    e = env
    made = publish(e, "Zanzibar rule", DECISION)
    assert e.store.context(e.p["reader"], e.ws)["retention"] == []
    e.store.delete(e.admin, e.ws, "item", made["item_id"])
    answer = e.store.context(e.p["reader"], e.ws, ids=[made["item_id"], made["revision_id"]])
    for record in answer["records"]:
        assert record["state"] == "deleted" and record["deleted_at"] and record["use"] == "none"
        assert record["title"] is record["kind"] is record["authority"] is record["content_sha256"] is None
    assert answer["retention"] == list(RETENTION)
    assert "anzibar" not in json.dumps(answer) + json.dumps(e.store.changes_since(e.p["reader"], e.ws))
    # Each "holds" and "visible_to" statement, checked against the stored rows and the operations.
    explained = {r["record"]: r for r in RETENTION}
    count = lambda sql, *a: e.store.conn.execute(sql, a).fetchone()["n"]  # noqa: E731
    assert "full content" in explained[
        "knowledge_revision, proposal, relation, artifact_version, extraction, stored object"]["holds"]
    assert count("SELECT count(*) n FROM knowledge_revision WHERE item_id = %s AND body_md LIKE 'Zanzibar%%'",
                 made["item_id"]) == 1
    assert count("SELECT count(*) n FROM proposal WHERE item_id = %s", made["item_id"]) == 1
    for table in ("workspace_event", "outbox"):
        assert "title" in explained["workspace_event, outbox"]["holds"]
        assert count(f"SELECT count(*) n FROM {table} t WHERE t::text LIKE %s", "%Zanzibar%") == 1, table
    assert "same detail" in explained["audit_event"]["holds"]
    assert count("SELECT count(*) n FROM audit_event WHERE detail::text LIKE %s", "%Zanzibar%") == 1
    assert count("SELECT count(*) n FROM audit_event WHERE action = 'item.deleted' AND target_id = %s",
                 made["item_id"]) == 1
    for version in ("latest-approved", made["revision_id"]):
        assert codes(lambda: e.store.read(e.admin, e.ws, made["item_id"], version)) == "not-found"
    # Proposal events keep identifiers in their payload, and only identifiers.
    assert "except that proposal events" in explained["workspace_event, outbox"]["visible_to"]
    payloads = {c["entity_kind"]: c["payload"] for c in e.store.changes_since(e.p["contrib"], e.ws)["changes"]
                if not c["tombstone"] and c["version_id"] == made["revision_id"]}
    assert payloads == {"item": {}, "proposal": {"item_id": made["item_id"], "expected_base_revision_id": None}}
    # A never published draft leaves no trace a reader can ask about.
    never = draft(e, "Never published")
    e.store.delete(e.admin, e.ws, "item", never["item_id"])
    assert look(e, never["item_id"])["state"] == "not-available"
    assert look(e, never["item_id"], who="contrib")["state"] == "deleted"


def test_export_and_import_keep_kinds_and_never_revive_a_superseded_rule(env, tmp_path: Path) -> None:  # noqa: F811
    e = env
    old = publish(e, "Old rule", {**DECISION, "expires_at": "2030-01-01T00:00:00+00:00"})
    new = publish(e, "New rule", DECISION, [names(old["revision_id"], "supersedes")])
    fact = publish(e, "Fact", {"kind": "observation", "basis": "inferred"})
    rests = publish(e, "Rests on fact", DECISION, [names(fact["revision_id"])])
    before = {i: look(e, i) for i in (old["item_id"], rests["item_id"])}
    for gone in (new, fact):
        e.store.delete(e.admin, e.ws, "item", gone["item_id"])
    ws, ids = e.ws, [old["item_id"], rests["item_id"]]
    for generation in ("one", "two"):  # a copy of a copy says the same
        e.store.export(e.admin, ws, str(tmp_path / generation))
        manifest = json.loads((tmp_path / generation / "manifest.json").read_text())
        assert manifest["retention"] == (list(RETENTION) if generation == "one" else [])
        copy = e.store.import_bundle(e.admin, str(tmp_path / generation))
        ws, ids = copy["workspace_id"], [copy["origin_map"]["item"][i] for i in ids]
        rule, decision = e.store.context(e.admin, ws, ids=ids)["records"]
        assert (rule["state"], rule["use"]) == ("superseded", "none")
        assert (decision["use"], decision["basis_changed"]) == ("governs", True)
        for copied, source in zip((rule, decision), before.values()):
            assert {k: copied[k] for k in ("kind", "basis", "authority", "expires_at")} == \
                {k: source[k] for k in ("kind", "basis", "authority", "expires_at")}
    # A bundle from an older release has no context section; a crafted one is refused.
    path = tmp_path / "two" / "manifest.json"
    for context, accepted in ((None, True), ({"superseded_revisions": ["nope"]}, False), ([], False)):
        manifest.pop("context", None)
        if context is not None:
            manifest["context"] = context
        path.write_text(json.dumps(manifest))
        if accepted:
            assert e.store.import_bundle(e.admin, str(path.parent))["warnings"] == []
            path.write_text(json.dumps({**manifest, "tombstones": [{"kind": "item", "id": "0" * 26}]}))
            warned = e.store.import_bundle(e.admin, str(path.parent))["warnings"]
            assert [w["code"] for w in warned] == ["supersession-not-recorded"]
        else:
            assert codes(lambda: e.store.import_bundle(e.admin, str(path.parent))) == "import-invalid"


# ------------------------------------------------------------ compatibility


def test_undeclared_writes_keep_their_request_digest_and_sources(env) -> None:  # noqa: F811
    from vuoro_workspace.ids import request_digest

    made = draft(env, "Plain", idempotency_key="plain-key-0001")
    stored = env.store.conn.execute("SELECT request_digest FROM idempotency_ledger WHERE idempotency_key = %s",
                                    ("plain-key-0001",)).fetchone()["request_digest"]
    # A write made before the upgrade must still replay after it.
    assert stored == request_digest("item.create", {"title": "Plain", "body_md": "Plain.", "sources": [],
                                                    "relations": []})
    assert env.store.read(env.p["contrib"], env.ws, made["item_id"], made["revision_id"])["sources"] == []


def test_sources_read_back_can_be_drafted_again(env) -> None:  # noqa: F811
    made = publish(env, "Rule", DECISION)
    sources = env.store.read(env.p["reader"], env.ws, made["item_id"])["sources"]
    again = env.store.revision_draft(env.p["contrib"], env.ws, made["item_id"], "Rule", "Clearer.", sources=sources)
    assert look(env, again["revision_id"], who="contrib")["kind"] == "standing_decision"
    with pytest.raises(WorkspaceError, match="at most one"):
        env.store.revision_draft(env.p["contrib"], env.ws, made["item_id"], "Rule", "x", sources=sources,
                                 context=DECISION)
