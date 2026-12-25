"""A protected copy judged against the pinned owner's live basis.

The copy is built from the owner's own v3 export of a real proposal, inside the
fixture's broker acceptance (its signature is not re-verified here). Opt-in:
VUORO_EFFECT_TEST_PG_URL, a loopback lease_conformance* database.
"""
import base64
import hashlib
import json
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
import uuid

import pytest

from test_protected_copy_codec import canonical, decode, docs, repack, sha, wire
from vuoro_reconciler.protected_currentness import decode_current_basis, evaluate_currentness

pytestmark = pytest.mark.skipif(
    not os.environ.get("VUORO_EFFECT_TEST_PG_URL"), reason="disposable effect owner DB not configured")
PATCH = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"
CHECK = "sha256:" + "d" * 64


@pytest.fixture
def owner():
    from sprintctl import pg
    from sprintctl.application import WorkApplication
    url = os.environ["VUORO_EFFECT_TEST_PG_URL"]
    parsed = urlsplit(url)
    assert parsed.hostname in {"127.0.0.1", "localhost"} and parsed.path.startswith("/lease_conformance")
    store = pg.get_connection(url)
    store.repo_id = "protected-current-" + uuid.uuid4().hex
    pg.init_db(store)
    app = WorkApplication.postgres(store)

    def call(principal, operation, arguments):
        return app.invoke(operation, arguments, SimpleNamespace(identity=SimpleNamespace(
            actor=principal, principal_id=principal, workspace_id="ws", environment="proof", client_id=None,
            grant_id=None, authorities=frozenset({"work:read", "work:evidence", "work.effect.propose",
                "work.effect.get", "work.effect.accept"})), request_id="req", basis_revision=None,
            catalog_revision="test", idempotency_key=None, idempotency_requirement="not-allowed"))

    def run(principal):
        return call(principal, "work.run.register-v1", {"harness_id": "test", "harness_build": "test",
            "model_id": "scripted", "recipe_id": "proof", "idempotency_key": uuid.uuid4().hex,
            "observed_profile": {"instruction_digest": "sha256:" + "a" * 64, "skill_digests": []}})["run"]["run_id"]

    sprint = pg.create_sprint(store, "Protected", "Current", "2026-01-01", "2026-12-31", "active")
    item = pg.create_work_item(store, sprint, pg.get_or_create_track(store, sprint, "proof"), "effect")
    pg.reserve(store, item, actor="operator", session_id=uuid.uuid4().hex, role="execution",
               acceptance_contract={"effect_verification_required": True})
    source_run = run("github:100:0")

    def propose(diff=PATCH):
        return call("github:100:0", "work.effect.propose-v1", {"item_id": item, "run_id": source_run,
            "repository": "repo-a", "base_commit": "b" * 40, "title": "Typo", "rationale": "Fix typo",
            "unified_diff": diff, "idempotency_key": uuid.uuid4().hex})["intent"]

    def verify(intent):
        verifier_run, name = run("github:900:0"), "verification-" + uuid.uuid4().hex
        detail = {"schema": "sprintctl-protected-artifact-verification/v1", "intent_id": intent["intent_id"],
            "intent_revision": intent["revision"], "canonical_intent_digest": intent["canonical_intent_digest"],
            "release_digest": intent["release_digest"],
            "artifact": {"domain": "utf8-unified-diff/v1", "digest": sha(intent["unified_diff"].encode())},
            "checks": [{"name": "patch-check", "revision": CHECK, "status": "passed"}]}
        call("github:900:0", "work.evidence.append-v1", {"run_id": verifier_run, "item_id": name,
            "kind": "protected-artifact-verification", "ref": "fixture:check", "collector": "fixture/v1",
            "digest": "sha256:" + hashlib.sha256(canonical(detail)).hexdigest(),
            "validity": {"basis": "indefinite", "valid_from": "2026-10-06T00:00:00Z", "valid_until": None,
                         "component_digests": {}},
            "claims": [{"claim_type": "observation", "subject": intent["intent_id"], "grant_id": None,
                        "freshness": None, "confirms": None, "detail": detail}],
            "provenance": {}, "chain_seq": 0, "chain_prev_digest": None, "idempotency_key": uuid.uuid4().hex})
        return {"run_id": verifier_run, "item_id": name}

    try:
        yield SimpleNamespace(pg=pg, store=store, item=item, call=call, propose=propose, verify=verify)
    finally:
        store.conn.close()


def protected_copy(owner, intent):
    """The fixture's broker acceptance, rebound to this owner's exported proposal."""
    export = owner.call("github:900:0", "work.effect.export-proposal-v3",
                        {"intent_id": intent["intent_id"], "intent_revision": intent["revision"]})
    (entry,) = export["verification_evidence"]
    source, work, release = export["intent"], export["work"], export["release"]
    run = {k: v for k, v in export["run"].items() if k != "workspace_id"}
    origin = {k: v for k, v in entry["run"].items() if k != "workspace_id"}
    value = wire()
    namespace = {**value["locator"]["namespace"], "repo_id": export["repo_id"],
                 "workspace_id": export["workspace_id"]}
    locator = {**value["locator"], "intent_id": source["intent_id"], "intent_revision": source["revision"],
               "namespace": namespace}
    common = {"namespace": namespace, "proposal_source_run": run["run_id"], "work_item_id": source["item_id"]}
    contract = release["acceptance_contract"]
    changes = {
        "protected-run-binding": {"namespace": namespace, "native_run": run,
            "claimed_proposer": {"principal_id": run["principal_id"], "provenance": "source-asserted"}},
        "protected-work-binding": {**common, "edit_revision": work["edit_revision"],
                                   "status_revision": work["status_revision"]},
        "protected-release-binding": {**common, "aggregate_uuid": work["aggregate_uuid"],
            "item_revision": release["item_revision"], "release_digest": release["release_digest"],
            "native_acceptance_contract": contract, "native_context_refs": release["context_refs"],
            "acceptance_contract_digest": sha(canonical(contract))},
        "protected-artifact-verification": {**common, "release_digest": release["release_digest"],
            "artifact_digest": entry["receipt"]["artifact"]["digest"],
            "intent_content_digest": source["canonical_intent_digest"],
            "claimed_origin": {"principal_id": origin["principal_id"], "provenance": "source-asserted"},
            "native_origin_run": origin, "native_claim": entry["native_claim"],
            "evidence_item_id": entry["item"]["item_id"], "evidence_digest": entry["item"]["digest"],
            "entry_digest": entry["entry_digest"],
            "owner_verification_projection": {"run_id": origin["run_id"], "item_id": entry["item"]["item_id"],
                "evidence_digest": entry["item"]["digest"], "entry_digest": entry["entry_digest"],
                "verifier_principal": origin["principal_id"], "workspace_id": export["workspace_id"],
                "client_id": origin["client_id"], "grant_id": origin["grant_id"], "receipt": entry["receipt"]}},
    }
    body = json.loads(base64.b64decode(value["canonical_utf8_b64"]))
    body["source_run"] = run["run_id"]
    body["parameters"] = {k: source[k] for k in body["parameters"]}
    value["canonical_utf8_b64"] = base64.b64encode(canonical(body)).decode()
    value["locator"] = value["acceptance"]["challenge"]["locator"] = locator
    value["legacy_content_digest"] = value["acceptance"]["challenge"]["legacy_content_digest"] = (
        source["canonical_intent_digest"])
    repack(value, [(old, {**doc, **changes[old["kind"]]}) for old, doc in docs(value)])
    return decode(value, namespace_utf8=canonical(namespace), repository=source["repository"])


def judge(owner, effect, intent):
    basis = owner.call("github:900:0", "work.effect.basis-v1",
                       {"intent_id": intent["intent_id"], "intent_revision": intent["revision"]})
    result = evaluate_currentness(effect, decode_current_basis(canonical(basis), effect=effect))
    return basis["intent"]["state"], result.status, result.reason


def test_the_basis_is_refused_when_the_work_needs_independent_checks(owner):
    """The basis cannot carry this profile, so the read that precedes every new
    publication is refused. An outage of the same read never publishes and keeps
    a spent request open (test_protected_executor.py, `basis_outage`)."""
    from sprintctl.application import ApplicationRejection

    def basis(profile, version):
        owner.pg.reserve(owner.store, owner.item, actor="operator", session_id=uuid.uuid4().hex, role="execution",
                         acceptance_contract={"effect_verification_required": True, "verification_profile": profile})
        intent = owner.propose()
        return owner.call("github:900:0", f"work.effect.basis-v{version}",
                          {"intent_id": intent["intent_id"], "intent_revision": intent["revision"]})

    for version in (1, 2):
        # The same Release without the requirement is readable.
        assert basis("checked", version)["intent"]["state"] == "proposed"
        with pytest.raises(ApplicationRejection) as refusal:
            basis("identity-separated", version)
        assert (refusal.value.code, refusal.value.http_status) == ("effect-basis-invalid", 409)


def test_protected_acceptance_is_independent_of_public_state_and_bound_to_content(owner):
    intent = owner.propose()
    ref = owner.verify(intent)
    effect = protected_copy(owner, intent)
    # Ready although nobody accepted the public proposal; public acceptance adds nothing.
    assert judge(owner, effect, intent) == ("proposed", "READY", "effect-basis-matches")
    owner.call("github:900:0", "work.effect.accept-v1", {"verification_ref": ref, **{
        k: intent[k] for k in ("intent_id", "revision", "canonical_intent_digest")}})
    assert judge(owner, effect, intent) == ("accepted", "READY", "effect-basis-matches")
    # A changed proposal does not inherit the protected acceptance.
    changed = owner.propose(PATCH.replace("+b", "+c"))
    assert judge(owner, effect, changed) == ("proposed", "REFUSED", "effect-basis-changed")
    # Neither does the accepted proposal once its work has changed.
    owner.pg.update_work_item_description(owner.store, owner.item, "requirement changed")
    assert judge(owner, effect, intent) == ("accepted", "REFUSED", "effect-basis-changed")
