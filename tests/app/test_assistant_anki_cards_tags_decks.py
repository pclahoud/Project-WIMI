"""The assistant's changes to Anki cards, tags and decks (#1203 Wave 3).

The operations of ``database.proposal_ops_anki``, end to end: filed through
``anki_access.propose_remote`` over stdio (so each change waits, as a stdio
change does, owner's Q9), then made by WIMI's own Anki worker when the page
accepts it (the bridge's ``assistant_apply`` job), and undone by its
``assistant_undo`` job. Against ``tests/_fake_ankiconnect.py`` only, never a
real Anki, with a ``user_db`` that raises when touched off this thread.

Pinned, per the plan's *Wave 3* tests: each op applied with marks and the
``WIMI::assistant`` tag, stale, undone, undo refused; the tag rule (a suspend
tags the card's note; a tag the student added is never removed; two changes
on one note undone in either order leave the tag until the second Undo; one
change's Undo never makes another stale); 51 cards ask first and 50 do not;
WIMI's own copy of the cards showing an assistant suspend; the verdict op's
undo.
"""
from __future__ import annotations

import json
import time

import pytest

from app.anki.assistant_changes import CHANGED_SINCE_MESSAGE
from app.bridge import DatabaseBridge
from database import proposal_ops
from database.proposal_ops_anki import ASSISTANT_TAG
from database.user_db import UserDatabase
from tests._fake_ankiconnect import FakeAnkiConnect
from tests.app.test_anki_bridge import ThreadGuardedDB

pytestmark = pytest.mark.unit

TPL = 'tag:Bank::{{qid}}'


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        fake.add_deck('Cardiology')
        one = fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                            note_id=1001, queue=2, type=2)
        two = fake.add_note({'Front': 'Afterload', 'Back': 'falls'}, deck='Cardiology',
                            note_id=1002, queue=2, type=2, tags=['mine'])
        fake.notes_by_name = {'one': one, 'two': two}
        yield fake


def _card(anki, which='one'):
    return anki.notes[anki.notes_by_name[which]]['cards'][0]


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


def _ctx(tmp_path, db):
    from mcp_tools.context import ServedProfile, ServerContext
    served = ServedProfile(db.user_id, db.username, db.db_path, None, 'test')
    return ServerContext(app_data_dir=tmp_path, profile_resolver=lambda: served,
                         transport='stdio')


def _file(tmp_path, db, op, payload):
    from mcp_tools.anki_access import propose_remote
    reply = json.loads(propose_remote(_ctx(tmp_path, db), op, payload))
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


def _accept(bridge, pid):
    out = _ok(bridge.acceptProposals(json.dumps({'ids': [pid]})))
    _settle(bridge)
    return out


def _undo(bridge, pid):
    _ok(bridge.undoAssistantProposal(pid))
    _settle(bridge)


def _row(db, pid):
    return dict(db.fetchone('SELECT * FROM assistant_proposals WHERE id = ?', (pid,)))


def _result(db, pid):
    return json.loads(_row(db, pid)['result_json'])


def _tags(anki, which):
    return anki.notes[anki.notes_by_name[which]]['tags']


# -- suspend, unsuspend, move ------------------------------------------------------------

def test_a_suspend_is_made_marked_and_tags_the_cards_note(tmp_path, bridge, real_db, anki):
    card = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert anki.cards[card]['queue'] == -1
    assert ASSISTANT_TAG in _tags(anki, 'one')
    assert _tags(anki, 'two') == ['mine']  # a note none of whose cards changed
    result = _result(real_db, pid)
    assert result['cards'] == [card]
    assert result['tagged'] == [1001] and result['tag_owned'] == [1001]
    assert [m['target_id'] for m in real_db.get_assistant_marks('anki_card', [card])] == [card]


def test_undo_of_a_suspend_unsuspends_and_takes_its_tag_off(tmp_path, bridge, real_db, anki):
    card = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    _accept(bridge, pid)
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert anki.cards[card]['queue'] == 2
    assert ASSISTANT_TAG not in _tags(anki, 'one')


def test_a_suspend_against_a_card_suspended_since_is_stale(tmp_path, bridge, real_db, anki):
    card = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    anki.cards[card]['queue'] = -1          # the student suspended it in Anki
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'stale'
    assert ASSISTANT_TAG not in _tags(anki, 'one')   # nothing written


def test_a_suspend_is_not_stale_because_the_card_was_moved_or_reviewed(tmp_path, bridge,
                                                                       real_db, anki):
    """The digest is of what the change changes (suspended or not), so a
    review or a deck move since does not stop it. Mutation check: digest the
    whole card state and this goes stale."""
    card = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    anki.cards[card]['deckName'] = 'Default'
    anki.cards[card]['reps'] = 9
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'


def test_undo_of_a_suspend_is_refused_after_the_student_unsuspended_it(tmp_path, bridge,
                                                                       real_db, anki):
    card = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    _accept(bridge, pid)
    anki.cards[card]['queue'] = 2
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and row['error'] == CHANGED_SINCE_MESSAGE
    assert ASSISTANT_TAG in _tags(anki, 'one')   # left as it is


def test_suspending_a_card_already_suspended_is_refused_as_nothing_to_do(tmp_path, real_db,
                                                                         anki):
    from mcp_tools.anki_access import propose_remote
    card = _card(anki)
    anki.cards[card]['queue'] = -1
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.suspend_cards',
                                      {'card_ids': [card]}))
    assert reply['code'] == 'proposal_refused'
    assert 'suspended already' in reply['error']
    assert real_db.count_pending_proposals() == 0


def test_a_card_anki_does_not_have_is_refused_by_name(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.suspend_cards',
                                      {'card_ids': [424242]}))
    assert reply['code'] == 'proposal_refused' and '424242' in reply['error']


def test_an_unsuspend_and_its_undo(tmp_path, bridge, real_db, anki):
    card = _card(anki, 'two')
    anki.cards[card]['queue'] = -1
    pid = _file(tmp_path, real_db, 'anki.unsuspend_cards', {'card_ids': [card]})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert anki.cards[card]['queue'] == 2
    assert ASSISTANT_TAG in _tags(anki, 'two')
    _undo(bridge, pid)
    assert anki.cards[card]['queue'] == -1
    assert _tags(anki, 'two') == ['mine']


def test_a_move_and_its_undo_put_each_card_back_in_its_own_deck(tmp_path, bridge, real_db,
                                                                anki):
    one, two = _card(anki), _card(anki, 'two')
    anki.cards[two]['deckName'] = 'Default'
    pid = _file(tmp_path, real_db, 'anki.move_cards',
                {'card_ids': [one, two], 'deck': 'Review::Heart'})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert anki.cards[one]['deckName'] == anki.cards[two]['deckName'] == 'Review::Heart'
    assert ASSISTANT_TAG in _tags(anki, 'one') and ASSISTANT_TAG in _tags(anki, 'two')
    _undo(bridge, pid)
    assert anki.cards[one]['deckName'] == 'Cardiology'
    assert anki.cards[two]['deckName'] == 'Default'
    assert ASSISTANT_TAG not in _tags(anki, 'one')


def test_a_part_made_suspend_names_the_card_anki_refused(tmp_path, bridge, real_db, anki):
    one, two = _card(anki), _card(anki, 'two')
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [one, two]})
    anki.fail_if = lambda action, params: (
        'card is busy' if action == 'suspend' and params.get('cards') == [two] else None)
    _accept(bridge, pid)
    result = _result(real_db, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert result['partial'] is True and result['cards'] == [one]
    assert result['failed'][0]['card_id'] == two
    assert result['tagged'] == [1001]   # only the note whose card was made


# -- the WIMI::assistant tag ------------------------------------------------------------

def test_a_tag_the_student_added_is_never_removed(tmp_path, bridge, real_db, anki):
    _tags(anki, 'one').append(ASSISTANT_TAG)   # the student's own, before any change
    card = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    _accept(bridge, pid)
    assert _result(real_db, pid)['tag_owned'] == []
    _undo(bridge, pid)
    assert ASSISTANT_TAG in _tags(anki, 'one')


@pytest.mark.parametrize('order', ['first_then_second', 'second_then_first'])
def test_two_changes_on_one_note_keep_the_tag_until_the_last_undo(tmp_path, bridge,
                                                                   real_db, anki, order):
    """Ownership is carried forward (Design 4): the second change finds the
    tag present but held by the first, so it owns it too, and either Undo
    leaves it while the other change still stands. Mutation check: drop
    ``owned_elsewhere`` from tag_notes_as_assistant and 'first_then_second'
    leaves the tag behind after both undos."""
    card = _card(anki)
    first = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    _accept(bridge, first)
    second = _file(tmp_path, real_db, 'anki.tag_notes',
                   {'note_ids': [1001], 'add': ['heart']})
    _accept(bridge, second)
    assert _result(real_db, second)['tag_owned'] == [1001]
    a, b = (first, second) if order == 'first_then_second' else (second, first)
    _undo(bridge, a)
    assert _row(real_db, a)['status'] == 'undone'
    assert ASSISTANT_TAG in _tags(anki, 'one')
    _undo(bridge, b)
    assert _row(real_db, b)['status'] == 'undone'   # never stale for the tag
    assert ASSISTANT_TAG not in _tags(anki, 'one')


def test_one_changes_undo_never_makes_another_stale(tmp_path, bridge, real_db, anki):
    """The tag bookkeeping is out of every digest: undoing the tag change
    (which takes WIMI's tag off) leaves the suspend undoable, and the other
    way round."""
    first = _file(tmp_path, real_db, 'anki.tag_notes', {'note_ids': [1001], 'add': ['x']})
    _accept(bridge, first)
    second = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [_card(anki)]})
    _accept(bridge, second)
    _undo(bridge, second)
    _undo(bridge, first)
    assert _row(real_db, second)['status'] == 'undone'
    assert _row(real_db, first)['status'] == 'undone'
    assert _tags(anki, 'one') == []


# -- tags -----------------------------------------------------------------------------------

def test_tags_are_added_and_removed_and_undo_puts_back_exactly_that(tmp_path, bridge,
                                                                   real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.tag_notes',
                {'note_ids': [1001, 1002], 'add': ['heart'], 'remove': ['mine']})
    _accept(bridge, pid)
    assert _tags(anki, 'one') == ['heart', ASSISTANT_TAG]
    assert _tags(anki, 'two') == ['heart', ASSISTANT_TAG]
    marks = real_db.get_assistant_marks('anki_note', [1001, 1002])
    assert {(m['target_id'], m['field']) for m in marks} == {(1001, 'tags'), (1002, 'tags')}
    _undo(bridge, pid)
    assert _tags(anki, 'one') == []
    assert _tags(anki, 'two') == ['mine']


def test_a_tag_change_is_stale_once_the_student_retagged_the_note(tmp_path, bridge,
                                                                  real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.tag_notes', {'note_ids': [1002], 'add': ['heart']})
    _tags(anki, 'two').append('theirs')
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'


def test_wimis_own_tag_is_not_the_assistants_to_add_or_remove(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    for payload in ({'note_ids': [1001], 'add': ['wimi::Assistant']},
                    {'note_ids': [1001], 'remove': ['WIMI::copied-from-bank']}):
        reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.tag_notes', payload))
        assert reply['code'] == 'proposal_refused', reply
        assert "WIMI's own tag" in reply['error']


# -- decks ---------------------------------------------------------------------------------

def test_a_new_deck_and_its_undo_while_it_is_empty(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.create_deck', {'deck': 'Renal'})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    deck_id = anki.decks['Renal']
    assert real_db.get_assistant_marks('anki_deck', [deck_id])
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert 'Renal' not in anki.decks


def test_a_new_deck_with_cards_put_in_it_since_is_not_deleted_by_undo(tmp_path, bridge,
                                                                      real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.create_deck', {'deck': 'Renal'})
    _accept(bridge, pid)
    anki.cards[_card(anki)]['deckName'] = 'Renal'
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and row['error'] == CHANGED_SINCE_MESSAGE
    assert 'Renal' in anki.decks


def test_a_deck_that_exists_is_not_created_again(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.create_deck',
                                      {'deck': 'cardiology'}))
    assert reply['code'] == 'proposal_refused' and 'already has' in reply['error']


def test_a_rename_and_its_undo(tmp_path, bridge, real_db, anki):
    anki.add_deck('Cardiology::Valves')
    pid = _file(tmp_path, real_db, 'anki.rename_deck',
                {'deck': 'Cardiology', 'new_name': 'Heart'})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert 'Heart::Valves' in anki.decks and 'Cardiology' not in anki.decks
    assert anki.cards[_card(anki)]['deckName'] == 'Heart'
    _undo(bridge, pid)
    assert 'Cardiology::Valves' in anki.decks and 'Heart' not in anki.decks


def test_a_rename_onto_a_name_taken_since_is_stale(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.rename_deck',
                {'deck': 'Cardiology', 'new_name': 'Heart'})
    anki.add_deck('Heart')
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'
    assert 'Cardiology' in anki.decks


def test_deleting_a_deck_always_asks_and_cannot_be_undone(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.delete_deck', {'deck': 'Cardiology'})
    assert real_db.proposal_asks_first(pid)
    card = real_db.pending_proposal_cards(['anki.delete_deck'])[0]
    assert card['irreversible'] is True
    assert card['warning'] == proposal_ops.IRREVERSIBLE_TEXT
    assert '2 cards' in card['sentence'] and 'review history' in card['sentence']
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert 'Cardiology' not in anki.decks and 1001 not in anki.notes
    with pytest.raises(Exception, match='cannot be undone'):
        real_db.remote_undo_plan(pid)


# -- asking first above 50 (owner's Q2) -------------------------------------------------------

@pytest.mark.parametrize('n,asks', [(50, False), (51, True)])
def test_more_than_fifty_cards_ask_first(tmp_path, real_db, anki, n, asks):
    ids = [900_000 + i for i in range(n)]
    for cid in ids:
        anki.add_card(cid, note_id=1001, queue=2)
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': ids})
    assert real_db.proposal_asks_first(pid) is asks


@pytest.mark.parametrize('n,asks', [(50, False), (51, True)])
def test_more_than_fifty_notes_ask_first(tmp_path, real_db, anki, n, asks):
    ids = [anki.add_note({'Front': str(i)}) for i in range(n)]
    pid = _file(tmp_path, real_db, 'anki.tag_notes', {'note_ids': ids, 'add': ['x']})
    assert real_db.proposal_asks_first(pid) is asks


# -- WIMI's own copy of the cards (the entry page's Anki panel) ---------------------------

def test_wimis_copy_shows_an_assistant_suspend(tmp_path, bridge, real_db, anki):
    exam = real_db.create_exam_context(exam_name='Step X')
    bank = real_db.create_question_source(source_name='Bank', exam_context='Step X')
    real_db.anki_add_template(exam.id, bank.id, TPL)
    session = real_db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                            total_incorrect=1, question_source_id=bank.id)
    entry = real_db.create_question_entry(session.id, 'A', 'B', question_id='7')
    real_db.update_device_settings(anki_integration_enabled=True)
    card = _card(anki)
    anki.searches['tag:Bank::7'] = [card]
    job = _ok(bridge.startAnkiJob('refresh_entry', json.dumps({'entry_id': entry.id})))
    end = time.monotonic() + 10
    while _ok(bridge.pollAnkiJob(job['job_id']))['state'] == 'running':
        assert time.monotonic() < end
        time.sleep(0.01)
    assert real_db.anki_get_entry_cache(entry.id)['cards'][0]['queue'] == 2
    pid = _file(tmp_path, real_db, 'anki.suspend_cards', {'card_ids': [card]})
    _accept(bridge, pid)
    assert real_db.anki_get_entry_cache(entry.id)['cards'][0]['queue'] == -1


# -- the verdict (a WIMI change, owner's Q14) -------------------------------------------------

def test_the_verdict_is_a_wimi_change_marked_and_undone(tmp_path, bridge, real_db, anki):
    exam = real_db.create_exam_context(exam_name='Step X')
    bank = real_db.create_question_source(source_name='Bank', exam_context='Step X')
    real_db.anki_add_template(exam.id, bank.id, TPL)
    session = real_db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                            total_incorrect=1, question_source_id=bank.id)
    entry = real_db.create_question_entry(session.id, 'A', 'B', question_id='7')
    real_db.update_device_settings(anki_integration_enabled=True)
    card = _card(anki)
    anki.searches['tag:Bank::7'] = [card]
    job = _ok(bridge.startAnkiJob('refresh_entry', json.dumps({'entry_id': entry.id})))
    while _ok(bridge.pollAnkiJob(job['job_id']))['state'] == 'running':
        time.sleep(0.01)
    made = real_db.create_proposal('anki.set_card_verdict',
                                   {'entry_id': entry.id, 'card_id': card,
                                    'verdict': 'not_for_entry'})
    pid = made['proposal_id']
    assert real_db.apply_direct(pid)['status'] == 'applied'
    assert real_db.anki_get_verdicts(entry.id) == {card: 'not_for_entry'}
    marks = real_db.get_assistant_marks('anki_verdict', [entry.id])
    assert [(m['field'], m['can_undo']) for m in marks] == [(str(card), True)]
    out = real_db.undo_assistant_proposal(pid)
    assert out['undone'] == [pid]
    assert real_db.anki_get_verdicts(entry.id) == {}
    with pytest.raises(Exception, match='not one of entry'):
        real_db.prepare_proposal('anki.set_card_verdict',
                                 {'entry_id': entry.id, 'card_id': 999, 'verdict': 'confirmed'})


# -- registration --------------------------------------------------------------------------

def test_every_anki_op_but_the_deck_delete_can_be_undone_and_only_it_always_asks():
    # #1203 Wave 5 registers more Anki operations from its own module
    # (tests/app/test_assistant_anki_options.py pins those); these are Wave 3's.
    from database.proposal_ops_anki import ANKI_OPERATIONS
    names = [op.name for op in ANKI_OPERATIONS]
    assert set(names) <= set(proposal_ops.names())
    assert sorted(names) == sorted([
        'anki.suspend_cards', 'anki.unsuspend_cards', 'anki.move_cards', 'anki.tag_notes',
        'anki.create_deck', 'anki.rename_deck', 'anki.delete_deck', 'anki.set_card_verdict'])
    for name in names:
        op = proposal_ops.get(name)
        assert proposal_ops.is_anki_op(op)
        if name == 'anki.set_card_verdict':
            assert op.remote is None and callable(op.inverse)
        elif name == 'anki.delete_deck':
            assert op.remote.inverse is None and op.asks_first is True
        else:
            assert callable(op.remote.inverse) and op.asks_first is not True


def test_no_anki_operation_sends_sync():
    """Owner's Q15: never sync."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for path in ('src/database/proposal_ops_anki.py', 'src/mcp_tools/propose_anki.py'):
        text = (root / path).read_text(encoding='utf-8')
        assert "'sync'" not in text and '"sync"' not in text
