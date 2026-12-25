"""Grants, delegation and reported identity against the pinned owner over HTTP.

VU-K06 / VU-K07. Every refusal names its error code and leaves owner rows
unchanged. Real owner clock: the expiry cases wait out a short lifetime rather
than editing rows (docs/architecture/grant-and-identity-enforcement.md).
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import time
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest

from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry
from vuoro_service.identity import Identity, StaticBearerIdentityResolver
from vuoro_service.run_delegation import DelegatedBearerIdentityResolver
from .sprintctl_binding import SprintctlProvider
from .test_bound_proposal_http import assert_installed_composition

ENVIRONMENT = 'lease-conformance'
PUBLIC = frozenset({'work:read', 'work:write', 'work:evidence', 'work.effect.propose'})
KEYED = {'work.run.delegate-v1', 'work.run.delegation-revoke-v1', 'work.reservation.reserve-v1'}
CHECK = 'sha256:' + 'd' * 64
OTHER_CHECK = 'sha256:' + 'e' * 64
PATCH = '--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n'
RESOLVE = 'work.run.resolve-v1'
NOTE = 'work.session-note.write-v1'
pytestmark = pytest.mark.essential_safety


def key():
    return uuid.uuid4().hex


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()['result']


def refused(response, status, code):
    error = response.json()['error'] or {}
    assert (response.status_code, error.get('code')) == (status, code), response.text


def while_live(scenario):
    """Run `scenario(seconds)`, which issues a grant of that lifetime and uses
    it. A failure counts only if it came inside the lifetime; on a machine too
    slow for that, try again with a longer one."""
    for seconds in (3, 15, 75):
        deadline = time.monotonic() + seconds
        try:
            return scenario(seconds)
        except AssertionError:
            if seconds == 75 or time.monotonic() < deadline:
                raise


def wait_past(expires_at):
    expiry = datetime.fromisoformat(expires_at.replace('Z', '+00:00'))
    time.sleep(max(0, (expiry - datetime.now(timezone.utc)).total_seconds()) + 0.1)


@pytest.fixture
def world(request):
    url = request.config.getoption('--lease-pg-url')
    if url is None:
        pytest.skip('requires configured disposable PostgreSQL owner')
    if os.environ.get('VUORO_BOUND_COMPOSITION_PROOF') == '1':
        assert_installed_composition()
    from sprintctl.vuoro_adapter import register_work_catalog
    owner = SprintctlProvider(url)
    proposer = Identity(actor='proposer', environment=ENVIRONMENT, authorities=PUBLIC,
        principal_id='github:100:0', workspace_id=ENVIRONMENT, client_id='client-A', grant_id='grant-A',
        repo_ids=frozenset({owner.store.repo_id}))
    operator = replace(proposer, actor='operator', principal_id='github:200:0', authorities=frozenset(
        {'work:read', 'work:evidence', 'work:approve', 'work.effect.accept', 'work.effect.get'}))
    identities = {
        'proposer': proposer, 'operator': operator,
        'applier': replace(proposer, principal_id='github:300:0',
                           authorities=frozenset({'work.effect.mark-applied'})),
        # May mint, but lacks the work:read that a delegated context read needs.
        'writer': replace(proposer, authorities=frozenset({'work:evidence'})),
        'reissued': replace(proposer, principal_id='github:100:1'),
        'reissued-approver': replace(proposer, principal_id='github:100:1',
                                     authorities=frozenset({'work:read', 'work:approve'})),
        # One principal holding both capabilities: a registry mistake.
        'both': replace(proposer, authorities=PUBLIC | {'work.effect.accept', 'work:approve'}),
        'both-reissued': replace(proposer, principal_id='github:100:1',
                                 authorities=PUBLIC | {'work.effect.accept', 'work:approve'}),
    }
    registry = CatalogRegistry()
    register_work_catalog(registry, owner.app)
    w = SimpleNamespace(owner=owner, identities=identities, registry=registry)

    def client(lookup=None):
        return TestClient(create_app(settings=ServiceSettings(environment_name=ENVIRONMENT), registry=registry,
            identity_resolver=DelegatedBearerIdentityResolver(StaticBearerIdentityResolver(identities),
                environment=ENVIRONMENT, lookup=lookup or owner.app.resolve_run_delegation_digest)))

    def invoke(operation, arguments, token='proposer', *, via=None):
        envelope = {'schema_version': 'invocation/v1', 'request_id': key(), 'repo_id': owner.store.repo_id,
                    'catalog_revision': registry.revision, 'operation': operation, 'arguments': arguments}
        if operation in KEYED:
            envelope['idempotency_key'] = arguments.get('idempotency_key') or key()
        return (via or w.http).post('/api/invoke/v1', json=envelope,
            headers={'Authorization': 'Bearer ' + token, 'X-Vuoro-Client-Protocol': '1'})

    def run(token='proposer', model='scripted'):
        return ok(invoke('work.run.register-v1', {'harness_id': 'conformance', 'harness_build': 'test',
            'model_id': model, 'recipe_id': 'grant-qualification/v1',
            'observed_profile': {'instruction_digest': 'sha256:' + 'a' * 64, 'skill_digests': []},
            'idempotency_key': key()}, token))['run']['run_id']

    def rows(*tables):
        found = {}
        for table in tables:
            found[table] = sorted(json.dumps(r['row'], sort_keys=True) for r in owner.store.conn.execute(
                f'SELECT to_jsonb(t) AS row FROM {table} t WHERE repo_id=%s', (owner.store.repo_id,)))
        owner.store.conn.commit()
        return found

    w.client, w.invoke, w.run, w.rows = client, invoke, run, rows
    try:
        with client() as w.http:
            yield w
    finally:
        owner.close()


# -- effects: a proposal, its acceptance and its content -----------------------------------

EFFECT_TABLES = ('work_effect_intent', 'work_effect_attempt', 'work_effect_attempt_event', 'work_approval')


@pytest.fixture
def effect(world):
    """One public proposal on a Release that freezes the check revision."""
    w = world
    w.item = int(w.owner.new_subject())
    w.revision = w.owner.pg.item_release_revision(w.owner.store, w.item)
    w.release = ok(w.invoke('work.reservation.reserve-v1', {'item_id': w.item, 'actor': 'proposer',
        'session_id': 'grant-qualification', 'expected_revision': w.revision,
        'acceptance_contract': {'effect_verification_required': True,
                                'effect_check_revisions': {'patch-check': CHECK}}}))['reservation']
    w.proposer_run = w.run()

    def propose(diff=PATCH, token='proposer'):
        return ok(w.invoke('work.effect.propose-v1', {'run_id': w.proposer_run, 'item_id': w.item,
            'repository': 'example', 'base_commit': 'b' * 40, 'title': 'Typo', 'rationale': 'Fix typo',
            'unified_diff': diff, 'idempotency_key': key()}, token))['intent']

    def receipt(intent, token='operator', check=CHECK, run=None):
        """Append a protected-verification receipt to a run `token` owns."""
        run = run or w.run(token)
        detail = {'schema': 'sprintctl-protected-artifact-verification/v1', 'intent_id': intent['intent_id'],
            'intent_revision': intent['revision'], 'canonical_intent_digest': intent['canonical_intent_digest'],
            'release_digest': w.release['release_digest'],
            'artifact': {'domain': 'utf8-unified-diff/v1',
                         'digest': 'sha256:' + hashlib.sha256(intent['unified_diff'].encode()).hexdigest()},
            'checks': [{'name': 'patch-check', 'revision': check, 'status': 'passed'}]}
        item = 'verification-' + key()
        ok(w.invoke('work.evidence.append-v1', {'run_id': run, 'item_id': item,
            'kind': 'protected-artifact-verification', 'ref': 'fixture:check', 'collector': 'fixture/v1',
            'digest': 'sha256:' + hashlib.sha256(json.dumps(detail, sort_keys=True, separators=(',', ':'),
                                                           ensure_ascii=False).encode()).hexdigest(),
            'validity': {'basis': 'indefinite', 'valid_from': '2026-10-06T00:00:00Z', 'valid_until': None,
                         'component_digests': {}},
            'claims': [{'claim_type': 'observation', 'subject': intent['intent_id'], 'grant_id': None,
                        'freshness': None, 'confirms': None, 'detail': detail}],
            'provenance': {}, 'chain_seq': 0, 'chain_prev_digest': None, 'idempotency_key': key()}, token))
        return {'run_id': run, 'item_id': item}

    def accept(intent, ref=None, token='operator'):
        return w.invoke('work.effect.accept-v1', {**binding(intent),
            **({'verification_ref': ref} if ref else {})}, token)

    def open_attempt(intent, token='applier', **changed):
        return w.invoke('work.effect.attempt-open-v1', {**binding(intent), 'expected_revision': w.revision,
            'release_digest': w.release['release_digest'], 'idempotency_key': key(),
            'target': {'operation': 'push_branch', 'branch': 'fixture/' + intent['intent_id'],
                       'commit_sha': 'c' * 40}, **changed}, token)

    w.propose, w.receipt, w.accept, w.open_attempt = propose, receipt, accept, open_attempt
    return w


def binding(intent):
    return {name: intent[name] for name in ('intent_id', 'revision', 'canonical_intent_digest')}


def test_public_proposer_is_refused_every_operation_that_authorizes_its_effect(effect):
    w = effect
    intent = w.propose()
    before = w.rows(*EFFECT_TABLES)
    for response in (
        w.accept(intent, token='proposer'),
        w.open_attempt(intent, token='proposer'),
        w.invoke('work.effect.mark-applied-v1', {**binding(intent), 'commit_sha': 'c' * 40,
                                                 'pr_url': 'https://forge.example/pulls/1'}),
        w.invoke('work.approval.record-v1', {'transition': 'publish', 'run_id': w.proposer_run,
            'expires_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            'rationale': 'mine', 'idempotency_key': key()}),
    ):
        refused(response, 403, 'authority-required')
    assert w.rows(*EFFECT_TABLES) == before


def test_protected_acceptance_does_not_rest_on_the_proposers_own_evidence(effect):
    w = effect
    intent = w.propose()
    own = w.receipt(intent, token='proposer', run=w.proposer_run)
    before = w.rows(*EFFECT_TABLES)
    refused(w.accept(intent), 409, 'effect-verification-required')
    refused(w.accept(intent, own), 409, 'effect-verification-refused')
    # An accepted-looking claim is not acceptance: no attempt can be opened.
    refused(w.open_attempt(intent), 409, 'effect-invalid-transition')
    assert w.rows(*EFFECT_TABLES) == before
    accepted = ok(w.accept(intent, w.receipt(intent)))['intent']
    assert accepted['acceptance']['acceptor_principal'] == 'github:200:0'
    assert accepted['acceptance']['verification']['verifier_principal'] == 'github:200:0'


def test_changed_content_or_check_revision_needs_its_own_evaluation(effect):
    w = effect
    intent = w.propose()
    refused(w.accept(intent, w.receipt(intent, check=OTHER_CHECK)), 409, 'effect-verification-refused')
    good = w.receipt(intent)
    accepted = ok(w.accept(intent, good))['intent']

    changed = w.propose(PATCH.replace('+b', '+c'))
    assert changed['state'] == 'proposed' and changed['acceptance'] is None
    before = w.rows(*EFFECT_TABLES)
    refused(w.accept(changed, good), 409, 'effect-verification-refused')
    refused(w.open_attempt(changed), 409, 'effect-invalid-transition')
    # The old acceptance cannot be pointed at the new content's digest.
    refused(w.open_attempt(accepted, canonical_intent_digest=changed['canonical_intent_digest']),
            409, 'effect-digest-mismatch')
    assert w.rows(*EFFECT_TABLES) == before
    # Editing the work after acceptance also withdraws the basis.
    w.owner.pg.update_work_item_description(w.owner.store, w.item, 'requirement changed')
    refused(w.open_attempt(accepted), 409, 'effect-release-mismatch')
    assert w.rows(*EFFECT_TABLES) == before


@pytest.mark.parametrize('token', ['both', 'both-reissued'])
def test_a_principal_never_accepts_its_own_proposal_under_any_epoch(effect, token):
    """Holding both capabilities, or a new epoch, does not make another acceptor."""
    w = effect
    intent = w.propose()
    good = w.receipt(intent)
    before = w.rows(*EFFECT_TABLES)
    refused(w.accept(intent, good, token=token), 409, 'effect-self-acceptance-refused')
    assert w.rows(*EFFECT_TABLES) == before
    # The proposal and its verification were fine: someone else can accept it.
    assert ok(w.accept(intent, good))['intent']['state'] == 'accepted'


def redemption(opened):
    return {'attempt_id': opened['authorization']['attempt_id'],
            'authorization_digest': opened['authorization_digest'], 'idempotency_key': key()}


def test_attempt_authorization_lifetime_has_an_owner_maximum(effect):
    w = effect
    accepted = ok(w.accept(intent := w.propose(), w.receipt(intent)))['intent']
    before = w.rows(*EFFECT_TABLES)
    for lifetime in ({'ttl_seconds': 0}, {'ttl_seconds': 86401}, {'expires_at': '2099-12-31T00:00:00Z'}):
        refused(w.open_attempt(accepted, **lifetime), 422, 'schema-validation-failed')
    assert w.rows(*EFFECT_TABLES) == before
    opened_after = datetime.now(timezone.utc)
    authorization = ok(w.open_attempt(accepted))['authorization']
    lifetime = datetime.fromisoformat(authorization['expires_at'].replace('Z', '+00:00')) - opened_after
    # One day unless the caller asks for less. The minute allows for a slow machine.
    assert timedelta(hours=23, minutes=59) < lifetime < timedelta(days=1, minutes=1)


def test_late_attempt_redemption_fails_and_the_authorization_is_retained(effect):
    w = effect

    def redeem_in_time(seconds):
        accepted = ok(w.accept(intent := w.propose(), w.receipt(intent)))['intent']
        opened = ok(w.open_attempt(accepted, ttl_seconds=seconds))
        assert ok(w.invoke('work.effect.attempt-redeem-v1', redemption(opened), 'applier'))['dispatch_permitted'] is True

    while_live(redeem_in_time)

    accepted = ok(w.accept(intent := w.propose(), w.receipt(intent)))['intent']
    opened = ok(w.open_attempt(accepted, ttl_seconds=1))
    wait_past(opened['authorization']['expires_at'])
    before = w.rows(*EFFECT_TABLES)
    late = redemption(opened)
    for arguments in (late, late, {**late, 'idempotency_key': key()}):
        refused(w.invoke('work.effect.attempt-redeem-v1', arguments, 'applier'), 409, 'effect-attempt-expired')
    assert w.rows(*EFFECT_TABLES) == before
    # The refusal is on the item, and the authorization can be read and sealed.
    refusals = [json.loads(row) for row in w.rows('event')['event']]
    refusals = [row for row in refusals if row['event_type'] == 'effect-attempt-redeem-expired']
    assert refusals and {row['work_item_id'] for row in refusals} == {w.item}
    read = {'attempt_id': late['attempt_id']}
    history = ok(w.invoke('work.effect.attempt-get-v1', read, 'applier'))
    assert (history['state'], history['authorization']) == ('accepted', opened['authorization'])
    ok(w.invoke('work.effect.attempt-seal-unused-v1', {**late, 'idempotency_key': key()}, 'applier'))
    assert ok(w.invoke('work.effect.attempt-get-v1', read, 'applier'))['state'] == 'sealed_unused'


# -- approvals ---------------------------------------------------------------------------


def approval(run, seconds):
    return {'transition': 'publish', 'run_id': run, 'rationale': 'reviewed', 'idempotency_key': key(),
            'expires_at': (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()}


def test_approval_is_never_self_issued_and_expires_into_retained_evidence(world):
    w = world
    run = w.run()
    # Even with work:approve, a principal does not approve its own run.
    refused(w.invoke('work.approval.record-v1', approval(run, 300), 'both'), 403, 'self-approval-refused')

    def record_and_read(seconds):
        arguments = approval(run, seconds)
        recorded = ok(w.invoke('work.approval.record-v1', arguments, 'operator'))
        read = {'approval_id': recorded['approval_id']}
        assert ok(w.invoke('work.approval.get-v1', read))['expired'] is False
        return arguments, read

    arguments, read = while_live(record_and_read)
    wait_past(arguments['expires_at'])
    late = ok(w.invoke('work.approval.get-v1', read))
    assert late['expired'] is True
    assert (late['approver']['principal_id'], late['run_id']) == ('github:200:0', run)
    refused(w.invoke('work.approval.record-v1', {**arguments, 'idempotency_key': key()}, 'operator'),
            422, 'invalid-expiry')


def test_a_reissued_principal_does_not_approve_its_own_run(world):
    w = world
    run = w.run()
    before = w.rows('work_approval')
    refused(w.invoke('work.approval.record-v1', approval(run, 300), 'reissued-approver'), 403, 'self-approval-refused')
    assert w.rows('work_approval') == before
    assert ok(w.invoke('work.approval.record-v1', approval(run, 300), 'operator'))['approver']['principal_id'] == 'github:200:0'


# -- run delegations -----------------------------------------------------------------------


@pytest.fixture
def delegated(world):
    w = world
    w.run_id = w.run()
    w.instance = 'ins_' + uuid.uuid4().hex.upper().translate(str.maketrans('ILOU', 'ABCD'))[:26]
    ok(w.invoke('work.agent.register-v1', {'instance_id': w.instance, 'idempotency_key': key(), 'declaration': {
        'schema': 'agent-declaration/v1', 'harness': {'name': 'test', 'version': '1'}, 'adapter': None,
        'host_class': 'workstation', 'interactivity': 'interactive', 'accepted_kinds': ['continue'],
        'channels': [{'channel': 'mcp', 'wake_modes': ['read-while-running']}]}}))

    def mint(token='proposer', operations=(RESOLVE, NOTE), ttl=300, idempotency_key=None):
        return w.invoke('work.run.delegate-v1', {'run_id': w.run_id, 'creator_instance_id': w.instance,
            'operations': list(operations), 'ttl_seconds': ttl, 'idempotency_key': idempotency_key or key()}, token)

    def note(token, via=None):
        return w.invoke(NOTE, {'run_id': w.run_id, 'note': 'delegated', 'idempotency_key': key()}, token, via=via)

    def resolved(token):
        return w.owner.app.resolve_run_delegation_digest(hashlib.sha256(token.encode()).hexdigest())

    w.mint, w.note, w.resolved = mint, note, resolved
    return w


def test_a_delegation_is_never_minted_wider_than_its_parent(delegated):
    w = delegated
    before = w.rows('work_run_delegation')
    # Outside the closed allowlist: the published schema refuses it first.
    refused(w.mint('both', [RESOLVE, 'work.effect.accept-v1']), 422, 'schema-validation-failed')
    refused(w.mint('writer', ['work.run.predecessor-context-v1']), 403, 'authority-required')
    w.identities['expiring'] = replace(w.identities['proposer'],
                                       expires_at=datetime.now(timezone.utc) + timedelta(seconds=120))
    w.identities['expired'] = replace(w.identities['proposer'],
                                      expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    with w.client() as w.http:
        refused(w.mint('expired'), 403, 'identity-expired')
        assert w.rows('work_run_delegation') == before
        issued = ok(w.mint('expiring', ttl=300))
    assert datetime.fromisoformat(issued['expires_at'].replace('Z', '+00:00')) \
        <= w.identities['expiring'].expires_at
    refused(w.mint(), 409, 'delegation-exists')


def test_a_delegate_cannot_reach_beyond_its_run_and_operations(delegated):
    w = delegated
    # The parent holds accept and approve; the child must not.
    token = ok(w.mint('both'))['token']
    assert w.resolved(token).authorities == {'work:read', 'work:evidence'}
    tables = ('work_run_delegation', 'run', 'session_note', 'evidence_item', 'work_effect_intent', 'work_approval')
    before = w.rows(*tables)
    for operation in ('work.run.delegate-v1', 'work.run.delegation-revoke-v1', 'work.run.delegation-get-v1',
                      'work.run.register-v1', 'work.run.predecessor-context-v1', 'work.evidence.append-v1',
                      'work.effect.propose-v1', 'work.effect.accept-v1', 'work.effect.attempt-open-v1',
                      'work.approval.record-v1', 'work.message.receipt-v1'):
        refused(w.invoke(operation, {'run_id': w.run_id, 'idempotency_key': key()}, token),
                403, 'delegation-operation-not-allowed')
    refused(w.invoke(RESOLVE, {'run_id': w.run()}, token), 403, 'delegation-operation-not-allowed')
    after = w.rows(*tables)
    after.pop('run'), before.pop('run')  # the foreign run just registered
    assert after == before

    # A compromised or buggy edge that widens the scope is refused by the owner.
    real = w.resolved(token)
    wider = replace(real.delegation, operations=real.delegation.operations + ('work.evidence.append-v1',))
    for forged, status, code in ((replace(real, delegation=wider), 401, 'credential-invalid'),
                                 (replace(real, principal_id='github:200:0'), 404, 'run-not-found')):
        with w.client(lookup=lambda _: forged) as edge:
            refused(w.note(token, via=edge), status, code)
    assert w.rows('session_note') == {'session_note': before['session_note']}
    ok(w.note(token))


def test_an_expired_delegation_fails_and_stays_on_record(delegated):
    w = delegated

    def mint_and_use(ttl):
        w.run_id, mint = w.run(), {'ttl': ttl, 'idempotency_key': key()}
        issued = ok(w.mint(**mint))
        ok(w.note(issued['token']))
        cached = w.resolved(issued['token'])
        assert cached is not None
        record = {'delegation_id': issued['delegation_id']}
        assert ok(w.invoke('work.run.delegation-get-v1', record))['state'] == 'live'
        return mint, issued, cached, record

    mint, issued, cached, record = while_live(mint_and_use)
    token = issued['token']
    wait_past(issued['expires_at'])
    before = w.rows('session_note')
    refused(w.note(token), 401, 'credential-invalid')
    # The owner decides on its own clock, whatever expiry an edge cached.
    late = replace(cached, expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    with w.client(lookup=lambda _: late) as edge:
        refused(w.note(token, via=edge), 401, 'credential-invalid')
    assert w.rows('session_note') == before

    assert ok(w.mint(**mint))['token'] is None
    replacement = ok(w.mint())
    assert replacement['delegation_id'] != issued['delegation_id']
    kept = ok(w.invoke('work.run.delegation-get-v1', record))
    assert (kept['state'], kept['expires_at'], kept['revoked_at']) == ('expired', issued['expires_at'], None)


def test_spoofed_and_copied_run_credentials(delegated):
    """A copied bearer works until revoked. Reissuing the parent does not
    revoke it, and the new epoch cannot reach the old record."""
    w = delegated
    refused(w.invoke(RESOLVE, {'run_id': w.run_id}, 'vrd_' + 'A' * 52), 401, 'credential-invalid')
    issued = ok(w.mint())
    record = {'delegation_id': issued['delegation_id']}
    with w.client() as elsewhere:
        ok(w.invoke(RESOLVE, {'run_id': w.run_id}, issued['token'], via=elsewhere))
    revoke = {**record, 'reason': 'copied', 'idempotency_key': key()}
    refused(w.invoke('work.run.delegation-get-v1', record, 'reissued'), 404, 'delegation-not-found')
    refused(w.invoke('work.run.delegation-revoke-v1', revoke, 'reissued'), 404, 'delegation-not-found')
    del w.identities['proposer']
    with w.client() as rotated:
        refused(w.invoke(RESOLVE, {'run_id': w.run_id}, via=rotated), 401, 'identity-required')
        ok(w.invoke(RESOLVE, {'run_id': w.run_id}, issued['token'], via=rotated))
    ok(w.invoke('work.run.delegation-revoke-v1', revoke))
    refused(w.invoke(RESOLVE, {'run_id': w.run_id}, issued['token']), 401, 'credential-invalid')
    assert ok(w.invoke('work.run.delegation-get-v1', record))['state'] == 'revoked'


# -- reported model and runtime identity ----------------------------------------------------


def test_reported_model_and_runtime_are_labels_not_attestation(delegated):
    w = delegated
    plain = ok(w.invoke(RESOLVE, {'run_id': w.run()}))
    grand = ok(w.invoke(RESOLVE, {'run_id': w.run(model='attested:operator-approved-model')}))
    assert {**plain, 'run_id': None} == {**grand, 'run_id': None}, 'a model name changes no binding'
    for extra in ({'attested': True}, {'attestation': 'signed'}):
        refused(w.invoke('work.run.register-v1', {'harness_id': 'h', 'harness_build': 'b', 'model_id': 'm',
            'recipe_id': 'r', 'observed_profile': {'instruction_digest': 'sha256:' + 'a' * 64, 'skill_digests': []},
            'idempotency_key': key(), **extra}), 422, 'schema-validation-failed')
    observed = ok(w.invoke('work.agent.observe-v1', {'instance_id': w.instance, 'fact': 'observed',
                                                     'valid_for_seconds': 60, 'idempotency_key': key()}))
    assert observed['source'] == 'self-reported'

    def names(schema):
        if isinstance(schema, dict):
            yield from schema.get('properties', {})
            for value in schema.values():
                yield from names(value)
        elif isinstance(schema, list):
            for value in schema:
                yield from names(value)

    from sprintctl.vuoro_adapter import WORK_OPERATION_CONTRACTS
    contracts = [c for c in WORK_OPERATION_CONTRACTS if c.name.startswith(('work.run.', 'work.agent.'))]
    assert contracts
    for contract in contracts:
        claimed = [n for n in names([contract.input_schema, contract.result_schema])
                   if re.search('attest|verified', n)]
        assert not claimed, (contract.name, claimed)
