"""An assistant's change to Anki, end to end against the fake (#1203 Wave 1).

The bridge's ``assistant_apply``, ``assistant_undo`` and
``assistant_reconcile`` jobs, run on the one ``wimi-anki`` worker against
``tests/_fake_ankiconnect.py`` (never a real Anki), with a ``user_db`` that
raises when touched from any thread but this one: the guard that the worker
never reaches the database (``test_anki_bridge.ThreadGuardedDB``).

The operations are test-only (``tests/_anki_remote_test_ops.py``): Wave 1
ships the machinery and no Anki change a student can be offered.
"""
from __future__ import annotations

import json
import time

import pytest

from app.anki.assistant_changes import CHANGED_SINCE_MESSAGE, CRASH_MESSAGE
from app.bridge import DatabaseBridge
from database import proposal_ops
from database.user_db import UserDatabase
from tests._anki_remote_test_ops import (
    register_remote_test_ops, unregister_remote_test_ops,
)
from tests._fake_ankiconnect import FakeAnkiConnect
from tests.app.test_anki_bridge import ThreadGuardedDB


@pytest.fixture(autouse=True)
def ops():
    register_remote_test_ops()
    yield
    unregister_remote_test_ops()


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        for cid in (101, 102, 103):
            fake.add_card(cid, note_id=10, queue=2, type=2)
        yield fake


@pytest.fixture
def real_db(tmp_path, anki):
    db = UserDatabase(tmp_path / 'anki.db', user_id=1, username='anki_user')
    db.update_device_settings(ankiconnect_port=anki.port)
    yield db
    db.close()


@pytest.fixture
def bridge(real_db):
    guarded = ThreadGuardedDB(real_db)
    b = DatabaseBridge(master_db=None, user_db=guarded)
    b.events = []
    b.assistantEvent.connect(lambda text: b.events.append(json.loads(text)))
    yield b
    b.teardownAnki()
    assert guarded.violations == [], f'worker touched the database: {guarded.violations}'


def _ok(raw):
    payload = json.loads(raw)
    assert payload['success'], payload.get('error')
    return payload.get('data')


def _file(db, cards=(101, 102), observed=None, batch_id=None, op='test.anki_suspend'):
    if op == 'test.anki_suspend':
        payload = {'card_ids': list(cards),
                   'observed': observed if observed is not None
                   else {str(c): False for c in cards},
                   'anki_profile': 'User 1'}
    else:
        payload = {'note_ids': list(cards), 'observed': observed or []}
    return db.create_proposal(op, payload, batch_id=batch_id)


def _row(db, pid):
    return dict(db.fetchone('SELECT * FROM assistant_proposals WHERE id = ?', (pid,)))


def _settle(bridge, deadline_s=10.0):
    """Run finished jobs' finishes here, until none is outstanding."""
    jobs = bridge._anki_jobs()
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        jobs.collect_ready()
        if jobs.outstanding_durable() == 0:
            return
        time.sleep(0.01)
    raise AssertionError('an assistant Anki job never finished')


def _accept(bridge, pid):
    out = _ok(bridge.acceptProposals(json.dumps({'ids': [pid]})))
    _settle(bridge)
    return out


# -- apply ---------------------------------------------------------------------

def test_an_accepted_change_is_made_in_anki_and_recorded(bridge, real_db, anki):
    """The stdio route: a change filed with no window waits, and the page's
    Accept makes it through the job."""
    pid = _file(real_db)['proposal_id']
    out = _accept(bridge, pid)
    assert out['anki'] == {'started': [pid], 'refused': []}
    assert anki.cards[101]['queue'] == -1 and anki.cards[102]['queue'] == -1
    row = _row(real_db, pid)
    assert row['status'] == 'applied'
    assert json.loads(row['result_json'])['suspended'] == [101, 102]
    assert {m['target_id'] for m in real_db.get_assistant_marks('anki_card', [101, 102])} \
        == {101, 102}
    assert any(e['kind'] == 'applied' and e['proposal_id'] == pid for e in bridge.events)


def test_a_change_made_against_something_changed_since_is_stale(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    anki.cards[102]['queue'] = -1          # the student suspended it in Anki
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'stale'
    assert 'changed in Anki since' in row['error']
    assert anki.cards[101]['queue'] == 2   # nothing written


def test_anki_refusing_fails_the_change_with_its_own_words(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    anki.fail_actions['multi'] = 'collection is not available'
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'failed'
    assert 'collection is not available' in row['error']
    assert 'Suspend cards' in row['error']


def test_anki_closed_at_accept_records_nothing_and_leaves_it_pending(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    anki.stop()
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'pending' and row['result_json'] is None
    assert 'Open Anki' in row['error']
    assert real_db.get_assistant_marks('anki_card', [101]) == []


def test_a_part_made_change_is_applied_with_the_failures_named(bridge, real_db, anki):
    """multi is not atomic: one item's failure does not stop the others."""
    pid = _file(real_db, cards=(101, 102, 103))['proposal_id']
    anki.fail_if = lambda action, params: (
        'card is locked' if action == 'suspend' and params.get('cards') == [102] else None)
    _accept(bridge, pid)
    result = json.loads(_row(real_db, pid)['result_json'])
    assert _row(real_db, pid)['status'] == 'applied'
    assert result['partial'] is True
    assert result['suspended'] == [101, 103]
    assert result['failed'] == [{'card_id': 102, 'error': 'card is locked'}]
    assert {m['target_id'] for m in real_db.get_assistant_marks('anki_card', [101, 102, 103])} \
        == {101, 103}


def test_a_thousand_item_change_is_sent_in_chunks_of_a_hundred(bridge, real_db, anki):
    """Owner's Q13 (no limit): any size, in requests of CHUNK_ITEMS."""
    ids = list(range(5000, 6000))
    for cid in ids:
        anki.add_card(cid, note_id=11, queue=0)
    pid = _file(real_db, cards=ids)['proposal_id']
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    multis = [r for r in anki.requests if r.get('action') == 'multi'
              and r['params']['actions'][0]['action'] == 'suspend']
    assert len(multis) == 10
    assert all(len(r['params']['actions']) == 100 for r in multis)
    assert all(anki.cards[c]['queue'] == -1 for c in ids)


def test_a_change_that_asks_first_is_never_made_directly(bridge, real_db, anki):
    pid = _file(real_db, cards=(10,), op='test.anki_delete_notes')['proposal_id']
    with pytest.raises(Exception, match='asks the student first'):
        bridge.start_assistant_anki_apply(pid, surface='direct')
    assert _row(real_db, pid)['result_json'] is None


def test_a_mixed_accept_commits_wimi_then_starts_anki(bridge, real_db, anki):
    from database.proposal_test_ops import register_test_ops, unregister_test_ops
    register_test_ops()
    try:
        wimi = real_db.create_proposal('test.create_source', {'name': 'UWorld'})
        pid = _file(real_db, batch_id=wimi['batch_id'])['proposal_id']
        out = _ok(bridge.acceptRestOfBatch(wimi['batch_id']))
        assert out['applied'] == [wimi['proposal_id']]
        assert out['anki']['started'] == [pid]
        _settle(bridge)
        assert _row(real_db, pid)['status'] == 'applied'
    finally:
        unregister_test_ops()


# -- undo ----------------------------------------------------------------------

def test_undo_puts_back_what_the_change_did(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    _accept(bridge, pid)
    out = _ok(bridge.undoAssistantProposal(pid))
    assert out['queued'] == [pid]
    _settle(bridge)
    assert _row(real_db, pid)['status'] == 'undone'
    assert anki.cards[101]['queue'] == 2 and anki.cards[102]['queue'] == 2
    assert real_db.get_assistant_marks('anki_card', [101, 102]) == []


def test_undo_is_refused_after_the_student_changed_it_in_anki(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    _accept(bridge, pid)
    anki.cards[101]['queue'] = 2            # unsuspended by hand in Anki
    _ok(bridge.undoAssistantProposal(pid))
    _settle(bridge)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and row['error'] == CHANGED_SINCE_MESSAGE
    assert anki.cards[102]['queue'] == -1   # left as it is
    assert real_db.get_assistant_marks('anki_card', [101, 102]) == []


def test_undo_is_refused_in_another_anki_profile_and_names_both(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    _accept(bridge, pid)
    anki.profile = 'Exam prep'
    _ok(bridge.undoAssistantProposal(pid))
    _settle(bridge)
    row = _row(real_db, pid)
    assert row['status'] == 'applied'
    assert "'User 1'" in row['error'] and "'Exam prep'" in row['error']
    assert anki.cards[101]['queue'] == -1


def test_batch_undo_mixes_a_wimi_transaction_and_anki_jobs(bridge, real_db, anki):
    from database.proposal_test_ops import register_test_ops, unregister_test_ops
    register_test_ops()
    try:
        wimi = real_db.create_proposal('test.create_source', {'name': 'UWorld'})
        _ok(bridge.acceptProposals(json.dumps({'ids': [wimi['proposal_id']]})))
        pid = _file(real_db, batch_id=wimi['batch_id'])['proposal_id']
        _accept(bridge, pid)
        out = _ok(bridge.undoAssistantBatch(wimi['batch_id']))
        assert out['undone'] == [wimi['proposal_id']]
        assert out['anki']['started'] == [pid]
        assert out['message'] == ('Undid 1 change in WIMI. 1 Anki change is '
                                  'being undone.')
        _settle(bridge)
        assert _row(real_db, pid)['status'] == 'undone'
        assert anki.cards[101]['queue'] == 2
    finally:
        unregister_test_ops()


# -- a crash between start and finish ------------------------------------------------

def test_a_change_in_flight_at_a_crash_is_reconciled_on_the_next_open(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    real_db.begin_remote_apply(pid)              # started ...
    anki.cards[101]['queue'] = -1                # ... Anki made it ...
    anki.cards[102]['queue'] = -1                # ... and WIMI closed
    assert bridge.reconcile_assistant_anki_changes() == [pid]
    _settle(bridge)
    row = _row(real_db, pid)
    assert row['status'] == 'applied'
    assert {m['target_id'] for m in real_db.get_assistant_marks('anki_card', [101, 102])} \
        == {101, 102}
    _ok(bridge.undoAssistantProposal(pid))       # and it can be undone
    _settle(bridge)
    assert _row(real_db, pid)['status'] == 'undone'


def test_a_reconcile_with_anki_closed_fails_it_telling_the_student(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    real_db.begin_remote_apply(pid)
    anki.stop()
    bridge.reconcile_assistant_anki_changes()
    _settle(bridge)
    row = _row(real_db, pid)
    assert row['status'] == 'failed' and row['error'] == CRASH_MESSAGE


def test_the_reconcile_leaves_a_job_still_running_here_alone(bridge, real_db, anki):
    pid = _file(real_db)['proposal_id']
    anki.delays['getActiveProfile'] = 0.5
    _ok(bridge.acceptProposals(json.dumps({'ids': [pid]})))
    assert bridge.reconcile_assistant_anki_changes() == []
    _settle(bridge)
    assert _row(real_db, pid)['status'] == 'applied'


# -- the tool side: apply_now and propose_remote ------------------------------------

def test_apply_now_routes_an_anki_change_to_the_job_and_waits(bridge, real_db, anki):
    """#1117's direct path, on a window: the change is started, never
    passed to apply_direct, and the reply is its outcome."""
    from app.assistant.direct_changes import ProposalWaits, apply_now
    pid = _file(real_db)['proposal_id']
    out = apply_now(
        pid, on_gui=lambda work, timeout: work(bridge.user_db),
        waits=ProposalWaits(poll_s=0.01), owner='panel',
        open_dialog=lambda p: None, announce=lambda db, o: None,
        start_remote=lambda db, p: bridge.start_assistant_anki_apply(
            p, surface='direct', db=db),
        settle=bridge._anki_settle)
    assert out['status'] == 'applied'
    assert anki.cards[101]['queue'] == -1


def test_apply_now_says_when_it_is_still_waiting_for_anki(bridge, real_db, anki):
    from app.assistant.direct_changes import ProposalWaits, apply_now
    pid = _file(real_db)['proposal_id']
    anki.delays['multi'] = 1.0
    out = apply_now(
        pid, on_gui=lambda work, timeout: work(bridge.user_db),
        waits=ProposalWaits(poll_s=0.01), owner='panel',
        open_dialog=lambda p: None, announce=lambda db, o: None,
        start_remote=lambda db, p: bridge.start_assistant_anki_apply(
            p, surface='direct', db=db),
        settle=bridge._anki_settle, anki_wait_s=0.1)
    assert out == {'status': 'pending', 'result': None, 'marks': [], 'error': None,
                   'anki_waiting': True}
    _settle(bridge)
    assert _row(real_db, pid)['status'] == 'applied'


def _ctx(tmp_path, db, *, anki_hop=None):
    from mcp_tools.context import ServedProfile, ServerContext
    served = ServedProfile(db.user_id, db.username, db.db_path, None, 'test')
    return ServerContext(app_data_dir=tmp_path, profile_resolver=lambda: served,
                         transport='stdio', anki=anki_hop)


def test_propose_remote_files_what_it_read_from_anki(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    real_db.update_device_settings(assistant_anki_read_enabled=True,
                                   assistant_anki_change_enabled=True)
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'test.anki_suspend',
                                      {'card_ids': [101, 102]}))
    assert reply['status'] == 'pending', reply
    payload = json.loads(_row(real_db, reply['proposal_id'])['payload_json'])
    assert payload['observed'] == {'101': False, '102': False}
    assert payload['anki_profile'] == 'User 1'


def test_propose_remote_with_anki_closed_records_nothing(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    real_db.update_device_settings(assistant_anki_read_enabled=True,
                                   assistant_anki_change_enabled=True)
    anki.stop()
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'test.anki_suspend',
                                      {'card_ids': [101]}))
    assert reply['code'] == 'anki_closed'
    assert real_db.count_pending_proposals() == 0
    assert real_db.count_assistant_batches() == 0


def test_the_window_hop_reads_on_the_one_anki_worker(tmp_path, bridge, real_db, anki):
    """ServerContext.anki: the tool's read runs on the wimi-anki worker,
    and no finish (no database work) runs on the tool's thread."""
    import threading
    from mcp_tools.anki_access import run_anki
    seen = {}

    def work(client):
        seen['thread'] = threading.current_thread().name
        return client.are_suspended([101])
    assert run_anki(_ctx(tmp_path, real_db, anki_hop=bridge._assistant_anki_hop()),
                    work) == [False]
    assert seen['thread'].startswith('wimi-anki')


def test_a_chunk_that_fails_whole_after_another_went_through_is_named_not_raised():
    """Owner's Q13 chunking: what earlier requests made is kept, and every
    item not made says why; only a failing FIRST request raises."""
    from app.anki.client import AnkiConnectClient
    from app.anki.errors import AnkiError
    calls = []

    def transport(url, body, timeout, max_bytes):
        calls.append(body)
        if len(calls) > 1:
            raise AnkiError('unavailable', 'connection refused')
        n = len(json.loads(body)['params']['actions'])
        return json.dumps({'result': [{'result': True, 'error': None}] * n,
                           'error': None}).encode()

    client = AnkiConnectClient(8765, transport=transport)
    actions = [{'action': 'suspend', 'params': {'cards': [i]}} for i in range(250)]
    items = client.multi_items_chunked(actions)
    assert len(items) == 250 and len(calls) == 2
    assert all(i.ok for i in items[:100])
    assert not any(i.ok for i in items[100:])
    assert items[100].error == 'not made: connection refused'
    with pytest.raises(AnkiError):
        AnkiConnectClient(8765, transport=lambda *a: (_ for _ in ()).throw(
            AnkiError('unavailable', 'closed'))).multi_items_chunked(actions)


def test_the_settle_timer_is_not_a_page_job_kind():
    """No generic pass-through (#784 finding 6): the page cannot start an
    assistant job by name."""
    from app.bridge_domains.anki import JOB_KINDS
    assert not [k for k in JOB_KINDS if k.startswith('assistant_')]
    assert proposal_ops.get('test.anki_suspend').remote is not None
