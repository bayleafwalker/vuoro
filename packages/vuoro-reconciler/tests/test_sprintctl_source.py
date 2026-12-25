"""Wire authority remains with the authenticated owner, never acceptor arguments."""
import asyncio
import pytest
from vuoro_reconciler.intents import OperatorAcceptor
from vuoro_reconciler.sprintctl_source import SprintctlIntentSource


def test_missing_accepted_discovery_fails_loudly_not_empty():
    calls = []
    async def invoke(operation, arguments):
        calls.append(operation)
        raise RuntimeError("unknown-operation")
    source = SprintctlIntentSource(invoke, workspace_id="ws", principal_id="operator")
    with pytest.raises(RuntimeError, match="unknown-operation"):
        asyncio.run(source.poll_accepted())
    assert calls == ["work.effect.list-accepted-v1"]


def test_acceptor_never_sent_and_compare_and_set_binding_forwarded():
    calls = []
    async def invoke(operation, arguments):
        calls.append((operation, arguments))
        return {"intent": {"acceptance": {"acceptor_principal": "operator"}}}
    source = SprintctlIntentSource(invoke, workspace_id="ws", principal_id="operator")
    asyncio.run(source.accept("intent_x", OperatorAcceptor("operator"), revision=3,
                              canonical_intent_digest="a" * 64))
    assert calls == [("work.effect.accept-v1", {"intent_id": "intent_x", "revision": 3,
                                               "canonical_intent_digest": "a" * 64})]
    with pytest.raises(ValueError):
        asyncio.run(source.accept("intent_x", OperatorAcceptor("spoofed"), revision=3,
                                  canonical_intent_digest="a" * 64))
    assert len(calls) == 1


def test_report_applied_preserves_acceptance_digest_and_revision():
    calls = []
    async def invoke(operation, arguments):
        calls.append((operation, arguments))
        return {}
    source = SprintctlIntentSource(invoke, workspace_id="ws", principal_id="operator")
    asyncio.run(source.report_applied("intent_x", commit_sha="b" * 40,
        pr_url="https://forge.example/pull/1", acceptor=OperatorAcceptor("operator"),
        revision=7, canonical_intent_digest="c" * 64))
    operation, arguments = calls[0]
    assert operation == "work.effect.mark-applied-v1"
    assert arguments == {"intent_id": "intent_x", "revision": 7, "canonical_intent_digest": "c" * 64,
                         "commit_sha": "b" * 40, "pr_url": "https://forge.example/pull/1"}
    assert not any("acceptor" in key for key in arguments)


@pytest.mark.parametrize("contract,reason", [
    ({}, None), ({"verification_profile": "checked"}, None),
    ({"verification_profile": "identity-separated"}, "independent-checks-unsupported"),
])
def test_a_proposal_for_work_that_needs_independent_checks_is_not_verified(contract, reason):
    from dataclasses import asdict, replace
    from vuoro_reconciler.intents import EffectIntent, canonical_digest
    from vuoro_reconciler.verification import PreflightRefused
    intent = EffectIntent("intent_x", "run", "repo", "a" * 40, "Title", "", "diff\n", "ws",
                          "github:100:0", item_id=7, release_digest="sha256:" + "b" * 64)
    intent = replace(intent, canonical_intent_digest=canonical_digest(intent))

    async def invoke(operation, arguments):
        return {
            "work.effect.get-v1": {"intent": {**asdict(intent), "state": "proposed"}},
            "work.read.release": {"release": {"acceptance_contract": contract, "work_item_id": 7,
                                              "release_digest": intent.release_digest, "item_revision": "r1@revise:1"}},
            "work.read.item": {"item": {"id": 7, "edit_revision": "r1"}},
        }[operation]

    check = SprintctlIntentSource(invoke, workspace_id="ws", principal_id="github:200:0").preflight_proposed(intent)
    if reason is None:
        asyncio.run(check)
    else:
        with pytest.raises(PreflightRefused, match=reason):
            asyncio.run(check)


def test_nonascii_digest_matches_owner_contract_golden_vector():
    from vuoro_reconciler.intents import EffectIntent, canonical_digest
    intent = EffectIntent("intent_local", "run", "repo", "a" * 40, "Muutos 漢字", "",
                          "diff café\n", "w", "p", item_id=2147483647)
    assert canonical_digest(intent) == "bb41fc3fb92a7849ed058c46ca1420ba379c581f57795f18e0dc0e3447f1bc02"


@pytest.mark.parametrize("principal", ["github:100:0", "github:100:1"], ids=["same", "reissued"])
def test_the_proposer_cannot_preflight_its_own_proposal(principal):
    """Protected verification starts here, so the proposer is refused before
    any check runs, also under a new epoch. Another principal gets through."""
    from dataclasses import asdict, replace
    from vuoro_reconciler.intents import EffectIntent, canonical_digest
    from vuoro_reconciler.verification import PreflightRefused
    intent = EffectIntent("intent_x", "run", "repo", "a" * 40, "Title", "", "diff\n", "ws",
                          "github:100:0", item_id=7, release_digest="sha256:" + "b" * 64)
    intent = replace(intent, canonical_intent_digest=canonical_digest(intent))
    calls = []

    async def invoke(operation, arguments):
        calls.append(operation)
        return {
            "work.effect.get-v1": {"intent": {**asdict(intent), "state": "proposed"}},
            "work.read.release": {"release": {"acceptance_contract": {}, "release_digest": intent.release_digest,
                                              "work_item_id": 7, "item_revision": "r1@revise:1"}},
            "work.read.item": {"item": {"id": 7, "edit_revision": "r1"}},
        }[operation]

    def preflight(who):
        asyncio.run(SprintctlIntentSource(invoke, workspace_id="ws", principal_id=who).preflight_proposed(intent))

    preflight("github:200:0")
    calls.clear()
    with pytest.raises(PreflightRefused, match="invalid-proposed-intent"):
        preflight(principal)
    assert calls == ["work.effect.get-v1"]
