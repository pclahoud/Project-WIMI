"""What the pages are given for an assistant's change in Anki (#1203 Wave 6).

The Assistant changes page and the entry page's bubble read three things the
earlier waves did not give them, pinned here at the bridge, against
``tests/_fake_ankiconnect.py`` only (never a real Anki) and with a
``user_db`` that raises when the Anki worker touches it:

* ``undoing`` on an applied Anki change's card while its Undo job runs, so
  the card shows the Undo under way instead of a second Undo button, and
  ``getAssistantChangeState``, which the bubble polls until the job answers;
* an Undo refused because Anki is not open leaves the change applied, the
  card in Anki as it was, and the job's sentence on the card;
* *Show in Anki* (owner's Q15): ``show_in_anki`` on a card that has
  something in Anki to show, and ``showAssistantChangeInAnki``, which opens
  Anki's browser (``guiBrowse``) at a search built from the row.

The scenarios drive the same paths through the page.
"""
from __future__ import annotations

import json
import time

import pytest

from app.anki.assistant_changes import UNDO_ANKI_CLOSED_MESSAGE
from app.bridge import DatabaseBridge
from database import proposal_ops
from database.user_db import UserDatabase
from tests._fake_ankiconnect import FakeAnkiConnect
from tests.app.test_anki_bridge import ThreadGuardedDB

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        fake.add_deck('Cardiology')
        fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                      note_id=1001, queue=2, type=2)
        yield fake


@pytest.fixture
def real_db(tmp_path, anki):
    db = UserDatabase(tmp_path / 'anki.db', user_id=1, username='anki_user')
    db.update_device_settings(ankiconnect_port=anki.port, assistant_anki_read_enabled=1,
                              assistant_anki_change_enabled=1)
    yield db
    db.close()


@pytest.fixture
def bridge(real_db):
    guarded = ThreadGuardedDB(real_db)
    b = DatabaseBridge(master_db=None, user_db=guarded)
    yield b
    b.teardownAnki()
    assert guarded.violations == [], f'worker touched the database: {guarded.violations}'


def _card_id(anki):
    return anki.notes[1001]['cards'][0]


def _file(tmp_path, db, op, payload):
    """Filed as a stdio server files it (owner's Q9): pending in WIMI."""
    from mcp_tools.anki_access import propose_remote
    from mcp_tools.context import ServedProfile, ServerContext
    served = ServedProfile(db.user_id, db.username, db.db_path, None, 'test')
    ctx = ServerContext(app_data_dir=tmp_path, profile_resolver=lambda: served,
                        transport='stdio')
    reply = json.loads(propose_remote(ctx, op, payload))
    assert reply.get('status') == 'pending', reply
    return reply['proposal_id']


def _ok(raw):
    payload = json.loads(raw)
    assert payload['success'], payload.get('error')
    return payload.get('data')


def _settle(bridge, deadline_s=10.0):
    jobs = bridge._anki_jobs()
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        jobs.collect_ready()
        if jobs.outstanding_durable() == 0:
            return
        time.sleep(0.01)
    raise AssertionError('an assistant Anki job never finished')


def _card(bridge, pid):
    data = _ok(bridge.getAssistantProposals())
    for batch in data['batches']:
        for proposal in batch['proposals']:
            if proposal['id'] == pid:
                return proposal
    raise AssertionError(f'no card for proposal {pid}')


def _applied_suspend(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [_card_id(anki)]})
    _ok(bridge.acceptProposals(json.dumps({'ids': [pid]})))
    _settle(bridge)
    assert _card(bridge, pid)['status'] == 'applied'
    return pid


# -- the card a stdio leftover draws -----------------------------------------------------

def test_a_stdio_anki_change_waits_with_accept_and_show_in_anki(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [_card_id(anki)]})
    card = _card(bridge, pid)
    assert card['status'] == 'pending' and card['remote'] == 'anki'
    assert card['in_flight'] is False and card['irreversible'] is False
    assert card['show_in_anki'] is True
    assert 'undoing' not in card  # only an applied change is undone


def test_an_accepted_change_is_shown_in_flight_until_anki_answers(tmp_path, bridge, real_db,
                                                                  anki):
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [_card_id(anki)]})
    anki.delays['multi'] = 0.6  # Anki is slow to make it
    _ok(bridge.acceptProposals(json.dumps({'ids': [pid]})))
    card = _card(bridge, pid)
    assert card['status'] == 'pending' and card['in_flight'] is True
    _settle(bridge)
    card = _card(bridge, pid)
    assert card['status'] == 'applied' and card['in_flight'] is False


def test_an_accept_with_anki_closed_stays_pending_and_says_so(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [_card_id(anki)]})
    anki.stop()
    _ok(bridge.acceptProposals(json.dumps({'ids': [pid]})))
    _settle(bridge)
    card = _card(bridge, pid)
    assert card['status'] == 'pending' and card['in_flight'] is False
    assert 'Anki was not open' in card['error']


# -- Undo as a job ------------------------------------------------------------------------

def test_an_undo_under_way_is_shown_until_its_job_answers(tmp_path, bridge, real_db, anki):
    pid = _applied_suspend(tmp_path, bridge, real_db, anki)
    anki.delays['cardsInfo'] = 0.6  # the Undo's read-back is slow
    reply = _ok(bridge.undoAssistantProposal(pid))
    assert reply['queued'] == [pid]
    assert _card(bridge, pid)['undoing'] is True
    state = _ok(bridge.getAssistantChangeState(pid))
    assert state == {'id': pid, 'status': 'applied', 'error': None, 'remote': 'anki',
                     'in_flight': False, 'undoing': True}
    _settle(bridge)
    state = _ok(bridge.getAssistantChangeState(pid))
    assert state['status'] == 'undone' and state['undoing'] is False
    assert anki.cards[_card_id(anki)]['queue'] == 2


def test_an_undo_with_anki_closed_says_so_and_leaves_the_change(tmp_path, bridge, real_db,
                                                                anki):
    pid = _applied_suspend(tmp_path, bridge, real_db, anki)
    cid = _card_id(anki)
    assert anki.cards[cid]['queue'] == -1
    anki.stop()
    _ok(bridge.undoAssistantProposal(pid))
    _settle(bridge)
    card = _card(bridge, pid)
    assert card['status'] == 'applied'
    assert card['undoing'] is False
    assert card['error'] == UNDO_ANKI_CLOSED_MESSAGE
    assert card['can_undo'] is None  # Undo is still offered, and checks again
    assert anki.cards[cid]['queue'] == -1  # nothing in Anki was touched
    # The mark stays: the change is still the assistant's.
    assert [m['target_id'] for m in real_db.get_assistant_marks('anki_card', [cid])] == [cid]
    state = _ok(bridge.getAssistantChangeState(pid))
    assert state['status'] == 'applied' and state['error'] == UNDO_ANKI_CLOSED_MESSAGE


def test_the_state_of_a_change_that_does_not_exist_is_a_sentence(bridge):
    refused = json.loads(bridge.getAssistantChangeState(999_999))
    assert refused['success'] is False and '999999' in refused['error']


# -- an irreversible change -----------------------------------------------------------------

def test_an_irreversible_change_carries_the_warning_and_never_undoing(tmp_path, bridge,
                                                                     real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.delete_deck', {'deck': 'Cardiology'})
    card = _card(bridge, pid)
    assert card['irreversible'] is True
    assert card['warning'] == proposal_ops.IRREVERSIBLE_TEXT
    assert card['show_in_anki'] is True  # the deck is still there to look at
    _ok(bridge.acceptProposals(json.dumps({'ids': [pid], 'surface': 'asked'})))
    _settle(bridge)
    card = _card(bridge, pid)
    assert card['status'] == 'applied'
    assert card['can_undo'] is False and card['undoing'] is False
    assert card['show_in_anki'] is False  # the deck is gone
    refused = json.loads(bridge.undoAssistantProposal(pid))
    assert refused['success'] is False and 'cannot be undone' in refused['error']


# -- Show in Anki -----------------------------------------------------------------------------

def _run_show(bridge, pid, deadline_s=10.0):
    started = _ok(bridge.showAssistantChangeInAnki(pid))
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        report = _ok(bridge.pollAnkiJob(started['job_id']))
        if report['state'] in ('done', 'failed'):
            return report
        time.sleep(0.01)
    raise AssertionError('Show in Anki never answered')


def test_show_in_anki_opens_the_browser_at_the_cards_it_changed(tmp_path, bridge, real_db,
                                                                anki):
    pid = _applied_suspend(tmp_path, bridge, real_db, anki)
    cid = _card_id(anki)
    anki.requests.clear()
    report = _run_show(bridge, pid)
    assert report['state'] == 'done', report
    assert report['result']['query'] == f'cid:{cid}'
    sent = [r for r in anki.requests if r.get('action') == 'guiBrowse']
    assert [r['params']['query'] for r in sent] == [f'cid:{cid}']
    assert anki.actions() == ['guiBrowse'], 'showing changes nothing and never syncs'


def test_show_in_anki_with_anki_closed_fails_as_unavailable(tmp_path, bridge, real_db, anki):
    pid = _applied_suspend(tmp_path, bridge, real_db, anki)
    anki.stop()
    report = _run_show(bridge, pid)
    assert report['state'] == 'failed'
    assert report['error']['kind'] == 'unavailable'
    assert _card(bridge, pid)['status'] == 'applied'  # nothing recorded


def test_show_in_anki_refuses_a_change_with_nothing_left_to_show(tmp_path, bridge, real_db,
                                                                 anki):
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [_card_id(anki)]})
    _ok(bridge.rejectProposal(json.dumps({'id': pid})))
    refused = json.loads(bridge.showAssistantChangeInAnki(pid))
    assert refused['success'] is False
    assert 'nothing in Anki to show' in refused['error']
    assert 'guiBrowse' not in anki.actions()


def test_show_in_anki_needs_no_anki_switch_of_the_entry_page(tmp_path, bridge, real_db, anki):
    """Showing is the student's own press on WIMI's record; the entry page's
    ``anki_integration_enabled`` gates no assistant Anki path (owner's Q8)."""
    pid = _applied_suspend(tmp_path, bridge, real_db, anki)
    real_db.update_device_settings(anki_integration_enabled=0)
    assert _run_show(bridge, pid)['state'] == 'done'
