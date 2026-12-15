"""The extraction slots, with the assistant as producer: propose, poll, accept,
reject (#60, #380, #1007 Wave 2).

These drive the **real** ``AssistantRelationJobs`` over a fake provider object
(no network, no MCP session), against a real user database. What is worth
protecting is the arrangement: the worker gets strings and a provider and
nothing else, the finish phase validates and writes on the polling thread,
and decision 2 is enforced by code whatever the model answers.

#1007 Wave 2 rewrote this file. It used to drive ``RelationJobs`` over a fake
GLiNER runtime; the tests about the threshold, the wedge, alias matching and
unmatched ends went with that producer. Everything downstream of the
producer -- discard-on-re-run, the suppression set, #382's adoption, #390's
note, accept and both rejections -- is ported unchanged in meaning.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
from pathlib import Path

import pytest

from app.assistant.keystore import KeyStore
from app.assistant.providers.base import Done, Failure, ToolCall
from app.assistant.relations import REPORT_TOOL, AssistantRelationJobs, Candidate
from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase
from tests.app._assistant_fakes import TEST_KEY
from tests.app.test_assistant_keystore import fake_keyring

pytestmark = pytest.mark.unit

EXPLANATION = (
    '<p>Chronic hypertension causes hypertensive nephrosclerosis.</p>'
    '<p>Hypertension is a risk factor for stroke.</p>'
)


def payload(response: str) -> dict:
    parsed = json.loads(response)
    assert parsed['success'] is True, parsed.get('error')
    return parsed['data']


def failure(response: str) -> str:
    parsed = json.loads(response)
    assert parsed['success'] is False, parsed.get('data')
    return parsed['error']


# ==================== a provider that sends nothing anywhere ====================

class ScriptedProvider:
    """Duck-types a provider. Each ``stream`` call answers with the next
    scripted list of relations (or a ``Failure``), and records the thread it
    was called on and what it was handed."""

    kind = 'local'
    model = 'fake'

    def __init__(self, *answers, hold: threading.Event = None):
        self.answers = list(answers)
        self.hold = hold
        self.calls = []
        self.entered = threading.Event()

    def stream(self, messages, tools, cancel, *, system=None):
        self.calls.append({'messages': messages, 'tools': tools,
                           'system': system,
                           'thread': threading.current_thread().name})
        answer = self.answers.pop(0) if self.answers else []

        async def gen():
            self.entered.set()
            while self.hold is not None and not self.hold.is_set():
                if cancel.is_set():
                    return
                await asyncio.sleep(0.01)
            if isinstance(answer, Failure):
                yield answer
                return
            yield ToolCall('call_1', 'report_relations', {'relations': answer})
            yield Done('tool_calls')
        return gen()


def rel(head, tail, type_id, reason):
    return {'from_subject_id': head, 'to_subject_id': tail,
            'relation_type_id': type_id, 'reason': reason}


# ==================== the world ====================

@pytest.fixture
def world():
    """A real master and user database, and the bridge over them."""
    with tempfile.TemporaryDirectory() as tmpdir:
        master = MasterDatabase(data_dir=Path(tmpdir))
        user = master.create_user(
            username='proposer', display_name='P', user_types=['student'])
        db = UserDatabase(
            db_path=master.ensure_user_database(user.id),
            user_id=user.id, username=user.username, device_id='dev-test')
        bridge = DatabaseBridge(master_db=master, user_db=db)
        bridge._assistant_keystore_instance = KeyStore(fake_keyring())
        try:
            yield bridge, db
        finally:
            bridge.shutdown_relation_extraction()
            db.close()
            master.close()


@pytest.fixture
def seeded(world):
    """An exam, three active subjects and an archived one, and an entry with
    a real HTML explanation -- which is what the column actually holds."""
    bridge, db = world
    exam = db.create_exam_context('USMLE')
    ids = {}
    for name, status in (('Hypertension', 'active'),
                         ('Hypertensive nephrosclerosis', 'active'),
                         ('Stroke', 'active'), ('Archived', 'archived')):
        ids[name] = db.execute(
            "INSERT INTO subject_nodes (exam_context, name, level_type, "
            "parent_id, sort_order, status) "
            "VALUES ('USMLE', ?, 'Topic', NULL, 0, ?)",
            (name, status)).lastrowid
    db.create_subject_alias(ids['Hypertension'], 'USMLE', 'HTN',
                            alias_type='acronym')
    session = db.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id, "
        "total_questions, total_incorrect) VALUES (1, ?, 1, 1)",
        (exam.id,)).lastrowid
    entry = db.execute(
        "INSERT INTO question_entries (review_session_id, entry_order, "
        "user_answer, correct_answer, explanation) VALUES (?, 1, 'a', 'b', ?)",
        (session, EXPLANATION)).lastrowid
    db.conn.commit()
    return {'exam_id': exam.id, 'entry_id': entry, 'subjects': ids}


def _type_id(db, exam_id, label):
    for t in db.get_relation_types(exam_id, include_retired=True):
        if t['label'] == label:
            return t['id']
    raise AssertionError(f'no seeded type {label!r}')


def _local(db):
    db.update_device_settings(assistant_provider='local',
                              assistant_model='fake-model',
                              assistant_endpoint='http://127.0.0.1:9/v1')


@pytest.fixture
def ready(world):
    """An assistant set up on this computer: a local model, no key needed."""
    _bridge, db = world
    _local(db)


def _install(bridge, provider):
    bridge._relations_provider_factory = lambda kind, model, key, endpoint: provider
    return provider


def _await(bridge, job_id, timeout_s=10.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        report = payload(bridge.pollRelationProposals(job_id))
        if report['state'] != 'running':
            return report
        time.sleep(0.01)
    raise AssertionError(f'job {job_id} never finished')


def _run(bridge, entry_id) -> dict:
    started = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': entry_id})))
    assert started['started'], started
    return _await(bridge, started['job_id'])


# ==================== availability: two states ====================

def test_no_assistant_is_a_success_not_an_error(world, seeded):
    """#1007 decision 1: no fallback. ``success=false`` would make the page
    raise a toast for a button that should not have been drawn (#174)."""
    bridge, _db = world
    status = payload(bridge.getRelationExtractionStatus())
    assert status['ready'] is False
    assert status['assistant']['ready'] is False

    data = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))
    assert data == {'available': False, 'state': 'not_set_up',
                    'started': False, 'reason': 'not_set_up'}


def test_a_provider_with_no_model_is_not_set_up(world):
    bridge, db = world
    db.update_device_settings(assistant_provider='local', assistant_model=None,
                              assistant_endpoint='http://127.0.0.1:9/v1')
    assert payload(bridge.getRelationExtractionStatus())['ready'] is False


def test_a_hosted_provider_needs_the_key_for_this_profile(world):
    bridge, db = world
    db.update_device_settings(assistant_provider='anthropic',
                              assistant_model='claude-x')
    assert payload(bridge.getRelationExtractionStatus())['ready'] is False
    bridge._assistant_keystore().set(db.get_profile_uuid(), 'anthropic', TEST_KEY)
    status = payload(bridge.getRelationExtractionStatus())
    assert status['ready'] is True
    assert status['assistant']['hosted'] is True
    assert status['assistant']['provider_name'] == 'Anthropic'


def test_a_local_model_is_ready_without_a_key(world, ready):
    bridge, _db = world
    status = payload(bridge.getRelationExtractionStatus())
    assert status['ready'] is True
    assert status['assistant']['hosted'] is False
    assert status['assistant']['disclosure_needed'] is False


def test_no_credential_store_is_not_set_up(world):
    bridge, db = world
    db.update_device_settings(assistant_provider='openai', assistant_model='gpt-x')
    bridge._assistant_keystore_instance = KeyStore(fake_keyring('raise'))
    assert payload(bridge.getRelationExtractionStatus())['ready'] is False


# ==================== prepare: what is worth a request ====================

def test_an_entry_with_no_explanation_starts_nothing(world, seeded, ready):
    bridge, db = world
    db.execute("UPDATE question_entries SET explanation = '<p> </p>'")
    db.conn.commit()
    data = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id'], 'token': 't'})))
    assert data['started'] is False and data['reason'] == 'no_explanation'
    assert data['token'] == 't'


def test_an_exam_with_one_subject_starts_nothing(world, ready):
    bridge, db = world
    exam = db.create_exam_context('Solo')
    db.execute("INSERT INTO subject_nodes (exam_context, name, level_type, "
               "parent_id, sort_order, status) VALUES ('Solo', 'Only', 'Topic', "
               "NULL, 0, 'active')")
    session = db.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id, total_questions,"
        " total_incorrect) VALUES (1, ?, 1, 1)", (exam.id,)).lastrowid
    entry = db.execute(
        "INSERT INTO question_entries (review_session_id, entry_order, "
        "user_answer, correct_answer, explanation) VALUES (?, 1, 'a', 'b', 'x')",
        (session,)).lastrowid
    db.conn.commit()
    data = payload(bridge.proposeRelationsForEntry(json.dumps({'entry_id': entry})))
    assert data['reason'] == 'no_subjects'


def test_an_unknown_entry_is_a_sentence(world, ready):
    bridge, _db = world
    assert 'not found' in failure(
        bridge.proposeRelationsForEntry(json.dumps({'entry_id': 4242})))


def test_a_missing_entry_id_is_refused(world, ready):
    bridge, _db = world
    assert 'entry_id is required' in failure(bridge.proposeRelationsForEntry('{}'))


def test_no_user_database_is_refused():
    bridge = DatabaseBridge(master_db=None, user_db=None)
    assert 'No user database' in failure(
        bridge.proposeRelationsForEntry(json.dumps({'entry_id': 1})))


def test_the_request_carries_the_explanation_subjects_and_types(world, seeded, ready):
    bridge, db = world
    provider = _install(bridge, ScriptedProvider([]))
    _run(bridge, seeded['entry_id'])
    [call] = provider.calls
    assert call['tools'] == [REPORT_TOOL]
    text = call['messages'][0]['text']
    assert 'Chronic hypertension causes hypertensive nephrosclerosis.' in text
    assert '<p>' not in text, 'the model is given plain text, never the markup'
    assert f"{seeded['subjects']['Hypertension']}: Hypertension -- also called HTN" in text
    assert 'Archived' not in text, 'an archived subject is not offered'
    causes = _type_id(db, seeded['exam_id'], 'causes')
    assert f'{causes}: causes' in text
    assert 'Link only subjects in the subject list' in call['system']


def test_the_threshold_is_not_read_on_this_path(world, seeded, ready, monkeypatch):
    """#1007: no confidence compares with GLiNER's. Setting the old m028
    preference to its extreme changes nothing."""
    bridge, db = world
    db.update_preferences(relation_confidence_threshold=0.95)
    stroke, htn = seeded['subjects']['Stroke'], seeded['subjects']['Hypertension']
    risk = _type_id(db, seeded['exam_id'], 'risk factor for')
    _install(bridge, ScriptedProvider([rel(htn, stroke, risk, 'Raises the risk.')]))
    assert len(_run(bridge, seeded['entry_id'])['proposals']) == 1


# ==================== the thread contract ====================

def test_the_worker_is_never_handed_the_database(world, seeded, ready, monkeypatch):
    """``base_db.py``: nothing writes from a second thread. Every database
    call during a pass is recorded with its thread; all are the main one, and
    the provider ran on the worker."""
    bridge, db = world
    threads = []
    for name in ('execute', 'fetchone', 'fetchall', 'transaction'):
        original = getattr(db, name)

        def wrapped(*args, _original=original, **kwargs):
            threads.append(threading.current_thread().name)
            return _original(*args, **kwargs)
        monkeypatch.setattr(db, name, wrapped)
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    provider = _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'Why.')]))

    report = _run(bridge, seeded['entry_id'])
    assert report['state'] == 'done' and len(report['proposals']) == 1
    main = threading.current_thread().name
    assert threads and set(threads) == {main}, set(threads)
    assert provider.calls[0]['thread'] != main


# ==================== finish: validate, then write ====================

def test_a_valid_candidate_is_written_unconfirmed_with_the_models_sentence(
        world, seeded, ready):
    bridge, db = world
    htn = seeded['subjects']['Hypertension']
    neph = seeded['subjects']['Hypertensive nephrosclerosis']
    causes = _type_id(db, seeded['exam_id'], 'causes')
    sentence = 'Long-standing high blood pressure scars the kidney.'
    _install(bridge, ScriptedProvider([rel(htn, neph, causes, '  ' + sentence + ' ')]))

    report = _run(bridge, seeded['entry_id'])
    [written] = report['proposals']
    assert written['from_subject_name'] == 'Hypertension'
    assert written['to_subject_name'] == 'Hypertensive nephrosclerosis'
    assert written['label'] == 'causes'
    assert written['passage'] == sentence
    row = db.get_subject_relation(written['relation_id'])
    assert (row['origin'], row['confirmed_at'], row['reason'],
            row['source_entry_id']) == ('extracted', None, sentence,
                                        seeded['entry_id'])
    assert db.get_subject_relations(htn)['relations'] == [], 'invisible until confirmed'


@pytest.mark.parametrize('case', [
    'foreign_id', 'archived', 'self_loop', 'foreign_type', 'retired_type',
    'blank_reason', 'duplicate', 'rejected', 'already_related', 'empty',
])
def test_decision_2_is_enforced_by_code(world, seeded, ready, case):
    """Each refusal the validator makes, end to end against the database."""
    bridge, db = world
    s = seeded['subjects']
    htn, stroke = s['Hypertension'], s['Stroke']
    risk = _type_id(db, seeded['exam_id'], 'risk factor for')
    answers = {
        'foreign_id': [rel(htn, 99999, risk, 'r')],
        'archived': [rel(htn, s['Archived'], risk, 'r')],
        'self_loop': [rel(htn, htn, None, 'r')],
        'blank_reason': [rel(htn, stroke, risk, '   ')],
        'duplicate': [rel(htn, stroke, risk, 'a'), rel(htn, stroke, risk, 'b')],
        'rejected': [rel(htn, stroke, risk, 'r')],
        'already_related': [rel(htn, stroke, risk, 'r')],
        'empty': [],
    }
    if case == 'foreign_type':
        other = db.create_exam_context('Other')
        answers[case] = [rel(htn, stroke, _type_id(db, other.id, 'causes'), 'r')]
    if case == 'retired_type':
        db.retire_relation_type(risk)
        answers[case] = [rel(htn, stroke, risk, 'r')]
    if case == 'rejected':
        db.record_relation_rejection(htn, stroke, kind='not_related',
                                     relation_type_id=risk)
    if case == 'already_related':
        db.create_subject_relation(htn, stroke, 'By hand.', relation_type_id=risk)
    db.conn.commit()
    _install(bridge, ScriptedProvider(answers[case]))

    report = _run(bridge, seeded['entry_id'])
    expected = {
        'foreign_id': {'unknown_subject': 1}, 'archived': {'unknown_subject': 1},
        'self_loop': {'self_loop': 1}, 'foreign_type': {'unknown_type': 1},
        'retired_type': {'unknown_type': 1}, 'blank_reason': {'bad_reason': 1},
        'duplicate': {'duplicate': 1}, 'rejected': {'suppressed': 1},
        'already_related': {'suppressed': 1}, 'empty': {},
    }[case]
    assert report['refused'] == expected
    assert len(report['proposals']) == (1 if case == 'duplicate' else 0)
    unconfirmed = db.fetchall("SELECT id FROM subject_relations "
                              "WHERE origin = 'extracted'")
    assert len(unconfirmed) == (1 if case == 'duplicate' else 0)


def test_a_symmetric_pair_given_in_reverse_is_stored_once_canonically(
        world, seeded, ready):
    bridge, db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    confused = _type_id(db, seeded['exam_id'], 'confused with')
    high, low = max(htn, stroke), min(htn, stroke)
    _install(bridge, ScriptedProvider([rel(high, low, confused, 'One.'),
                                       rel(low, high, confused, 'Two.')]))
    report = _run(bridge, seeded['entry_id'])
    [written] = report['proposals']
    assert (written['from_subject_id'], written['to_subject_id']) == (low, high)
    assert report['refused'] == {'duplicate': 1}


def test_a_symmetric_rejection_suppresses_the_reverse_spelling(world, seeded, ready):
    bridge, db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    confused = _type_id(db, seeded['exam_id'], 'confused with')
    db.record_relation_rejection(min(htn, stroke), max(htn, stroke),
                                 kind='not_related', relation_type_id=confused)
    _install(bridge, ScriptedProvider(
        [rel(max(htn, stroke), min(htn, stroke), confused, 'Mixed up.')]))
    report = _run(bridge, seeded['entry_id'])
    assert report['proposals'] == [] and report['refused'] == {'suppressed': 1}


def test_a_subject_archived_while_the_model_thought_is_refused(world, seeded, ready):
    """Validation reads the database at finish, not the prompt's snapshot."""
    bridge, db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    hold = threading.Event()
    provider = _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'r')], hold=hold))
    started = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))
    assert provider.entered.wait(5)
    db.execute("UPDATE subject_nodes SET status = 'archived' WHERE id = ?", (stroke,))
    db.conn.commit()
    hold.set()
    report = _await(bridge, started['job_id'])
    assert report['proposals'] == [] and report['refused'] == {'unknown_subject': 1}


def test_an_untyped_candidate_reads_as_related(world, seeded, ready):
    bridge, _db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'Linked.')]))
    [written] = _run(bridge, seeded['entry_id'])['proposals']
    assert written['relation_type_id'] is None
    assert written['label'] == 'is related to'


def test_an_over_long_reason_is_refused_not_truncated(world, seeded, ready):
    """Truncating would store words the model did not write as the reason."""
    bridge, db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    neph = seeded['subjects']['Hypertensive nephrosclerosis']
    _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'x' * 2500),
                                       rel(htn, neph, None, 'Fine.')]))
    report = _run(bridge, seeded['entry_id'])
    assert len(report['proposals']) == 1
    assert report['refused'] == {'bad_reason': 1}


def test_a_malformed_item_is_counted_and_the_rest_are_kept(world, seeded, ready):
    bridge, _db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    _install(bridge, ScriptedProvider([
        {'from_subject_id': 'Hypertension', 'to_subject_id': stroke,
         'relation_type_id': None, 'reason': 'a name, not an id'},
        rel(htn, stroke, None, 'Fine.')]))
    report = _run(bridge, seeded['entry_id'])
    assert len(report['proposals']) == 1
    assert report['refused'] == {'malformed': 1}


# ==================== re-running (#382) ====================

def test_re_running_replaces_that_entrys_own_proposals(world, seeded, ready):
    bridge, db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'One.')],
                                      [rel(htn, stroke, None, 'One.')]))
    first = _run(bridge, seeded['entry_id'])
    was = first['proposals'][0]['relation_id']
    second = _run(bridge, seeded['entry_id'])
    assert second['counts']['previous_discarded'] == 1
    assert len(second['proposals']) == 1, (
        're-running must propose again, not report its own previous rows as '
        'suppressed')
    assert db.get_subject_relation(was) is None


def test_re_running_keeps_what_the_student_confirmed_or_rejected(world, seeded, ready):
    bridge, db = world
    s = seeded['subjects']
    htn, stroke, neph = s['Hypertension'], s['Stroke'], s['Hypertensive nephrosclerosis']
    causes = _type_id(db, seeded['exam_id'], 'causes')
    risk = _type_id(db, seeded['exam_id'], 'risk factor for')
    both = [rel(htn, neph, causes, 'One.'), rel(htn, stroke, risk, 'Two.')]
    _install(bridge, ScriptedProvider(list(both), list(both)))
    first = _run(bridge, seeded['entry_id'])
    by_type = {p['relation_type_id']: p['relation_id'] for p in first['proposals']}
    db.confirm_subject_relation(by_type[causes])
    payload(bridge.rejectRelationProposal(json.dumps({
        'relation_id': by_type[risk], 'kind': 'not_related'})))

    second = _run(bridge, seeded['entry_id'])
    assert db.get_subject_relation(by_type[causes])['confirmed_at'] is not None
    assert second['proposals'] == []
    assert second['refused'] == {'suppressed': 2}
    assert second['counts']['previous_discarded'] == 0


def test_writing_by_hand_onto_a_proposal_adopts_it(world, seeded, ready):
    """#382's adoption is untouched by the producer swap."""
    bridge, db = world
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    risk = _type_id(db, seeded['exam_id'], 'risk factor for')
    _install(bridge, ScriptedProvider([rel(htn, stroke, risk, 'Model says.')]))
    [proposal] = _run(bridge, seeded['entry_id'])['proposals']
    adopted = db.create_subject_relation(htn, stroke, 'In my words.',
                                         relation_type_id=risk)
    assert adopted['id'] == proposal['relation_id']
    assert adopted['adopted_proposal'] is True


# ==================== failure, cancellation ====================

def test_a_failure_surfaces_as_a_sentence(world, seeded, ready):
    bridge, db = world
    _install(bridge, ScriptedProvider(Failure('rate_limited', 'panel copy', 429)))
    report = _await(bridge, payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))['job_id'])
    assert report['state'] == 'failed'
    assert report['code'] == 'rate_limited'
    assert report['error']['retryable'] is True
    assert 'Find related topics' in report['message']
    assert db.fetchall("SELECT id FROM subject_relations") == []


def test_a_key_failure_offers_no_retry(world, seeded, ready):
    bridge, _db = world
    _install(bridge, ScriptedProvider(Failure(
        'auth', 'The provider refused the key. Check the key in Settings, then WIMI.', 401)))
    report = _await(bridge, payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))['job_id'])
    assert report['error']['retryable'] is False
    assert 'Settings, then WIMI' in report['message']


def test_cancel_works(world, seeded, ready):
    bridge, db = world
    hold = threading.Event()
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    provider = _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'r')], hold=hold))
    started = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))
    assert provider.entered.wait(5)
    try:
        assert payload(bridge.cancelRelationExtraction(started['job_id']))['cancelled'] is True
        report = _await(bridge, started['job_id'])
    finally:
        hold.set()
    assert report['state'] == 'cancelled'
    assert db.fetchall("SELECT id FROM subject_relations") == [], 'nothing written'
    assert payload(bridge.cancelRelationExtraction(started['job_id']))['cancelled'] is False


def test_an_unknown_job_polls_as_a_failure(world, ready):
    bridge, _db = world
    report = payload(bridge.pollRelationProposals('nope'))
    assert report['state'] == 'failed' and report['code'] == 'unknown_job'


def test_the_token_comes_back_untouched(world, seeded, ready):
    bridge, _db = world
    _install(bridge, ScriptedProvider([]))
    token = {'entry': seeded['entry_id'], 'n': 3}
    started = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id'], 'token': token})))
    report = _await(bridge, started['job_id'])
    assert report['token'] == token and report['entry_id'] == seeded['entry_id']


def test_the_previous_job_is_forgotten_when_a_new_one_starts(world, seeded, ready):
    bridge, _db = world
    _install(bridge, ScriptedProvider([], []))
    first = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))['job_id']
    _await(bridge, first)
    second = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))['job_id']
    _await(bridge, second)
    assert payload(bridge.pollRelationProposals(first))['code'] == 'unknown_job'
    assert payload(bridge.pollRelationProposals(second))['state'] == 'done'


def test_a_closed_profile_mid_pass_is_reported_not_written(world, seeded, ready):
    bridge, _db = world
    hold = threading.Event()
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    provider = _install(bridge, ScriptedProvider([rel(htn, stroke, None, 'r')], hold=hold))
    started = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))
    assert provider.entered.wait(5)
    kept, bridge.user_db = bridge.user_db, None
    hold.set()
    try:
        report = _await(bridge, started['job_id'])
        assert report['state'] == 'done'
        assert report['reason'] == 'profile_closed'
        assert report['proposals'] == []
    finally:
        bridge.user_db = kept


def test_an_injected_job_runner_is_used(world, seeded, ready):
    bridge, _db = world
    jobs = AssistantRelationJobs()
    bridge._relations_jobs_obj = jobs
    _install(bridge, ScriptedProvider([]))
    started = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))
    assert jobs.poll(started['job_id'])['state'] in ('running', 'done')


# ==================== the disclosure (decision 4) ====================

def _hosted(bridge, db, kind='anthropic', endpoint=None):
    db.update_device_settings(assistant_provider=kind, assistant_model='m',
                              assistant_endpoint=endpoint)
    bridge._assistant_keystore().set(db.get_profile_uuid(), kind, TEST_KEY)


def test_a_hosted_provider_sends_nothing_until_the_disclosure_is_acknowledged(
        world, seeded):
    bridge, db = world
    _hosted(bridge, db)
    provider = _install(bridge, ScriptedProvider([]))
    assert payload(bridge.getRelationExtractionStatus())['assistant']['disclosure_needed']

    first = payload(bridge.proposeRelationsForEntry(
        json.dumps({'entry_id': seeded['entry_id']})))
    assert first['started'] is False
    assert first['reason'] == 'disclosure_needed'
    assert first['provider_name'] == 'Anthropic'
    assert provider.calls == [], 'nothing may be sent before Continue'

    assert payload(bridge.acknowledgeRelationsDisclosure()) == {'seen': True}
    assert db.get_device_settings().relations_disclosure_seen is True
    report = _run(bridge, seeded['entry_id'])
    assert report['state'] == 'done' and len(provider.calls) == 1


def test_a_local_model_is_not_disclosed(world, seeded, ready):
    bridge, _db = world
    provider = _install(bridge, ScriptedProvider([]))
    _run(bridge, seeded['entry_id'])
    assert len(provider.calls) == 1


def test_the_disclosure_names_a_compatible_service_by_its_host(world):
    bridge, db = world
    _hosted(bridge, db, 'openai', 'https://llm.example.org/v1')
    name = payload(bridge.getRelationExtractionStatus())['assistant']['provider_name']
    assert name == 'the service at llm.example.org'
    assert bridge._relations_provider_name('openai', None) == 'OpenAI'


def test_changing_the_provider_asks_again(world):
    """The sentence the student agreed to named the old recipient."""
    bridge, db = world
    _hosted(bridge, db)
    payload(bridge.acknowledgeRelationsDisclosure())
    payload(bridge.saveAssistantSettings(json.dumps(
        {'provider': 'anthropic', 'model': 'another-model'})))
    assert db.get_device_settings().relations_disclosure_seen is True, (
        'a new model at the same provider is the same recipient')
    payload(bridge.saveAssistantSettings(json.dumps(
        {'provider': 'openai', 'model': 'gpt-x',
         'endpoint': 'https://llm.example.org/v1'})))
    assert db.get_device_settings().relations_disclosure_seen is False


# ==================== accept ====================

def _one(bridge, db, seeded, type_label='causes'):
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    type_id = _type_id(db, seeded['exam_id'], type_label)
    _install(bridge, ScriptedProvider([rel(htn, stroke, type_id, 'A sentence.')]))
    return _run(bridge, seeded['entry_id'])['proposals'][0]


def test_accepting_confirms_and_the_relation_becomes_visible(world, seeded, ready):
    bridge, db = world
    relation_id = _one(bridge, db, seeded)['relation_id']
    confirmed = payload(bridge.acceptRelationProposal(
        json.dumps({'relation_id': relation_id})))
    assert confirmed['confirmed_at'] is not None
    panel = db.get_subject_relations(seeded['subjects']['Hypertension'])
    assert [r['relation_id'] for r in panel['relations']] == [relation_id]


def test_accepting_with_an_edited_reason_and_a_new_type(world, seeded, ready):
    bridge, db = world
    relation_id = _one(bridge, db, seeded)['relation_id']
    risk = _type_id(db, seeded['exam_id'], 'risk factor for')
    confirmed = payload(bridge.acceptRelationProposal(json.dumps({
        'relation_id': relation_id,
        'reason': 'High pressure damages the vessels that supply the brain.',
        'relation_type_id': risk, 'change_type': True})))
    assert confirmed['relation_type_id'] == risk
    assert confirmed['reason'].startswith('High pressure damages')


def test_a_blank_reason_is_refused_with_its_sentence(world, seeded, ready):
    bridge, db = world
    relation_id = _one(bridge, db, seeded)['relation_id']
    assert 'needs a reason' in failure(bridge.acceptRelationProposal(json.dumps({
        'relation_id': relation_id, 'reason': '  '})))


def test_accepting_needs_a_relation_id(world, ready):
    bridge, _db = world
    assert 'relation_id is required' in failure(bridge.acceptRelationProposal('{}'))


# ==================== reject ====================

def test_the_kind_has_no_default(world, seeded, ready):
    bridge, _db = world
    message = failure(bridge.rejectRelationProposal(json.dumps({
        'from_subject_id': seeded['subjects']['Hypertension'],
        'to_subject_id': seeded['subjects']['Stroke']})))
    assert 'kind is required' in message
    assert 'misread' in message and 'not_related' in message


def test_a_misread_is_scoped_to_its_entry(world, seeded, ready):
    bridge, db = world
    relation_id = _one(bridge, db, seeded)['relation_id']
    result = payload(bridge.rejectRelationProposal(json.dumps({
        'relation_id': relation_id, 'kind': 'misread'})))
    assert result['rejection']['kind'] == 'misread'
    assert result['rejection']['source_entry_id'] == seeded['entry_id']
    assert db.rejected_pairs_for_entry(None) == set()
    assert db.rejected_pairs_for_entry(seeded['entry_id'])


def test_never_related_is_not_proposed_again_on_any_entry(world, seeded, ready):
    """Decision 3: a "Never related" pair is refused before it is proposed."""
    bridge, db = world
    relation_id = _one(bridge, db, seeded)['relation_id']
    payload(bridge.rejectRelationProposal(json.dumps({
        'relation_id': relation_id, 'kind': 'not_related'})))
    other = _second_entry(db, seeded)
    htn, stroke = seeded['subjects']['Hypertension'], seeded['subjects']['Stroke']
    causes = _type_id(db, seeded['exam_id'], 'causes')
    _install(bridge, ScriptedProvider([rel(htn, stroke, causes, 'Again.')]))
    report = _run(bridge, other)
    assert report['proposals'] == [] and report['refused'] == {'suppressed': 1}


def test_a_rejection_and_its_deletion_are_atomic(world, seeded, ready, monkeypatch):
    bridge, db = world
    relation_id = _one(bridge, db, seeded)['relation_id']

    def explode(_rid):
        raise RuntimeError('the delete failed')
    monkeypatch.setattr(db, 'delete_subject_relation', explode)
    assert 'the delete failed' in failure(bridge.rejectRelationProposal(
        json.dumps({'relation_id': relation_id, 'kind': 'not_related'})))
    assert db.get_subject_relation(relation_id) is not None
    assert db.rejected_pairs_for_entry(seeded['entry_id']) == set()


def test_rejecting_a_pair_with_no_row_is_allowed(world, seeded, ready):
    bridge, db = world
    result = payload(bridge.rejectRelationProposal(json.dumps({
        'from_subject_id': seeded['subjects']['Hypertension'],
        'to_subject_id': seeded['subjects']['Stroke'],
        'kind': 'not_related'})))
    assert result['deleted'] is False
    assert db.rejected_pairs_for_entry(None)


def test_rejecting_an_unknown_relation_is_a_sentence(world, ready):
    bridge, _db = world
    assert 'not found' in failure(bridge.rejectRelationProposal(
        json.dumps({'relation_id': 4242, 'kind': 'misread'})))


# ==================== #390: a pair waiting on another entry ====================

def _second_entry(db, seeded) -> int:
    session = db.fetchone(
        'SELECT review_session_id FROM question_entries WHERE id = ?',
        (seeded['entry_id'],))['review_session_id']
    entry = db.execute(
        "INSERT INTO question_entries (review_session_id, entry_order, "
        "user_answer, correct_answer, explanation) VALUES (?, 2, 'a', 'b', ?)",
        (session, EXPLANATION)).lastrowid
    db.conn.commit()
    return entry


def _same_pair(bridge, db, seeded, times=2):
    htn = seeded['subjects']['Hypertension']
    neph = seeded['subjects']['Hypertensive nephrosclerosis']
    causes = _type_id(db, seeded['exam_id'], 'causes')
    _install(bridge, ScriptedProvider(
        *[[rel(htn, neph, causes, 'Chronic hypertension scars the kidney.')]
          for _ in range(times)]))
    return causes


def test_a_pair_waiting_on_another_entry_is_named(world, seeded, ready):
    bridge, db = world
    causes = _same_pair(bridge, db, seeded)
    db.execute("UPDATE review_sessions SET session_name = 'IM Day 11'")
    db.conn.commit()
    other = _second_entry(db, seeded)
    assert len(_run(bridge, seeded['entry_id'])['proposals']) == 1   # unanswered
    second = _run(bridge, other)
    assert second['proposals'] == []
    assert second['pending_elsewhere'] == [{
        'from_subject_name': 'Hypertension',
        'to_subject_name': 'Hypertensive nephrosclerosis',
        'label': 'causes', 'relation_type_id': causes,
        'entry_id': seeded['entry_id'], 'session_name': 'IM Day 11',
        'entry_order': 1,
    }]


def test_an_entrys_own_rerun_names_nothing(world, seeded, ready):
    bridge, db = world
    _same_pair(bridge, db, seeded)
    _run(bridge, seeded['entry_id'])
    again = _run(bridge, seeded['entry_id'])
    assert len(again['proposals']) == 1 and again['pending_elsewhere'] == []


def test_a_rejected_pair_gets_no_note_even_while_pending_elsewhere(world, seeded, ready):
    bridge, db = world
    causes = _same_pair(bridge, db, seeded)
    other = _second_entry(db, seeded)
    _run(bridge, seeded['entry_id'])
    payload(bridge.rejectRelationProposal(json.dumps({
        'from_subject_id': seeded['subjects']['Hypertension'],
        'to_subject_id': seeded['subjects']['Hypertensive nephrosclerosis'],
        'relation_type_id': causes, 'kind': 'not_related'})))
    second = _run(bridge, other)
    assert second['proposals'] == [] and second['pending_elsewhere'] == []


def test_a_confirmed_relation_gets_no_note(world, seeded, ready):
    bridge, db = world
    _same_pair(bridge, db, seeded)
    other = _second_entry(db, seeded)
    first = _run(bridge, seeded['entry_id'])
    db.confirm_subject_relation(first['proposals'][0]['relation_id'])
    second = _run(bridge, other)
    assert second['proposals'] == [] and second['pending_elsewhere'] == []


def test_a_hand_written_relation_gets_no_note(world, seeded, ready):
    bridge, db = world
    causes = _same_pair(bridge, db, seeded, times=1)
    db.create_subject_relation(
        seeded['subjects']['Hypertension'],
        seeded['subjects']['Hypertensive nephrosclerosis'],
        'Written by hand.', relation_type_id=causes)
    report = _run(bridge, seeded['entry_id'])
    assert report['proposals'] == [] and report['pending_elsewhere'] == []


def test_a_pair_with_no_subject_row_gets_no_note(world, seeded):
    """A note must never read "None causes None"."""
    bridge, db = world
    causes = _type_id(db, seeded['exam_id'], 'causes')
    key = (1, 2, causes)

    class _Db:
        @staticmethod
        def pending_proposals_elsewhere(_exam, _entry):
            return {key: {'entry_id': 9, 'session_name': 'S', 'entry_order': 1}}

    cand = Candidate(1, 2, causes, 'x')
    types = {causes: {'label': 'causes'}}
    assert bridge._relations_pending_elsewhere(
        _Db, [cand], set(), 'USMLE', 5, {}, types) == []
    named = {1: {'name': 'A'}, 2: {'name': 'B'}}
    assert len(bridge._relations_pending_elsewhere(
        _Db, [cand], set(), 'USMLE', 5, named, types)) == 1   # control
