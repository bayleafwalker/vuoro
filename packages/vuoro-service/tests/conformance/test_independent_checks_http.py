"""Work that needs checks by someone else, over HTTP against the pinned owner.

The service resolves both identities; the owner compares them. See
docs/architecture/grant-and-identity-enforcement.md.
"""
from dataclasses import replace
import hashlib
import json

import pytest

from .test_grant_qualification_http import PATCH, PUBLIC, key, ok, refused, world  # noqa: F401

VERIFY = 'work.outcome.verify-v1'
CONTRACT = {'verification_profile': 'identity-separated', 'evidence_obligations': ['tests']}
DIGEST = 'sha256:' + 'a' * 64
pytestmark = pytest.mark.essential_safety


@pytest.fixture
def team(world):  # noqa: F811
    w = world
    worker = replace(w.identities['proposer'], actor='worker', authorities=PUBLIC | {'work:claim'})
    verifier = replace(worker, actor='verifier', principal_id='github:500:0',
                       authorities=frozenset({'work:read', 'work:evidence', 'work.outcome.verify'}))
    reviewer = replace(verifier, actor='reviewer', principal_id='github:600:0')
    w.identities.update({
        'worker': worker, 'verifier': verifier,
        # The worker's own principal with the authority, also after a reissue.
        'worker-verifier': replace(verifier, principal_id=worker.principal_id),
        'reissued-worker-verifier': replace(verifier, principal_id='github:100:1'),
        # Everything else an operator may hold does not give a verdict.
        'operator': replace(reviewer, authorities=PUBLIC | {
            'work:lifecycle', 'work:approve', 'work.effect.accept', 'work.effect.get'}),
        'browser': replace(reviewer, principal_id='github:700:0', browser_work_review=True,
                           authorities=frozenset({'work:review.accept'})),
    })

    def call(operation, arguments, token):
        envelope = {'schema_version': 'invocation/v1', 'request_id': key(), 'repo_id': w.owner.store.repo_id,
                    'catalog_revision': w.registry.revision, 'operation': operation, 'arguments': arguments}
        if operation in (VERIFY, 'work.outcome.accept-v1', 'work.decision.record', 'work.reservation.reserve-v1'):
            envelope['idempotency_key'] = arguments.get('idempotency_key') or key()
        return w.http.post('/api/invoke/v1', json=envelope,
            headers={'Authorization': 'Bearer ' + token, 'X-Vuoro-Client-Protocol': '1'})

    def item(contract=None):
        subject = int(w.owner.new_subject())
        if contract is not None:
            ok(call('work.reservation.reserve-v1', {'item_id': subject, 'actor': 'worker', 'session_id': 'checks',
                'expected_revision': w.owner.pg.item_release_revision(w.owner.store, subject),
                'acceptance_contract': contract}, 'worker'))
        return subject

    def report(subject):
        """The worker claims the item and reports its own checks as passed."""
        run = w.run('worker')
        lease = ok(call('work.lease.acquire-v1', {'item_id': subject, 'run_id': run,
                                                  'idempotency_key': key()}, 'worker'))['lease']
        done = ok(call('work.lease.report-outcome-v1', {'lease_id': lease['lease_id'], 'run_id': run,
            'outcome': 'succeeded', 'summary': 'done', 'payload': {'worker': 'failed'},
            'checks': [{'name': 'tests', 'status': 'passed'}], 'idempotency_key': key()}, 'worker'))
        return done, lease

    def evidence(run, found, token, *, confirms=True):
        name = 'check-' + key()
        detail = {'report_id': found['report_id']}
        ok(call('work.evidence.append-v1', {'run_id': run, 'item_id': name, 'kind': 'check', 'ref': 'fixture:check',
            'collector': 'fixture/v1',
            'digest': 'sha256:' + hashlib.sha256(json.dumps(detail).encode()).hexdigest(),
            'validity': {'basis': 'indefinite', 'valid_from': '2026-10-06T00:00:00Z', 'valid_until': None,
                         'component_digests': {}},
            'claims': [{'claim_type': 'observation', 'subject': 'tests', 'grant_id': None, 'freshness': None,
                        'confirms': confirms, 'detail': detail}],
            'provenance': {}, 'chain_seq': 0, 'chain_prev_digest': None, 'idempotency_key': key()}, token))
        return name

    def verdict(subject, found, lease, token, status='passed', cite=True, **changed):
        run = w.run(token)
        check = {'name': 'tests', 'status': status}
        if cite:
            check['evidence_item_id'] = evidence(run, found, token, confirms=status == 'passed')
        return call(VERIFY, {'item_id': subject, 'report_id': found['report_id'],
            'payload_digest': found['payload_digest'], 'release_digest': lease['basis_release_digest'],
            'run_id': run, 'checks': [check], 'rationale': 'Ran the tests', 'idempotency_key': key(),
            **changed}, token)

    def status(subject):
        return w.owner.pg.get_work_item(w.owner.store, subject)['status']

    w.call, w.item, w.report, w.verdict, w.status = call, item, report, verdict, status
    with w.client() as w.http:
        yield w


def test_ordinary_work_still_settles_on_the_workers_report(team):
    subject = team.item()
    done, _lease = team.report(subject)
    assert done['settled'] and team.status(subject) == 'done'


def test_only_a_verdict_of_another_principal_settles_the_work(team):
    subject = team.item(CONTRACT)
    done, lease = team.report(subject)
    found = done['report']
    assert (done['settled'], found['disposition']) == (False, 'awaiting-verification')
    before = team.rows('work_decision', 'work_outcome_report', 'work_lease')

    refused(team.call(VERIFY, {'item_id': subject, 'report_id': found['report_id'],
        'payload_digest': found['payload_digest'], 'release_digest': lease['basis_release_digest'],
        'run_id': team.run('operator'), 'checks': [{'name': 'tests', 'status': 'passed'}],
        'rationale': 'No authority', 'idempotency_key': key()}, 'operator'), 403, 'authority-required')
    for token in ('worker-verifier', 'reissued-worker-verifier'):
        refused(team.verdict(subject, found, lease, token), 403, 'independent-verifier-required')
    refused(team.verdict(subject, found, lease, 'verifier', cite=False), 422, 'evidence-missing')
    refused(team.verdict(subject, found, lease, 'verifier', payload_digest='0' * 64), 409, 'verification-basis-stale')
    # A reviewer in the browser and a plain decision do not replace the verdict.
    refused(team.call('work.outcome.accept-v1', {'item_id': subject, 'report_id': found['report_id'],
        'payload_digest': found['payload_digest'], 'release_digest': lease['basis_release_digest'],
        'rationale': 'Plain accept', 'idempotency_key': key()}, 'browser'), 409, 'review-verification-unsatisfied')
    refused(team.call('work.decision.record', {'item_id': subject, 'kind': 'accept', 'rationale': 'Plain accept',
        'evidence_digests': [found['payload_digest']], 'release_digest': lease['basis_release_digest']},
        'operator'), 409, 'invalid-transition')
    assert team.rows('work_decision', 'work_outcome_report', 'work_lease') == before
    assert team.status(subject) == 'active'

    result = ok(team.verdict(subject, found, lease, 'verifier'))
    assert (result['verdict'], result['settled'], result['verifier_principal_id']) == ('passed', True, 'github:500:0')
    assert result['report']['principal_id'] == 'github:100:0'
    assert team.status(subject) == 'done'


def test_a_failed_check_rejects_the_report_and_frees_the_work(team):
    subject = team.item(CONTRACT)
    done, lease = team.report(subject)
    result = ok(team.verdict(subject, done['report'], lease, 'verifier', status='failed'))
    assert (result['settled'], result['report']['disposition'], result['report']['reason_code']) == (
        False, 'rejected', 'verification-failed')
    assert team.status(subject) != 'done'
    again, _lease = team.report(subject)
    assert again['report']['disposition'] == 'awaiting-verification'


def test_effect_reads_refuse_work_that_needs_independent_checks(team):
    """Their published results cannot carry this contract. The owner still takes the proposal."""
    def propose(contract):
        intent = ok(team.call('work.effect.propose-v1', {'run_id': team.run('worker'), 'item_id': team.item(contract),
            'repository': 'example', 'base_commit': 'b' * 40, 'title': 'Typo', 'rationale': 'Fix typo',
            'unified_diff': PATCH, 'idempotency_key': key()}, 'worker'))['intent']
        return {'intent_id': intent['intent_id'], 'intent_revision': intent['revision']}

    # The same contract without the requirement can be read.
    asked = propose({**CONTRACT, 'verification_profile': 'checked'})
    for read in ('basis-v1', 'basis-v2', 'export-proposal-v2', 'export-proposal-v3', 'export-proposal-v4'):
        ok(team.call(f'work.effect.{read}', asked, 'operator'))
    asked = propose(CONTRACT)
    for version in (1, 2):
        refused(team.call(f'work.effect.basis-v{version}', asked, 'operator'), 409, 'effect-basis-invalid')
    for version in (2, 3, 4):
        refused(team.call(f'work.effect.export-proposal-v{version}', asked, 'operator'), 409,
                'proposal-export-unsupported-contract')
