"""The assistant's changes to Anki notes, images and media (#1203 Wave 4).

The operations of ``database.proposal_ops_anki_notes``, end to end: filed
through ``anki_access.propose_remote`` over stdio (each waits, as a stdio
change does), made by WIMI's own Anki worker when the page accepts it, and
undone by its ``assistant_undo`` job. Against ``tests/_fake_ankiconnect.py``
only, never a real Anki, with a ``user_db`` that raises when touched off this
thread.

Pinned, per the plan's *Wave 4* tests: notes added with ``WIMI::assistant``
and undone, and their Undo refused once a card is reviewed; a note's fields
and tags changed and put back; deleting notes asks first and cannot be
undone; an image stored under its checksum name and put into a field, WIMI's
own copy released once Anki holds it, the same bytes reused, Undo deleting
the file only while no note names it; deleting a media file asks first;
copied text tagged ``WIMI::copied-from-bank``; unchecked card text asks
first.
"""
from __future__ import annotations

import hashlib
import io
import json

import pytest

from app.anki.field_html import media_name_for
from database import proposal_ops
from database.proposal_ops_anki import ASSISTANT_TAG
from database.proposal_ops_anki_notes import COPIED_TAG
from tests.app.test_assistant_anki_cards_tags_decks import (  # noqa: F401 - fixtures
    _accept, _ctx, _file, _result, _row, _settle, _undo, bridge as _wave3_bridge, ops,
    real_db,
)
from tests._fake_ankiconnect import FakeAnkiConnect

pytestmark = pytest.mark.unit


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        fake.add_deck('Cardiology')
        fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                      note_id=1001, tags=['mine'])
        yield fake


@pytest.fixture
def bridge(_wave3_bridge, tmp_path, real_db):
    from app.media_manager import MediaManager
    _wave3_bridge.media_manager = MediaManager(base_path=tmp_path, user_id=real_db.user_id,
                                               username=real_db.username)
    return _wave3_bridge


def _png(colour=(10, 120, 200)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', (8, 6), colour).save(out, format='PNG')
    return out.getvalue()


def _note(anki, nid):
    return anki.notes[nid]


def _field(anki, nid, name):
    return anki.notes[nid]['fields'][name]['value']


NEW = {'deck': 'Cardiology', 'model': 'Basic',
       'fields': {'Front': 'Why does preload rise?', 'Back': 'More venous return'}}


# -- adding notes ----------------------------------------------------------------------

def test_added_notes_are_made_tagged_and_marked(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': [NEW], 'words': 'checked'})
    assert not real_db.proposal_asks_first(pid)
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    (nid,) = _result(real_db, pid)['notes']
    note = _note(anki, nid)
    assert note['tags'] == [ASSISTANT_TAG]
    assert _field(anki, nid, 'Back') == 'More venous return'
    assert _result(real_db, pid)['tag_owned'] == [nid]
    marks = {m['field'] for m in real_db.get_assistant_marks('anki_note', [nid])}
    assert marks == {'Front', 'Back'}


def test_undo_of_an_added_note_deletes_it(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': [NEW], 'words': 'checked'})
    _accept(bridge, pid)
    (nid,) = _result(real_db, pid)['notes']
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert nid not in anki.notes


def test_undo_of_an_added_note_is_refused_once_a_card_was_reviewed(tmp_path, bridge,
                                                                    real_db, anki):
    """A review is the student's work; Undo never deletes it. Mutation
    check: drop the reps test in _add_inverse and the note goes."""
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': [NEW], 'words': 'checked'})
    _accept(bridge, pid)
    (nid,) = _result(real_db, pid)['notes']
    anki.cards[anki.notes[nid]['cards'][0]]['reps'] = 1
    _undo(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'applied'
    assert 'reviewed' in row['error'] and str(nid) in row['error']
    assert nid in anki.notes


def test_undo_of_an_added_note_is_refused_once_its_text_was_edited(tmp_path, bridge,
                                                                    real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': [NEW], 'words': 'checked'})
    _accept(bridge, pid)
    (nid,) = _result(real_db, pid)['notes']
    anki.notes[nid]['fields']['Back']['value'] = 'my own words now'
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert nid in anki.notes


def test_a_note_anki_would_refuse_is_refused_with_ankis_reason(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    dup = {'deck': 'Cardiology', 'model': 'Basic', 'fields': {'Front': 'Preload'}}
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.add_notes',
                                      {'notes': [dup], 'words': 'checked'}))
    assert reply['code'] == 'proposal_refused' and 'duplicate' in reply['error']


@pytest.mark.parametrize('change,words', [
    ({'deck': 'Nowhere'}, 'anki_create_deck'),
    ({'model': 'Cloze++'}, 'anki_list_note_types'),
    ({'fields': {'Front': 'x', 'Extra': 'y'}}, 'no field Extra'),
])
def test_a_note_naming_what_anki_lacks_is_refused(tmp_path, real_db, anki, change, words):
    from mcp_tools.anki_access import propose_remote
    note = dict(NEW, **change)
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.add_notes',
                                      {'notes': [note], 'words': 'checked'}))
    assert reply['code'] == 'proposal_refused' and words in reply['error'], reply


def test_an_image_a_field_names_must_be_in_ankis_media_folder(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    note = dict(NEW, fields={'Front': 'See <img src="gone.png">'})
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.add_notes',
                                      {'notes': [note], 'words': 'checked',
                                       'media': ['gone.png']}))
    assert reply['code'] == 'proposal_refused' and 'gone.png' in reply['error']
    anki.media['gone.png'] = b'x'
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.add_notes',
                                      {'notes': [note], 'words': 'checked',
                                       'media': ['gone.png']}))
    assert reply['status'] == 'pending', reply


@pytest.mark.parametrize('n,asks', [(50, False), (51, True)])
def test_more_than_fifty_notes_ask_first(tmp_path, real_db, anki, n, asks):
    notes = [dict(NEW, fields={'Front': f'Q{i}', 'Back': 'A'}) for i in range(n)]
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': notes, 'words': 'checked'})
    assert real_db.proposal_asks_first(pid) is asks


def test_unchecked_card_text_asks_first_and_says_so(tmp_path, real_db, anki):
    """Owner, R2-Q1: text from an app WIMI cannot see the conversation of
    waits for the student, and the card shows it."""
    from database.proposal_ops_anki_notes import UNCHECKED_TEXT_LABEL
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': [NEW], 'words': 'unverified'})
    assert real_db.proposal_asks_first(pid)
    card = real_db.pending_proposal_cards(['anki.add_notes'])[0]
    values = [f['value'] for f in card['fields']]
    assert UNCHECKED_TEXT_LABEL in values and 'More venous return' in values
    # A tags-only change carries no card text, so it does not ask.
    pid = _file(tmp_path, real_db, 'anki.update_note',
                {'note_id': 1001, 'tags': ['mine', 'cardio'], 'words': 'unverified'})
    assert not real_db.proposal_asks_first(pid)


def test_copied_text_is_tagged_copied_from_bank_and_undone(tmp_path, bridge, real_db, anki):
    """Owner, R2-Q2: a run that copies text tags the note with both tags."""
    from database.proposal_ops_content import COPIED_WORDS_LABEL
    pid = _file(tmp_path, real_db, 'anki.add_notes', {'notes': [NEW], 'words': 'copied'})
    card = real_db.pending_proposal_cards(['anki.add_notes'])[0]
    assert COPIED_WORDS_LABEL in [f['value'] for f in card['fields']]
    _accept(bridge, pid)
    (nid,) = _result(real_db, pid)['notes']
    assert sorted(_note(anki, nid)['tags']) == sorted([ASSISTANT_TAG, COPIED_TAG])
    assert _result(real_db, pid)['copied_tag_owned'] == [nid]


# -- changing one note -----------------------------------------------------------------

def test_a_note_change_and_its_undo(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.update_note',
                {'note_id': 1001, 'fields': {'Back': 'rises with venous return'},
                 'tags': ['mine', 'cardio'], 'words': 'checked'})
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied'
    assert _field(anki, 1001, 'Back') == 'rises with venous return'
    assert _field(anki, 1001, 'Front') == 'Preload'
    assert sorted(_note(anki, 1001)['tags']) == sorted(['mine', 'cardio', ASSISTANT_TAG])
    assert {m['field'] for m in real_db.get_assistant_marks('anki_note', [1001])} == {
        'Back', 'tags'}
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert _field(anki, 1001, 'Back') == 'rises'
    assert _note(anki, 1001)['tags'] == ['mine']


def test_a_note_change_keeps_wimis_own_tags_when_it_sets_the_students(tmp_path, bridge,
                                                                       real_db, anki):
    _note(anki, 1001)['tags'].append(COPIED_TAG)
    pid = _file(tmp_path, real_db, 'anki.update_note',
                {'note_id': 1001, 'tags': ['cardio'], 'words': 'checked'})
    _accept(bridge, pid)
    assert COPIED_TAG in _note(anki, 1001)['tags'] and 'mine' not in _note(anki, 1001)['tags']


def test_a_note_change_against_a_note_edited_since_is_stale(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.update_note',
                {'note_id': 1001, 'fields': {'Back': 'new'}, 'words': 'checked'})
    anki.notes[1001]['fields']['Back']['value'] = 'edited in Anki'
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'stale'
    assert _field(anki, 1001, 'Back') == 'edited in Anki'


def test_a_note_change_that_changes_nothing_is_refused(tmp_path, real_db, anki):
    from mcp_tools.anki_access import propose_remote
    reply = json.loads(propose_remote(_ctx(tmp_path, real_db), 'anki.update_note',
                                      {'note_id': 1001, 'fields': {'Back': 'rises'}}))
    assert reply['code'] == 'proposal_refused' and 'already' in reply['error']


# -- deleting notes ------------------------------------------------------------------------

def test_deleting_notes_asks_first_and_cannot_be_undone(tmp_path, bridge, real_db, anki):
    pid = _file(tmp_path, real_db, 'anki.delete_notes', {'note_ids': [1001]})
    assert real_db.proposal_asks_first(pid)
    card = real_db.pending_proposal_cards(['anki.delete_notes'])[0]
    assert card['irreversible'] is True and card['warning'] == proposal_ops.IRREVERSIBLE_TEXT
    assert '1 card' in card['sentence'] and 'review' in card['sentence']
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied' and 1001 not in anki.notes
    with pytest.raises(Exception, match='cannot be undone'):
        real_db.remote_undo_plan(pid)


# -- an image onto a note ----------------------------------------------------------------------

def _image_payload(bridge, data, **extra):
    sha = hashlib.sha256(data).hexdigest()
    info = bridge.media_manager.save_media_from_bytes(0, data, 'ecg.png',
                                                      mime_type='image/png')
    return dict({'note_id': 1001, 'field': 'Back', 'filename': media_name_for(sha, 'png'),
                 'sha256': sha, 'mime_type': 'image/png', 'bytes': len(data),
                 'file_uuid': info.file_uuid, 'source': {'kind': 'client'}}, **extra)


def test_an_image_is_stored_under_its_checksum_and_put_in_the_field(tmp_path, bridge,
                                                                    real_db, anki):
    data = _png()
    payload = _image_payload(bridge, data, alt='An ECG')
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied', _row(real_db, pid)['error']
    name = payload['filename']
    assert anki.media[name] == data and name.startswith('wimi-') and len(name) == 25
    assert _field(anki, 1001, 'Back') == f'rises<img src="{name}" alt="An ECG">'
    assert ASSISTANT_TAG in _note(anki, 1001)['tags']
    # WIMI's own copy is released once Anki holds the image.
    assert bridge.media_manager.get_media_path(0, payload['file_uuid']) is None
    sent = [r for r in anki.requests if r.get('action') == 'storeMediaFile']
    assert sent and 'url' not in sent[0]['params'] and 'path' not in sent[0]['params']
    assert sent[0]['params']['deleteExisting'] is False


def test_the_same_bytes_already_in_anki_are_reused(tmp_path, bridge, real_db, anki):
    data = _png()
    payload = _image_payload(bridge, data)
    anki.media[payload['filename']] = data
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    assert _result(real_db, pid)['stored'] is False
    assert not [r for r in anki.requests if r.get('action') == 'storeMediaFile']


def test_other_bytes_under_that_name_get_ankis_own_new_name(tmp_path, bridge, real_db, anki):
    data = _png()
    payload = _image_payload(bridge, data)
    anki.media[payload['filename']] = b'someone else'
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    result = _result(real_db, pid)
    assert result['stored'] is True and result['filename'] != payload['filename']
    assert anki.media[payload['filename']] == b'someone else'
    assert f'src="{result["filename"]}"' in _field(anki, 1001, 'Back')


def test_undo_of_an_image_puts_the_field_back_and_deletes_the_unused_file(tmp_path, bridge,
                                                                          real_db, anki):
    payload = _image_payload(bridge, _png())
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    _undo(bridge, pid)
    assert _row(real_db, pid)['status'] == 'undone'
    assert _field(anki, 1001, 'Back') == 'rises'
    assert payload['filename'] not in anki.media
    assert ASSISTANT_TAG not in _note(anki, 1001)['tags']


def test_undo_of_an_image_keeps_a_file_another_note_names(tmp_path, bridge, real_db, anki):
    payload = _image_payload(bridge, _png())
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    anki.note_searches[f'"{payload["filename"]}"'] = [4242]
    _undo(bridge, pid)
    assert _field(anki, 1001, 'Back') == 'rises'
    assert payload['filename'] in anki.media


def test_an_image_whose_copy_is_not_the_checked_one_is_not_sent(tmp_path, bridge, real_db,
                                                                anki):
    payload = _image_payload(bridge, _png())
    payload['sha256'] = hashlib.sha256(b'other').hexdigest()
    payload['filename'] = media_name_for(payload['sha256'], 'png')
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    row = _row(real_db, pid)
    assert row['status'] == 'failed' and 'copy of the image' in row['error']
    assert not anki.media and _field(anki, 1001, 'Back') == 'rises'


def test_an_image_wimi_already_has_goes_through_intake_again(tmp_path, bridge, real_db,
                                                              anki, monkeypatch):
    """Source 4: the payload names the image by its media id, and the bridge
    reads WIMI's file for the worker. The student's own file is not
    released."""
    data = _png((200, 10, 10))
    info = bridge.media_manager.save_media_from_bytes(0, data, 'mine.png',
                                                      mime_type='image/png')

    class Media:
        file_uuid = info.file_uuid
    monkeypatch.setattr(real_db, 'get_media_by_id', lambda mid: Media() if mid == 77 else None,
                        raising=False)
    sha = hashlib.sha256(data).hexdigest()
    payload = {'note_id': 1001, 'field': 'Back', 'filename': media_name_for(sha, 'png'),
               'sha256': sha, 'mime_type': 'image/png', 'bytes': len(data),
               'media_id': 77, 'source': {'kind': 'wimi', 'media_id': '77'}}
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    _accept(bridge, pid)
    assert _row(real_db, pid)['status'] == 'applied', _row(real_db, pid)['error']
    assert anki.media[payload['filename']] == data
    assert bridge.media_manager.get_media_path(0, info.file_uuid) is not None


def test_an_image_copied_off_the_bank_page_is_tagged_copied(tmp_path, bridge, real_db, anki):
    from database.proposal_ops_content import COPIED_WORDS_LABEL
    payload = _image_payload(bridge, _png(), source={'kind': 'page', 'host': 'bank.test'})
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    card = real_db.pending_proposal_cards(['anki.add_image_to_note'])[0]
    assert any(COPIED_WORDS_LABEL in f['label'] for f in card['fields'])
    _accept(bridge, pid)
    assert COPIED_TAG in _note(anki, 1001)['tags']


def test_a_rejected_image_change_releases_wimis_copy(tmp_path, bridge, real_db, anki):
    payload = _image_payload(bridge, _png())
    pid = _file(tmp_path, real_db, 'anki.add_image_to_note', payload)
    from app.assistant.media_release import files_to_release
    assert files_to_release(real_db) == []          # pending: kept
    real_db.reject_proposal(pid)
    assert files_to_release(real_db) == [payload['file_uuid']]


# -- deleting a media file ---------------------------------------------------------------------

def test_deleting_a_media_file_asks_first_and_counts_the_notes_naming_it(tmp_path, bridge,
                                                                          real_db, anki):
    anki.media['old.png'] = b'x'
    anki.note_searches['"old.png"'] = [1001]
    pid = _file(tmp_path, real_db, 'anki.delete_media_file', {'filename': 'old.png'})
    assert real_db.proposal_asks_first(pid)
    card = real_db.pending_proposal_cards(['anki.delete_media_file'])[0]
    assert card['warning'] == proposal_ops.IRREVERSIBLE_TEXT
    assert '1 note still names it' in card['sentence']
    _accept(bridge, pid)
    assert 'old.png' not in anki.media


def test_the_wave_registers_its_ops_with_the_owners_rules():
    proposal_ops.register_builtin_ops()
    for name in ('anki.add_notes', 'anki.update_note', 'anki.add_image_to_note'):
        op = proposal_ops.get(name)
        assert proposal_ops.is_anki_op(op) and callable(op.remote.inverse)
        assert op.asks_first is not True
    for name in ('anki.delete_notes', 'anki.delete_media_file'):
        op = proposal_ops.get(name)
        assert op.remote.inverse is None and op.asks_first is True


def test_the_caps_match_the_sanitisers():
    from app.anki import field_html
    from database import proposal_ops_anki_notes as notes
    assert notes.FIELD_MAX_BYTES == field_html.FIELD_MAX_BYTES
    assert notes.NOTE_MAX_BYTES == field_html.NOTE_MAX_BYTES


def test_no_note_operation_sends_sync_or_a_media_url():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for path in ('src/database/proposal_ops_anki_notes.py',
                 'src/mcp_tools/propose_anki_notes.py', 'src/app/anki/field_html.py'):
        text = (root / path).read_text(encoding='utf-8')
        assert "'sync'" not in text and '"sync"' not in text
        assert "'url':" not in text and '"url":' not in text
