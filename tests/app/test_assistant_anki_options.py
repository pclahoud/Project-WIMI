"""The assistant's changes to deck options, scheduling and note types in Anki
(#1203 Wave 5).

The operations of ``database.proposal_ops_anki_options``, end to end: filed
through ``anki_access.propose_remote`` over stdio (so each one waits, as a
stdio change does), made by WIMI's own Anki worker when the page accepts it
(the bridge's ``assistant_apply`` job), and undone by its ``assistant_undo``
job. Against ``tests/_fake_ankiconnect.py`` only, never a real Anki, with a
``user_db`` that raises when touched off this thread.

Pinned, per the plan's *Wave 5* tests: a preset shared by three decks asks
first, names them and defaults to "this deck only"; the clone route and its
undo; an FSRS parameter change and its undo; a reschedule asking first with
no undo; each scheduling change asking first (and refused in a run, in
``test_mcp_anki_options.py``); the set-ease card saying it does nothing
under FSRS; each note-type change's undo; a note-type delete with notes
naming the count, done through API v1; a note type created at once and
undoable with v1, asking first without.
"""
from __future__ import annotations

import json
import time

import pytest

from app.anki.assistant_changes import CHANGED_SINCE_MESSAGE
from app.bridge import DatabaseBridge
from database import proposal_ops
from database.proposal_ops_anki import ASSISTANT_TAG
from database.proposal_ops_anki_options import (
    ANKI_OPTION_OPERATIONS, SETS_EASE_NOTE, THIS_DECK, note_type_search)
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
        shared = fake.add_preset('Shared', fsrsWeights=[0.4, 1.2, 3.1],
                                 desiredRetention=0.9)
        for deck in ('Cardiology', 'Renal', 'Neuro'):
            fake.add_deck(deck, preset_id=shared)
        fake.add_deck('Solo', preset_id=fake.add_preset('Own'))
        fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                      note_id=1001, queue=2, type=2, interval=12, due=40, reps=5,
                      factor=2500)
        fake.add_note({'Front': 'Afterload', 'Back': 'falls'}, deck='Cardiology',
                      note_id=1002, queue=0, type=0, tags=['mine'])
        fake.shared_preset = shared
        _index_notes(fake)
        yield fake


def _index_notes(fake):
    """The fake answers a note search only from ``note_searches``: the note
    types' searches, as Anki would answer them."""
    for name in fake.models:
        fake.note_searches[note_type_search(name)] = [
            n for n, note in fake.notes.items() if note['modelName'] == name]


def _card(anki, note=1001):
    return anki.notes[note]['cards'][0]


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


def _propose(tmp_path, db, op, payload):
    from mcp_tools.anki_access import propose_remote
    return json.loads(propose_remote(_ctx(tmp_path, db), op, payload))


def _file(tmp_path, db, op, payload):
    reply = _propose(tmp_path, db, op, payload)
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


def _accept(bridge, pid, edits=None):
    params = {'ids': [pid]}
    if edits:
        params['edits'] = {str(pid): edits}
    out = _ok(bridge.acceptProposals(json.dumps(params)))
    _settle(bridge)
    return out


def _undo(bridge, pid):
    _ok(bridge.undoAssistantProposal(pid))
    _settle(bridge)


def _row(db, pid):
    return dict(db.fetchone('SELECT * FROM assistant_proposals WHERE id = ?', (pid,)))


def _result(db, pid):
    return json.loads(_row(db, pid)['result_json'])


def _card_of(db, op):
    return db.pending_proposal_cards([op])[0]


def _preset(anki, deck):
    return anki.presets[anki.deck_presets[deck]]


# -- deck options: one deck's own preset ------------------------------------------------

def test_steps_on_a_preset_no_other_deck_uses_are_made_at_once_and_undone(tmp_path, bridge,
                                                                          real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Solo', 'changes': {'new': {'delays': [1.0, 10.0, 60.0]},
                                             'lapse.delays': [5.0]}})
    assert real_db.proposal_asks_first(pid) is False
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    preset = _preset(anki, 'Solo')
    assert preset['new']['delays'] == [1.0, 10.0, 60.0]
    assert preset['lapse']['delays'] == [5.0]
    assert preset['new']['perDay'] == 20       # the rest of the preset untouched
    marks = real_db.get_assistant_marks('anki_preset', [preset['id']])
    assert sorted(m['field'] for m in marks) == ['lapse.delays', 'new.delays']
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert preset['new']['delays'] == [1.0, 10.0] and preset['lapse']['delays'] == [10.0]


def test_a_preset_is_written_whole_with_the_changed_keys_set(tmp_path, bridge, real_db, anki):
    """The add-on may replace a saved preset rather than merge it, so WIMI
    sends the whole preset. Mutation check: send only the changed keys and
    the saved config lacks ``rev``."""
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Solo', 'changes': {'new.perDay': 30}})
    _accept(bridge, pid)
    saved = [r for r in anki.requests if r.get('action') == 'saveDeckConfig'][-1]
    config = saved['params']['config']
    assert config['new']['perDay'] == 30
    assert config['rev']['perDay'] == 200 and config['lapse']['delays'] == [10.0]


def test_undo_of_an_option_changed_in_anki_since_is_refused(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Solo', 'changes': {'new.perDay': 30}})
    _accept(bridge, pid)
    _preset(anki, 'Solo')['new']['perDay'] = 45      # the student, in Anki
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and row['error'] == CHANGED_SINCE_MESSAGE
    assert _preset(anki, 'Solo')['new']['perDay'] == 45


def test_another_option_changed_since_does_not_make_the_change_stale(tmp_path, bridge,
                                                                     real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Solo', 'changes': {'new.perDay': 30}})
    _preset(anki, 'Solo')['rev']['perDay'] = 150
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'


def test_the_same_option_changed_since_makes_it_stale(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Solo', 'changes': {'new.perDay': 30}})
    _preset(anki, 'Solo')['new']['perDay'] = 25
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'
    assert _preset(anki, 'Solo')['new']['perDay'] == 25


@pytest.mark.parametrize('changes,words', [
    ({'new.bogus': 3}, 'have no new.bogus'),
    ({'new.perDay': 'twenty'}, 'a number in Anki'),
    ({'new.delays': ['one']}, 'holds only numbers'),
    ({'id': 4}, "Anki's own bookkeeping"),
    ({'new.perDay': 20}, 'hold these values already'),
])
def test_an_option_change_wimi_cannot_make_is_refused(tmp_path, real_db, anki, changes,
                                                     words):
    reply = _propose(tmp_path, real_db, 'anki.set_deck_options',
                     {'deck': 'Solo', 'changes': changes})
    assert reply['code'] == 'proposal_refused', reply
    assert words in reply['error']
    assert real_db.count_pending_proposals() == 0


# -- deck options: a preset other decks share (Q2, Q4) ------------------------------------

def test_a_preset_shared_by_three_decks_asks_first_names_them_and_defaults_to_this_deck(
        tmp_path, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Cardiology', 'changes': {'new.delays': [2.0]}})
    assert real_db.proposal_asks_first(pid) is True
    card = _card_of(real_db, 'anki.set_deck_options')
    assert 'shared with 2 other decks in Neuro and Renal' in card['sentence']
    scope = next(f for f in card['fields'] if f['key'] == 'scope')
    assert scope['editable'] is True and scope['kind'] == 'choice'
    assert scope['value'] == THIS_DECK
    assert [o['value'] for o in scope['options']] == ['this_deck', 'every_deck']
    using = next(f for f in card['fields'] if f['key'] == 'decks_using_it')
    assert using['value'] == 'Cardiology, Neuro, Renal'
    assert card['irreversible'] is False


def test_this_deck_only_clones_the_preset_and_undo_puts_it_back(tmp_path, bridge, real_db,
                                                                anki):
    shared = anki.shared_preset
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Cardiology', 'changes': {'new.delays': [2.0]}})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    clone = anki.deck_presets['Cardiology']
    assert clone != shared
    assert anki.presets[clone]['new']['delays'] == [2.0]
    assert anki.presets[shared]['new']['delays'] == [1.0, 10.0]   # the others untouched
    assert anki.deck_presets['Renal'] == shared == anki.deck_presets['Neuro']
    result = _result(real_db, pid)
    assert result['cloned_from'] == shared and result['preset_id'] == clone
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert anki.deck_presets['Cardiology'] == shared
    assert clone not in anki.presets


def test_the_clone_is_kept_by_undo_while_another_deck_uses_it(tmp_path, bridge, real_db,
                                                              anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Cardiology', 'changes': {'new.delays': [2.0]}})
    _accept(bridge, pid)
    clone = anki.deck_presets['Cardiology']
    anki.deck_presets['Solo'] = clone        # the student, in Anki
    _undo(bridge, pid)
    assert anki.deck_presets['Cardiology'] == anki.shared_preset
    assert clone in anki.presets


def test_every_deck_changes_the_shared_preset_and_undo_restores_it(tmp_path, bridge,
                                                                   real_db, anki):
    shared = anki.shared_preset
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Cardiology', 'changes': {'new.delays': [2.0]}})
    _accept(bridge, pid, edits={'scope': 'every_deck'})
    assert _row(real_db, pid)['status'] == 'applied'
    assert anki.deck_presets['Cardiology'] == shared
    assert anki.presets[shared]['new']['delays'] == [2.0]
    _undo(bridge, pid)
    assert anki.presets[shared]['new']['delays'] == [1.0, 10.0]


def test_an_fsrs_parameter_change_and_its_undo(tmp_path, bridge, real_db, anki):
    shared = anki.shared_preset
    weights = [0.5, 1.1, 2.9]
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Renal', 'changes': {'fsrsWeights': weights,
                                              'desiredRetention': 0.85},
                 'scope': 'every_deck'})
    _accept(bridge, pid)
    assert anki.presets[shared]['fsrsWeights'] == weights
    assert anki.presets[shared]['desiredRetention'] == 0.85
    _undo(bridge, pid)
    assert anki.presets[shared]['fsrsWeights'] == [0.4, 1.2, 3.1]
    assert anki.presets[shared]['desiredRetention'] == 0.9


def test_a_deck_starting_to_share_since_makes_the_change_stale(tmp_path, bridge, real_db,
                                                               anki):
    pid = _file(tmp_path, real_db, 'anki.set_deck_options',
                {'deck': 'Solo', 'changes': {'new.perDay': 30}})
    anki.add_deck('Extra', preset_id=anki.deck_presets['Solo'])
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'


# -- rescheduling every card (Q3, Q1; API v1, #1203 comment 16652) -------------------------

_RESCHEDULE = 'anki.set_deck_options_rescheduling'


def test_rescheduling_goes_through_api_v1_in_one_update(tmp_path, bridge, real_db, anki):
    """Owner, #1203 comment 16652: ``deckPresets.update`` with the settings
    and ``rescheduleFsrs: true`` in one call. Mutation checks: drop the flag
    and ``reschedules`` stays empty; save through ``saveDeckConfig`` and the
    legacy request appears."""
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied', _row(real_db, pid)['error']
    preset = _preset(anki, 'Solo')
    assert anki.reschedules == [{'preset_id': preset['id'],
                                 'settings': {'desiredRetention': 0.8}}]
    update = [r for r in anki.v1_requests if r.get('method') == 'deckPresets.update']
    assert len(update) == 1
    assert update[0]['params'] == {'preset': {'id': str(preset['id'])},
                                   'settings': {'desiredRetention': 0.8},
                                   'rescheduleFsrs': True}
    assert preset['desiredRetention'] == 0.8
    assert not [r for r in anki.requests if r.get('action') == 'saveDeckConfig']
    assert _result(real_db, pid)['rescheduled'] is True


def test_rescheduling_waits_for_the_operation(tmp_path, bridge, real_db, anki):
    anki.operation_polls_running = 2
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.85}})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    polls = [r for r in anki.v1_requests if r.get('method') == 'operations.get']
    assert len(polls) == 3


def test_rescheduling_still_asks_first_and_cannot_be_undone(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    assert real_db.proposal_asks_first(pid) is True
    card = _card_of(real_db, _RESCHEDULE)
    assert card['irreversible'] is True
    assert card['warning'] == proposal_ops.IRREVERSIBLE_TEXT
    assert 'reschedules every card' in card['sentence']
    assert proposal_ops.get(_RESCHEDULE).remote.inverse is None
    _accept(bridge, pid)
    with pytest.raises(Exception, match='cannot be undone'):
        real_db.remote_undo_plan(pid)


def test_no_reschedule_key_is_ever_written(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    _accept(bridge, pid)
    assert 'reschedule' not in _preset(anki, 'Solo')
    sent = json.dumps(anki.requests) + json.dumps(anki.v1_requests)
    assert '"reschedule"' not in sent


def test_a_legacy_add_on_is_refused_with_the_sentence(tmp_path, real_db, anki):
    from database.proposal_ops_anki_options import RESCHEDULE_TOO_OLD_MESSAGE
    anki.v1 = False
    reply = _propose(tmp_path, real_db, _RESCHEDULE,
                     {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    assert reply['code'] == 'proposal_refused'
    assert RESCHEDULE_TOO_OLD_MESSAGE in reply['error']
    assert '26.10.11' in reply['error']
    assert _preset(anki, 'Solo')['desiredRetention'] == 0.9


def test_an_add_on_not_listing_the_update_is_refused(tmp_path, real_db, anki):
    anki.missing_actions.add('deckPresets.update')
    reply = _propose(tmp_path, real_db, _RESCHEDULE,
                     {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    assert reply['code'] == 'proposal_refused'
    assert 'deckPresets.update' in reply['error']


def test_fsrs_off_is_refused_at_filing(tmp_path, real_db, anki):
    from database.proposal_ops_anki_options import FSRS_OFF_MESSAGE
    anki.fsrs = False
    reply = _propose(tmp_path, real_db, _RESCHEDULE,
                     {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    assert reply['code'] == 'proposal_refused'
    assert FSRS_OFF_MESSAGE in reply['error']
    assert anki.reschedules == []


def test_fsrs_turned_off_before_the_accept_is_refused_at_apply(tmp_path, bridge, real_db,
                                                               anki):
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    anki.fsrs = False
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] in ('failed', 'stale')
    assert anki.reschedules == []
    assert not [r for r in anki.v1_requests if r.get('method') == 'deckPresets.update']
    assert _preset(anki, 'Solo')['desiredRetention'] == 0.9


def test_a_legacy_add_on_at_apply_sends_nothing(tmp_path, bridge, real_db, anki):
    from database.proposal_ops_anki_options import RESCHEDULE_TOO_OLD_MESSAGE
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    anki.v1 = False
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'failed'
    assert RESCHEDULE_TOO_OLD_MESSAGE in row['error']
    assert 'Check it in Anki' not in row['error']
    assert _preset(anki, 'Solo')['desiredRetention'] == 0.9


def test_unsupported_capability_is_refused_with_the_sentence(tmp_path, bridge, real_db,
                                                             anki):
    from app.anki.client import FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE
    anki.fsrs_reschedule = False
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Solo', 'changes': {'desiredRetention': 0.8}})
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'failed'
    assert FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE in row['error']
    assert anki.reschedules == []
    assert _preset(anki, 'Solo')['desiredRetention'] == 0.9


def test_unsupported_capability_on_a_shared_preset_leaves_the_deck_as_it_was(
        tmp_path, bridge, real_db, anki):
    anki.fsrs_reschedule = False
    presets_before = set(anki.presets)
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Renal', 'changes': {'desiredRetention': 0.8}, 'scope': THIS_DECK})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'failed'
    assert anki.deck_presets['Renal'] == anki.shared_preset
    assert set(anki.presets) == presets_before


def test_a_shared_preset_rescheduled_for_one_deck_gets_its_own_copy(tmp_path, bridge,
                                                                     real_db, anki):
    pid = _file(tmp_path, real_db, _RESCHEDULE,
                {'deck': 'Renal', 'changes': {'desiredRetention': 0.8}})
    card = _card_of(real_db, _RESCHEDULE)
    assert card['irreversible'] is True
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    own = anki.deck_presets['Renal']
    assert own != anki.shared_preset
    assert anki.reschedules == [{'preset_id': own, 'settings': {'desiredRetention': 0.8}}]
    assert anki.presets[anki.shared_preset]['desiredRetention'] == 0.9


def test_a_change_that_cannot_reschedule_anything_is_refused(tmp_path, real_db, anki):
    """Anki reschedules only when retention, FSRS parameters or easy days
    move in the update (``rslib`` ``update.rs``)."""
    reply = _propose(tmp_path, real_db, _RESCHEDULE,
                     {'deck': 'Solo', 'changes': {'newPerDay': 30}})
    assert reply['code'] == 'proposal_refused'
    assert 'reschedule nothing' in reply['error']


def test_a_version_six_name_is_refused_in_a_reschedule(tmp_path, real_db, anki):
    reply = _propose(tmp_path, real_db, _RESCHEDULE,
                     {'deck': 'Solo', 'changes': {'new.delays': [1.0], 'desiredRetention': 0.8}})
    assert reply['code'] == 'proposal_refused'
    assert 'API v1' in reply['error']


def test_the_plain_option_change_refuses_the_reschedule_key(tmp_path, real_db, anki):
    reply = _propose(tmp_path, real_db, 'anki.set_deck_options',
                     {'deck': 'Solo', 'changes': {'reschedule': True}})
    assert reply['code'] == 'proposal_refused'
    assert 'not a deck option Anki reads' in reply['error']
    assert 'reschedule' not in _preset(anki, 'Solo')


# -- scheduling (Q5) ------------------------------------------------------------------------

SCHEDULING = [
    ('anki.forget_cards', {}, 'to new'),
    ('anki.set_due_date', {'days': '3-7'}, 'between 3 and 7 days from today'),
    ('anki.relearn_cards', {}, 'relearning'),
    ('anki.set_ease_factors', {'ease': 2100}, '210%'),
]


@pytest.mark.parametrize('op,extra,words', SCHEDULING)
def test_each_scheduling_change_asks_first_cannot_be_undone_and_tags_the_note(
        tmp_path, bridge, real_db, anki, op, extra, words):
    card_id = _card(anki)
    pid = _file(tmp_path, real_db, op, {'card_ids': [card_id], **extra})
    assert real_db.proposal_asks_first(pid) is True
    card = _card_of(real_db, op)
    assert card['irreversible'] is True and card['warning'] == proposal_ops.IRREVERSIBLE_TEXT
    assert words in card['sentence']
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied', _row(real_db, pid)['error']
    assert ASSISTANT_TAG in anki.notes[1001]['tags']
    assert anki.notes[1002]['tags'] == ['mine']
    result = _result(real_db, pid)
    assert result['cards'] == [card_id] and result['tag_owned'] == [1001]
    with pytest.raises(Exception, match='cannot be undone'):
        real_db.remote_undo_plan(pid)


def test_each_scheduling_change_does_what_it_says(tmp_path, bridge, real_db, anki):
    card_id = _card(anki)
    for op, extra in (('anki.set_ease_factors', {'ease': 2100}),
                      ('anki.set_due_date', {'days': '4'}),
                      ('anki.relearn_cards', {}),
                      ('anki.forget_cards', {})):
        pid = _file(tmp_path, real_db, op, {'card_ids': [card_id], **extra})
        _accept(bridge, pid)
        assert _row(real_db, pid)['status'] == 'applied', (op, _row(real_db, pid)['error'])
        card = anki.cards[card_id]
        if op == 'anki.set_ease_factors':
            assert card['factor'] == 2100
        elif op == 'anki.set_due_date':
            assert card['due'] == anki.today + 4
        elif op == 'anki.relearn_cards':
            assert card['type'] == 3 and anki.reviews[card_id]
        else:
            assert card['type'] == 0 and card['reps'] == 0


def test_the_set_ease_card_says_it_does_nothing_under_fsrs(tmp_path, real_db, anki):
    _file(tmp_path, real_db, 'anki.set_ease_factors', {'card_ids': [_card(anki)],
                                                       'ease': 2100})
    card = _card_of(real_db, 'anki.set_ease_factors')
    assert SETS_EASE_NOTE in card['sentence']
    assert 'not FSRS difficulty' in SETS_EASE_NOTE


def test_a_card_reviewed_since_makes_a_scheduling_change_stale(tmp_path, bridge, real_db,
                                                               anki):
    card_id = _card(anki)
    pid = _file(tmp_path, real_db, 'anki.forget_cards', {'card_ids': [card_id]})
    anki.cards[card_id]['reps'] = 6
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'
    assert anki.cards[card_id]['type'] == 2


@pytest.mark.parametrize('op,payload,words', [
    ('anki.relearn_cards', {}, 'not in review'),
    ('anki.set_due_date', {'days': 'soon'}, "Set due date does"),
    ('anki.set_due_date', {'days': '9-3'}, 'is not a range'),
    ('anki.set_ease_factors', {'ease': 900}, "Anki's floor"),
])
def test_a_scheduling_change_anki_would_refuse_is_refused_first(tmp_path, real_db, anki,
                                                                 op, payload, words):
    reply = _propose(tmp_path, real_db, op, {'card_ids': [_card(anki, 1002)], **payload})
    assert reply['code'] == 'proposal_refused', reply
    assert words in reply['error']


# -- note types (Q6) ---------------------------------------------------------------------------

EDITS = [
    ({'edit': 'add_field', 'field': 'Extra'},
     lambda m: 'Extra' in m['fields'], lambda m: m['fields'] == ['Front', 'Back']),
    ({'edit': 'rename_field', 'field': 'Back', 'new_name': 'Answer'},
     lambda m: m['fields'] == ['Front', 'Answer'], lambda m: m['fields'] == ['Front', 'Back']),
    ({'edit': 'reposition_field', 'field': 'Back', 'index': 0},
     lambda m: m['fields'] == ['Back', 'Front'], lambda m: m['fields'] == ['Front', 'Back']),
    ({'edit': 'field_description', 'field': 'Front', 'description': 'The question'},
     lambda m: m['descriptions'][0] == 'The question', lambda m: m['descriptions'][0] == ''),
    ({'edit': 'field_font', 'field': 'Front', 'font': 'Georgia'},
     lambda m: m['fonts'][0] == 'Georgia', lambda m: m['fonts'][0] == 'Arial'),
    ({'edit': 'field_font_size', 'field': 'Front', 'size': 28},
     lambda m: m['sizes'][0] == 28, lambda m: m['sizes'][0] == 20),
    ({'edit': 'set_templates', 'templates': {'Card 1': {'Front': '<b>{{Front}}</b>'}}},
     lambda m: m['templates'][0][1]['Front'] == '<b>{{Front}}</b>',
     lambda m: m['templates'][0][1]['Front'] == '{{Front}}'),
    ({'edit': 'set_styling', 'css': '.card { color: red; }'},
     lambda m: m['css'] == '.card { color: red; }',
     lambda m: m['css'] == '.card { font-family: arial; }'),
    ({'edit': 'add_template', 'template': 'Reverse', 'front': '{{Back}}',
      'back': '{{Front}}'},
     lambda m: [t[0] for t in m['templates']] == ['Card 1', 'Reverse'],
     lambda m: [t[0] for t in m['templates']] == ['Card 1']),
    ({'edit': 'find_replace', 'find': 'arial', 'replace': 'serif'},
     lambda m: 'serif' in m['css'], lambda m: 'arial' in m['css']),
]


@pytest.mark.parametrize('edit,made,undone', EDITS, ids=[e[0]['edit'] for e in EDITS])
def test_each_note_type_edit_is_made_at_once_and_undone(tmp_path, bridge, real_db, anki,
                                                        edit, made, undone):
    pid = _file(tmp_path, real_db, 'anki.edit_note_type', {'note_type': 'Basic', **edit})
    assert real_db.proposal_asks_first(pid) is False
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied', _row(real_db, pid)['error']
    model = anki.models['Basic']
    assert made(model)
    assert real_db.get_assistant_marks('anki_model', [model['id']])
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone', _row(real_db, pid)['error']
    assert undone(anki.models['Basic'])


def test_template_edits_are_reorders_and_renames_too(tmp_path, bridge, real_db, anki):
    anki.models['Basic']['templates'].append(['Card 2', {'Front': '{{Back}}',
                                                         'Back': '{{Front}}'}])
    for edit, after in (({'edit': 'rename_template', 'template': 'Card 2',
                          'new_name': 'Reverse'}, ['Card 1', 'Reverse']),
                        ({'edit': 'reposition_template', 'template': 'Card 1', 'index': 1},
                         ['Card 2', 'Card 1'])):
        pid = _file(tmp_path, real_db, 'anki.edit_note_type', {'note_type': 'Basic', **edit})
        _accept(bridge, pid)
        assert [t[0] for t in anki.models['Basic']['templates']] == after
        _undo(bridge, pid)
        assert [t[0] for t in anki.models['Basic']['templates']] == ['Card 1', 'Card 2']


def test_an_added_field_with_text_in_it_since_is_not_removed_by_undo(tmp_path, bridge,
                                                                     real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.edit_note_type',
                {'note_type': 'Basic', 'edit': 'add_field', 'field': 'Extra'})
    _accept(bridge, pid)
    anki.notes[1001]['fields']['Extra']['value'] = 'my own words'
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and 'has text in the field Extra' in row['error']
    assert 'Extra' in anki.models['Basic']['fields']


def test_an_added_template_whose_card_was_reviewed_is_not_removed_by_undo(tmp_path, bridge,
                                                                          real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.edit_note_type',
                {'note_type': 'Basic', 'edit': 'add_template', 'template': 'Reverse',
                 'front': '{{Back}}', 'back': '{{Front}}'})
    _accept(bridge, pid)
    new = anki.add_card(990_001, note_id=1001, ord=1, reps=2)   # Anki made it; reviewed
    anki.notes[1001]['cards'].append(new['cardId'])
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and 'has been reviewed' in row['error']
    assert len(anki.models['Basic']['templates']) == 2


@pytest.mark.parametrize('n,asks', [(50, False), (51, True)])
def test_a_template_edit_asks_first_above_fifty_notes(tmp_path, real_db, anki, n, asks):
    while len(anki.notes) < n:
        anki.add_note({'Front': f'q{len(anki.notes)}', 'Back': 'a'})
    _index_notes(anki)
    pid = _file(tmp_path, real_db, 'anki.edit_note_type',
                {'note_type': 'Basic', 'edit': 'set_styling', 'css': '.card {}'})
    assert real_db.proposal_asks_first(pid) is asks


def test_a_field_edit_never_asks_whatever_the_count(tmp_path, real_db, anki):
    while len(anki.notes) < 60:
        anki.add_note({'Front': f'q{len(anki.notes)}', 'Back': 'a'})
    _index_notes(anki)
    pid = _file(tmp_path, real_db, 'anki.edit_note_type',
                {'note_type': 'Basic', 'edit': 'add_field', 'field': 'Extra'})
    assert real_db.proposal_asks_first(pid) is False


def test_removing_a_field_asks_first_names_the_notes_and_cannot_be_undone(tmp_path, bridge,
                                                                          real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.remove_note_type_part',
                {'note_type': 'Basic', 'part': 'field', 'name': 'Back'})
    assert real_db.proposal_asks_first(pid) is True
    card = _card_of(real_db, 'anki.remove_note_type_part')
    assert card['irreversible'] is True and '(2 notes)' in card['sentence']
    _accept(bridge, pid)
    assert anki.models['Basic']['fields'] == ['Front']
    assert 'Back' not in anki.notes[1001]['fields']
    with pytest.raises(Exception, match='cannot be undone'):
        real_db.remote_undo_plan(pid)


def test_the_only_template_cannot_be_removed(tmp_path, real_db, anki):
    reply = _propose(tmp_path, real_db, 'anki.remove_note_type_part',
                     {'note_type': 'Basic', 'part': 'template', 'name': 'Card 1'})
    assert reply['code'] == 'proposal_refused' and 'its only one' in reply['error']


def test_a_note_type_created_with_api_v1_is_made_at_once_and_undone(tmp_path, bridge,
                                                                    real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.create_note_type', {
        'note_type': 'Vocab', 'fields': ['Word', 'Meaning'],
        'templates': [{'name': 'Recall', 'front': '{{Word}}', 'back': '{{Meaning}}'}]})
    assert real_db.proposal_asks_first(pid) is False
    assert _card_of(real_db, 'anki.create_note_type')['irreversible'] is False
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert anki.models['Vocab']['fields'] == ['Word', 'Meaning']
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert 'Vocab' not in anki.models
    assert any(r and r.get('method') == 'noteTypes.deleteUnused' for r in anki.v1_requests)


def test_a_created_note_type_a_note_uses_since_is_kept_by_undo(tmp_path, bridge, real_db,
                                                               anki):
    pid = _file(tmp_path, real_db, 'anki.create_note_type', {
        'note_type': 'Vocab', 'fields': ['Word', 'Meaning'],
        'templates': [{'name': 'Recall', 'front': '{{Word}}', 'back': '{{Meaning}}'}]})
    _accept(bridge, pid)
    anki.add_note({'Word': 'cor', 'Meaning': 'heart'}, model='Vocab')
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied' and 'a note uses it now' in row['error']
    assert 'Vocab' in anki.models


def test_a_note_type_created_without_api_v1_asks_first_and_cannot_be_undone(
        tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.create_note_type_without_undo', {
        'note_type': 'Vocab', 'fields': ['Word'],
        'templates': [{'name': 'Recall', 'front': '{{Word}}', 'back': '{{Word}}'}]})
    assert real_db.proposal_asks_first(pid) is True
    card = _card_of(real_db, 'anki.create_note_type_without_undo')
    assert card['irreversible'] is True and 'cannot delete a note type' in card['sentence']
    _accept(bridge, pid)
    assert 'Vocab' in anki.models


def test_deleting_a_note_type_with_notes_names_the_count_and_uses_api_v1(tmp_path, bridge,
                                                                         real_db, anki):
    anki.add_model('Cloze-ish', ['Text'], [['Card 1', {'Front': '{{Text}}',
                                                        'Back': '{{Text}}'}]])
    for word in ('a', 'b', 'c'):
        anki.add_note({'Text': word}, model='Cloze-ish')
    _index_notes(anki)
    pid = _file(tmp_path, real_db, 'anki.delete_note_type', {'note_type': 'Cloze-ish'})
    assert real_db.proposal_asks_first(pid) is True
    card = _card_of(real_db, 'anki.delete_note_type')
    assert card['irreversible'] is True and 'with its 3 notes' in card['sentence']
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert 'Cloze-ish' not in anki.models
    assert not [n for n in anki.notes.values() if n['modelName'] == 'Cloze-ish']
    assert _result(real_db, pid)['notes_deleted'] == 3
    assert any(r and r.get('method') == 'noteTypes.deleteUnused' for r in anki.v1_requests)


def test_a_note_added_since_makes_a_note_type_delete_stale(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.delete_note_type', {'note_type': 'Basic'})
    anki.add_note({'Front': 'new', 'Back': 'one'})
    _index_notes(anki)
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'
    assert 'Basic' in anki.models


def test_notes_deleted_and_the_type_kept_is_recorded_part_made(tmp_path, bridge, real_db,
                                                               anki):
    anki.fail_actions['noteTypes.deleteUnused'] = 'busy'
    pid = _file(tmp_path, real_db, 'anki.delete_note_type', {'note_type': 'Basic'})
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied'
    result = json.loads(row['result_json'])
    assert result['partial'] is True and result['deleted'] is False
    assert result['notes_deleted'] == 2


# -- registration --------------------------------------------------------------------------

def test_wave_fives_operations_and_which_can_be_undone():
    undoable = {'anki.set_deck_options', 'anki.edit_note_type', 'anki.create_note_type'}
    names = {op.name for op in ANKI_OPTION_OPERATIONS}
    assert names == {
        'anki.set_deck_options', 'anki.set_deck_options_rescheduling', 'anki.forget_cards',
        'anki.set_due_date', 'anki.relearn_cards', 'anki.set_ease_factors',
        'anki.edit_note_type', 'anki.create_note_type', 'anki.create_note_type_without_undo',
        'anki.remove_note_type_part', 'anki.delete_note_type'}
    for name in names:
        op = proposal_ops.get(name)
        assert proposal_ops.is_anki_op(op) and op.remote is not None
        if name in undoable:
            assert callable(op.remote.inverse) and op.asks_first is not True
        else:
            assert op.remote.inverse is None and op.asks_first is True


def test_no_wave_five_module_sends_sync():
    """Owner's Q15: never sync."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for path in ('src/database/proposal_ops_anki_options.py',
                 'src/mcp_tools/propose_anki_options.py'):
        text = (root / path).read_text(encoding='utf-8')
        assert "'sync'" not in text and '"sync"' not in text
