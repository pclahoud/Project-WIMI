"""#1203 Wave 0: the widened AnkiConnect client against the fake.

Every wrapper the assistant's Anki tools will need is driven once against
``tests/_fake_ankiconnect.py`` on ``127.0.0.1`` (what it sends, and what it
makes of the answer) and once with a malformed answer (``PROTOCOL``). No real
Anki or AnkiConnect is contacted; the fake listens on an ephemeral port.

The table is self-counting: a public method added to the client without a
row here fails ``test_every_wrapper_has_a_row``, and the plan's inventory of
actions is checked against the rows by ``test_the_inventory_is_covered``.
"""

from __future__ import annotations

import ast
import base64
import json
import socket
from pathlib import Path
from typing import Any, Callable, Optional

import pytest

from app.anki import client as client_module
from app.anki.client import AnkiConnectClient, HttpStatusError, MultiItem, check_allowed
from app.anki.errors import AnkiError, AnkiErrorKind
from tests._fake_ankiconnect import FakeAnkiConnect

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        yield fake


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# --------------------------------------------------------------- the table

NOTE = 500   # the fixture note's id


def _world(fake: FakeAnkiConnect) -> dict:
    """One deck sharing the default preset, one note with one card, one image."""
    fake.add_deck('Cardio')
    fake.add_deck('Renal')
    fake.add_note({'Front': 'MI', 'Back': 'troponin'}, deck='Cardio', tags=['a'],
                  note_id=NOTE, type=2, queue=2, interval=12, factor=2500)
    card = fake.notes[NOTE]['cards'][0]
    fake.reviews[card] = [{'id': 1_700_000_000_123, 'usn': -1, 'ease': 3, 'ivl': 12,
                           'lastIvl': 4, 'factor': 2500, 'time': 900, 'type': 1}]
    fake.media['pic.png'] = b'\x89PNG'
    fake.searches['deck:Cardio'] = [card]
    fake.note_searches['deck:Cardio'] = [NOTE]
    fake.reviewed_today = 7
    fake.reviewed_by_day = [['2026-12-11', 7]]
    return {'card': card}


class Case:
    def __init__(self, method: str, action: str, call: Callable, *,
                 params: Any = None, check: Optional[Callable] = None,
                 bad: Any = 'unset') -> None:
        self.method = method
        self.action = action
        self.call = call
        self.params = params
        self.check = check
        # ``bad`` is a result of the wrong shape; ``None`` (a change Anki
        # answers with ``null``) means the wrapper reads no result. Every row
        # states it, so a row that forgets fails on the string 'unset'.
        self.bad = bad

    def __repr__(self) -> str:
        return self.method


CASES = [
    # -- capability
    Case('api_reflect', 'apiReflect', lambda c, w: c.api_reflect(['findNotes', 'nope']),
         params={'scopes': ['actions'], 'actions': ['findNotes', 'nope']},
         check=lambda r, f, w: r == ['findNotes'], bad={'actions': 'findNotes'}),
    Case('missing_actions', 'apiReflect', lambda c, w: c.missing_actions(['findNotes', 'nope']),
         check=lambda r, f, w: r == ['nope'], bad=['findNotes']),
    Case('require_actions', 'apiReflect', lambda c, w: c.require_actions(['findNotes']),
         check=lambda r, f, w: r is None, bad={'actions': [1]}),
    Case('active_profile', 'getActiveProfile', lambda c, w: c.active_profile(),
         check=lambda r, f, w: r == 'User 1', bad=5),
    Case('multi_items', 'multi',
         lambda c, w: c.multi_items([{'action': 'deckNames'}, {'action': 'version'}]),
         check=lambda r, f, w: [i.ok for i in r] == [True, True] and r[1].result == 6,
         bad=[{'result': 1}, {'result': 2}]),
    # -- notes
    Case('find_notes', 'findNotes', lambda c, w: c.find_notes('deck:Cardio'),
         params={'query': 'deck:Cardio'}, check=lambda r, f, w: r == [NOTE], bad=['x']),
    Case('notes_info', 'notesInfo', lambda c, w: c.notes_info([NOTE, 9]),
         params={'notes': [NOTE, 9]},
         check=lambda r, f, w: r[0]['fields']['Front']['value'] == 'MI' and r[1] == {},
         bad=[{}]),
    Case('notes_mod_time', 'notesModTime', lambda c, w: c.notes_mod_time([NOTE]),
         params={'notes': [NOTE]}, check=lambda r, f, w: r[0]['noteId'] == NOTE, bad={}),
    Case('note_tags', 'getNoteTags', lambda c, w: c.note_tags(NOTE),
         params={'note': NOTE}, check=lambda r, f, w: r == ['a'], bad='a'),
    Case('tags', 'getTags', lambda c, w: c.tags(), check=lambda r, f, w: r == ['a'], bad=[1]),
    Case('can_add_notes', 'canAddNotesWithErrorDetail',
         lambda c, w: c.can_add_notes([
             {'deckName': 'Cardio', 'modelName': 'Basic', 'fields': {'Front': 'MI'}},
             {'deckName': 'Cardio', 'modelName': 'Basic', 'fields': {'Front': 'new'}}]),
         check=lambda r, f, w: [x['canAdd'] for x in r] == [False, True]
         and 'duplicate' in r[0]['error'],
         bad=[{'canAdd': 'yes'}, {'canAdd': True}]),
    Case('add_note', 'addNote',
         lambda c, w: c.add_note({'deckName': 'Renal', 'modelName': 'Basic',
                                  'fields': {'Front': 'AKI', 'Back': 'Cr'},
                                  'tags': ['WIMI::assistant']}),
         params={'note': {'deckName': 'Renal', 'modelName': 'Basic',
                          'fields': {'Front': 'AKI', 'Back': 'Cr'},
                          'tags': ['WIMI::assistant']}},
         check=lambda r, f, w: f.notes[r]['tags'] == ['WIMI::assistant'], bad='1'),
    Case('add_notes', 'addNotes',
         lambda c, w: c.add_notes([{'deckName': 'Renal', 'modelName': 'Basic',
                                    'fields': {'Front': 'x'}},
                                   {'deckName': 'Renal', 'modelName': 'Basic',
                                    'fields': {'Front': 'y'}}]),
         check=lambda r, f, w: len(r) == 2 and all(n in f.notes for n in r), bad=[1]),
    Case('update_note_fields', 'updateNoteFields',
         lambda c, w: c.update_note_fields(NOTE, {'Back': 'CK-MB'}),
         params={'note': {'id': NOTE, 'fields': {'Back': 'CK-MB'}}},
         check=lambda r, f, w: f.notes[NOTE]['fields']['Back']['value'] == 'CK-MB', bad=None),
    Case('update_note', 'updateNote',
         lambda c, w: c.update_note(NOTE, fields={'Front': 'STEMI'}, tags=['b']),
         params={'note': {'id': NOTE, 'fields': {'Front': 'STEMI'}, 'tags': ['b']}},
         check=lambda r, f, w: f.notes[NOTE]['tags'] == ['b'], bad=None),
    Case('add_tags', 'addTags', lambda c, w: c.add_tags([NOTE], ['x', 'WIMI::assistant']),
         params={'notes': [NOTE], 'tags': 'x WIMI::assistant'},
         check=lambda r, f, w: f.notes[NOTE]['tags'] == ['a', 'x', 'WIMI::assistant'], bad=None),
    Case('remove_tags', 'removeTags', lambda c, w: c.remove_tags([NOTE], ['a']),
         params={'notes': [NOTE], 'tags': 'a'},
         check=lambda r, f, w: f.notes[NOTE]['tags'] == [], bad=None),
    Case('update_note_tags', 'updateNoteTags', lambda c, w: c.update_note_tags(NOTE, ['z']),
         params={'note': NOTE, 'tags': ['z']},
         check=lambda r, f, w: f.notes[NOTE]['tags'] == ['z'], bad=None),
    Case('delete_notes', 'deleteNotes', lambda c, w: c.delete_notes([NOTE]),
         params={'notes': [NOTE]},
         check=lambda r, f, w: NOTE not in f.notes and w['card'] not in f.cards, bad=None),
    # -- cards
    Case('find_cards', 'findCards', lambda c, w: c.find_cards('deck:Cardio'),
         check=lambda r, f, w: r == [w['card']], bad={}),
    Case('cards_info', 'cardsInfo', lambda c, w: c.cards_info([w['card']]),
         check=lambda r, f, w: r[0]['fields']['Front']['value'] == 'MI', bad={}),
    Case('cards_to_notes', 'cardsToNotes', lambda c, w: c.cards_to_notes([w['card']]),
         check=lambda r, f, w: r == [NOTE], bad=[None]),
    Case('cards_mod_time', 'cardsModTime', lambda c, w: c.cards_mod_time([w['card']]),
         check=lambda r, f, w: r[0]['cardId'] == w['card'], bad=[1]),
    Case('are_suspended', 'areSuspended', lambda c, w: c.are_suspended([w['card'], 9]),
         check=lambda r, f, w: r == [False, None], bad=[False]),
    Case('are_due', 'areDue', lambda c, w: c.are_due([w['card']]),
         check=lambda r, f, w: r == [True], bad=[1]),
    Case('intervals', 'getIntervals', lambda c, w: c.intervals([w['card']]),
         check=lambda r, f, w: r == [12], bad=[12, 1]),
    Case('ease_factors', 'getEaseFactors', lambda c, w: c.ease_factors([w['card'], 9]),
         check=lambda r, f, w: r == [2500, None], bad=['2500', None]),
    Case('set_ease_factors', 'setEaseFactors',
         lambda c, w: c.set_ease_factors([w['card']], [2300]),
         params=lambda w: {'cards': [w['card']], 'easeFactors': [2300]},
         check=lambda r, f, w: r == [True] and f.cards[w['card']]['factor'] == 2300,
         bad=[1]),
    Case('suspend', 'suspend', lambda c, w: c.suspend([w['card']]),
         check=lambda r, f, w: f.cards[w['card']]['queue'] == -1, bad=None),
    Case('unsuspend', 'unsuspend', lambda c, w: c.unsuspend([w['card']]),
         check=lambda r, f, w: f.cards[w['card']]['queue'] == 2, bad=None),
    Case('change_deck', 'changeDeck', lambda c, w: c.change_deck([w['card']], 'New::Deck'),
         params=lambda w: {'cards': [w['card']], 'deck': 'New::Deck'},
         check=lambda r, f, w: f.cards[w['card']]['deckName'] == 'New::Deck'
         and 'New::Deck' in f.decks, bad=None),
    Case('forget_cards', 'forgetCards', lambda c, w: c.forget_cards([w['card']]),
         check=lambda r, f, w: f.cards[w['card']]['queue'] == 0, bad=None),
    Case('relearn_cards', 'relearnCards', lambda c, w: c.relearn_cards([w['card']]),
         check=lambda r, f, w: f.cards[w['card']]['type'] == 3, bad=None),
    Case('set_due_date', 'setDueDate', lambda c, w: c.set_due_date([w['card']], '3-7'),
         params=lambda w: {'cards': [w['card']], 'days': '3-7'},
         check=lambda r, f, w: r is True and f.cards[w['card']]['due'] == 3, bad='true'),
    # -- decks
    Case('deck_names', 'deckNames', lambda c, w: c.deck_names(),
         check=lambda r, f, w: r == ['Cardio', 'Default', 'Renal'], bad='Default'),
    Case('deck_names_and_ids', 'deckNamesAndIds', lambda c, w: c.deck_names_and_ids(),
         check=lambda r, f, w: r['Default'] == 1, bad={'Default': '1'}),
    Case('decks_of_cards', 'getDecks', lambda c, w: c.decks_of_cards([w['card']]),
         check=lambda r, f, w: r == {'Cardio': [w['card']]}, bad={'Cardio': 'x'}),
    Case('deck_stats', 'getDeckStats', lambda c, w: c.deck_stats(['Cardio']),
         params={'decks': ['Cardio']},
         check=lambda r, f, w: r[f.decks['Cardio']]['review_count'] == 1,
         bad={'not-an-id': {}}),
    Case('deck_name_from_id', 'deckNameFromId', lambda c, w: c.deck_name_from_id(1),
         params={'deckId': 1}, check=lambda r, f, w: r == 'Default', bad=1),
    Case('deck_config', 'getDeckConfig', lambda c, w: c.deck_config('Cardio'),
         params={'deck': 'Cardio'},
         check=lambda r, f, w: r['new']['delays'] == [1.0, 10.0] and 'desiredRetention' in r,
         bad=[1]),
    Case('save_deck_config', 'saveDeckConfig',
         lambda c, w: c.save_deck_config({'id': 1, 'new': {'delays': [5.0]}}),
         params={'config': {'id': 1, 'new': {'delays': [5.0]}}},
         check=lambda r, f, w: r is True and f.presets[1]['new']['delays'] == [5.0]
         and f.presets[1]['new']['perDay'] == 20, bad=1),
    Case('set_deck_config_id', 'setDeckConfigId',
         lambda c, w: c.set_deck_config_id(['Renal'], 1),
         params={'decks': ['Renal'], 'configId': 1},
         check=lambda r, f, w: r is True, bad='true'),
    Case('clone_deck_config_id', 'cloneDeckConfigId',
         lambda c, w: c.clone_deck_config_id('Cardio only', 1),
         params={'name': 'Cardio only', 'cloneFrom': 1},
         check=lambda r, f, w: f.presets[r]['name'] == 'Cardio only', bad='2'),
    Case('remove_deck_config_id', 'removeDeckConfigId',
         lambda c, w: c.remove_deck_config_id(1),
         params={'configId': 1}, check=lambda r, f, w: r is False, bad=0),
    Case('create_deck', 'createDeck', lambda c, w: c.create_deck('Neuro'),
         params={'deck': 'Neuro'}, check=lambda r, f, w: f.decks['Neuro'] == r, bad='1'),
    Case('delete_decks', 'deleteDecks', lambda c, w: c.delete_decks(['Cardio']),
         params={'decks': ['Cardio'], 'cardsToo': True},
         check=lambda r, f, w: 'Cardio' not in f.decks and NOTE not in f.notes, bad=None),
    # -- note types
    Case('model_names', 'modelNames', lambda c, w: c.model_names(),
         check=lambda r, f, w: r == ['Basic'], bad=['Basic', 2]),
    Case('model_names_and_ids', 'modelNamesAndIds', lambda c, w: c.model_names_and_ids(),
         check=lambda r, f, w: r == {'Basic': f.models['Basic']['id']}, bad=[]),
    Case('find_models_by_name', 'findModelsByName', lambda c, w: c.find_models_by_name(['Basic']),
         params={'modelNames': ['Basic']},
         check=lambda r, f, w: r[0]['flds'][0]['name'] == 'Front', bad=['Basic']),
    Case('find_models_by_id', 'findModelsById',
         lambda c, w: c.find_models_by_id([w['model_id']]),
         check=lambda r, f, w: r[0]['name'] == 'Basic', bad={}),
    Case('model_field_names', 'modelFieldNames', lambda c, w: c.model_field_names('Basic'),
         params={'modelName': 'Basic'}, check=lambda r, f, w: r == ['Front', 'Back'], bad={}),
    Case('model_field_descriptions', 'modelFieldDescriptions',
         lambda c, w: c.model_field_descriptions('Basic'),
         check=lambda r, f, w: r == ['', ''], bad=[None]),
    Case('model_fields_on_templates', 'modelFieldsOnTemplates',
         lambda c, w: c.model_fields_on_templates('Basic'),
         check=lambda r, f, w: r == {'Card 1': [['Front'], ['Back']]},
         bad={'Card 1': [['Front']]}),
    Case('model_templates', 'modelTemplates', lambda c, w: c.model_templates('Basic'),
         check=lambda r, f, w: r['Card 1']['Front'] == '{{Front}}', bad={'Card 1': 'x'}),
    Case('model_styling', 'modelStyling', lambda c, w: c.model_styling('Basic'),
         check=lambda r, f, w: 'arial' in r, bad={'css': None}),
    Case('create_model', 'createModel',
         lambda c, w: c.create_model('Q&A', ['Q', 'A'],
                                     [{'Name': 'Fwd', 'Front': '{{Q}}', 'Back': '{{A}}'}],
                                     css='.card{}'),
         params={'modelName': 'Q&A', 'inOrderFields': ['Q', 'A'],
                 'cardTemplates': [{'Front': '{{Q}}', 'Back': '{{A}}', 'Name': 'Fwd'}],
                 'isCloze': False, 'css': '.card{}'},
         check=lambda r, f, w: r['name'] == 'Q&A' and 'Q&A' in f.models, bad='Q&A'),
    Case('update_model_templates', 'updateModelTemplates',
         lambda c, w: c.update_model_templates('Basic', {'Card 1': {'Front': '{{Front}}?'}}),
         params={'model': {'name': 'Basic', 'templates': {'Card 1': {'Front': '{{Front}}?'}}}},
         check=lambda r, f, w: f.models['Basic']['templates'][0][1]['Front'] == '{{Front}}?',
         bad=None),
    Case('update_model_styling', 'updateModelStyling',
         lambda c, w: c.update_model_styling('Basic', 'p{}'),
         params={'model': {'name': 'Basic', 'css': 'p{}'}},
         check=lambda r, f, w: f.models['Basic']['css'] == 'p{}', bad=None),
    Case('find_and_replace_in_models', 'findAndReplaceInModels',
         lambda c, w: c.find_and_replace_in_models('Basic', 'arial', 'serif', front=False,
                                                   back=False),
         params={'modelName': 'Basic', 'findText': 'arial', 'replaceText': 'serif',
                 'front': False, 'back': False, 'css': True},
         check=lambda r, f, w: r == 1 and 'serif' in f.models['Basic']['css'], bad=True),
    Case('model_template_rename', 'modelTemplateRename',
         lambda c, w: c.model_template_rename('Basic', 'Card 1', 'Forward'),
         params={'modelName': 'Basic', 'oldTemplateName': 'Card 1', 'newTemplateName': 'Forward'},
         check=lambda r, f, w: f.models['Basic']['templates'][0][0] == 'Forward', bad=None),
    Case('model_template_reposition', 'modelTemplateReposition',
         lambda c, w: c.model_template_reposition('Basic', 'Card 1', 0),
         params={'modelName': 'Basic', 'templateName': 'Card 1', 'index': 0}, bad=None),
    Case('model_template_add', 'modelTemplateAdd',
         lambda c, w: c.model_template_add('Basic', {'Name': 'Rev', 'Front': '{{Back}}',
                                                     'Back': '{{Front}}'}),
         check=lambda r, f, w: len(f.models['Basic']['templates']) == 2, bad=None),
    Case('model_template_remove', 'modelTemplateRemove',
         lambda c, w: (c.model_template_add('Basic', {'Name': 'Rev', 'Front': '{{Back}}',
                                                      'Back': ''}),
                       c.model_template_remove('Basic', 'Rev')),
         params={'modelName': 'Basic', 'templateName': 'Rev'},
         check=lambda r, f, w: len(f.models['Basic']['templates']) == 1, bad=None),
    Case('model_field_rename', 'modelFieldRename',
         lambda c, w: c.model_field_rename('Basic', 'Back', 'Answer'),
         check=lambda r, f, w: f.notes[NOTE]['fields']['Answer']['value'] == 'troponin',
         bad=None),
    Case('model_field_reposition', 'modelFieldReposition',
         lambda c, w: c.model_field_reposition('Basic', 'Back', 0),
         check=lambda r, f, w: f.models['Basic']['fields'] == ['Back', 'Front'], bad=None),
    Case('model_field_add', 'modelFieldAdd', lambda c, w: c.model_field_add('Basic', 'Extra', 1),
         params={'modelName': 'Basic', 'fieldName': 'Extra', 'index': 1},
         check=lambda r, f, w: f.notes[NOTE]['fields']['Extra']['value'] == '', bad=None),
    Case('model_field_remove', 'modelFieldRemove',
         lambda c, w: c.model_field_remove('Basic', 'Back'),
         check=lambda r, f, w: 'Back' not in f.notes[NOTE]['fields'], bad=None),
    Case('model_field_set_font', 'modelFieldSetFont',
         lambda c, w: c.model_field_set_font('Basic', 'Front', 'Courier'),
         check=lambda r, f, w: f.models['Basic']['fonts'][0] == 'Courier', bad=None),
    Case('model_field_set_font_size', 'modelFieldSetFontSize',
         lambda c, w: c.model_field_set_font_size('Basic', 'Front', 30),
         params={'modelName': 'Basic', 'fieldName': 'Front', 'fontSize': 30},
         check=lambda r, f, w: f.models['Basic']['sizes'][0] == 30, bad=None),
    Case('model_field_set_description', 'modelFieldSetDescription',
         lambda c, w: c.model_field_set_description('Basic', 'Front', 'the cue'),
         check=lambda r, f, w: r is True, bad='true'),
    # -- media
    Case('media_file_names', 'getMediaFilesNames', lambda c, w: c.media_file_names('*.png'),
         params={'pattern': '*.png'}, check=lambda r, f, w: r == ['pic.png'], bad='pic.png'),
    Case('retrieve_media_file', 'retrieveMediaFile', lambda c, w: c.retrieve_media_file('pic.png'),
         check=lambda r, f, w: r == b'\x89PNG', bad=5),
    Case('store_media_file', 'storeMediaFile',
         lambda c, w: c.store_media_file('pic.png', b'other bytes'),
         params={'filename': 'pic.png',
                 'data': base64.b64encode(b'other bytes').decode('ascii'),
                 'deleteExisting': False},
         check=lambda r, f, w: r != 'pic.png' and f.media['pic.png'] == b'\x89PNG'
         and f.media[r] == b'other bytes', bad=False),
    Case('delete_media_file', 'deleteMediaFile', lambda c, w: c.delete_media_file('pic.png'),
         params={'filename': 'pic.png'}, check=lambda r, f, w: 'pic.png' not in f.media,
         bad=None),
    # -- statistics
    Case('num_cards_reviewed_today', 'getNumCardsReviewedToday',
         lambda c, w: c.num_cards_reviewed_today(), check=lambda r, f, w: r == 7, bad='7'),
    Case('num_cards_reviewed_by_day', 'getNumCardsReviewedByDay',
         lambda c, w: c.num_cards_reviewed_by_day(),
         check=lambda r, f, w: r == [['2026-12-11', 7]], bad=[['2026-12-11']]),
    Case('collection_stats_html', 'getCollectionStatsHTML',
         lambda c, w: c.collection_stats_html(),
         params={'wholeCollection': True}, check=lambda r, f, w: 'Statistics' in r, bad=[]),
    Case('reviews_of_cards', 'getReviewsOfCards', lambda c, w: c.reviews_of_cards([w['card']]),
         check=lambda r, f, w: r[w['card']][0]['ivl'] == 12, bad=[]),
    Case('card_reviews', 'cardReviews', lambda c, w: c.card_reviews('Cardio', 0),
         params={'deck': 'Cardio', 'startID': 0},
         check=lambda r, f, w: r[0][0] == 1_700_000_000_123 and r[0][1] == w['card'],
         bad=[1]),
    Case('latest_review_id', 'getLatestReviewID', lambda c, w: c.latest_review_id('Cardio'),
         params={'deck': 'Cardio'}, check=lambda r, f, w: r == 1_700_000_000_123, bad='x'),
    # -- Anki's own window
    Case('gui_browse', 'guiBrowse', lambda c, w: c.gui_browse('deck:Cardio'),
         params={'query': 'deck:Cardio'}, check=lambda r, f, w: r == [w['card']], bad=True),
    Case('gui_select_note', 'guiSelectNote', lambda c, w: c.gui_select_note(w['card']),
         check=lambda r, f, w: r is True, bad=1),
    Case('gui_edit_note', 'guiEditNote', lambda c, w: c.gui_edit_note(NOTE),
         params={'note': NOTE}, bad=None),
    # -- the ping (#784)
    Case('version', 'version', lambda c, w: c.version(),
         check=lambda r, f, w: r == 6, bad='6'),
]

#: Methods on the client that are not one-action wrappers: the wire, and the
#: v1 path (its own tests below).
NOT_WRAPPERS = {
    'invoke', 'multi', 'url', 'invoke_v1', 'api_describe', 'has_api_v1',
    'delete_unused_note_types', 'rename_deck',
    # #1203 comment 16652: API v1 too, tested in TestApiV1.
    'v1_methods', 'collection_scheduler', 'deck_preset', 'update_deck_preset',
    # #1203 Wave 1: chunking over multi_items, tested in
    # tests/app/test_assistant_anki_changes.py.
    'multi_items_chunked',
}


@pytest.fixture
def world(anki):
    w = _world(anki)
    w['model_id'] = anki.models['Basic']['id']
    return w


@pytest.mark.parametrize('case', CASES, ids=repr)
def test_each_wrapper_sends_its_action_and_reads_the_answer(case, anki, world):
    client = AnkiConnectClient(anki.port)
    result = case.call(client, world)
    sent = [r for r in anki.requests if r['action'] == case.action]
    assert sent, f'{case.method} did not send {case.action}'
    assert all(r['version'] == 6 for r in anki.requests)
    if case.params is not None:
        expected = case.params(world) if callable(case.params) else case.params
        assert sent[-1].get('params') == expected
    if case.check is not None:
        assert case.check(result, anki, world), f'{case.method} answered {result!r}'


@pytest.mark.parametrize('case', [c for c in CASES if c.bad is not None], ids=repr)
def test_each_wrapper_refuses_a_malformed_answer(case, anki, world):
    client = AnkiConnectClient(anki.port)
    anki.raw_response = json.dumps({'result': case.bad, 'error': None}).encode()
    with pytest.raises(AnkiError) as exc:
        case.call(client, world)
    assert exc.value.kind is AnkiErrorKind.PROTOCOL, exc.value


@pytest.mark.parametrize('case', [c for c in CASES if c.bad is None], ids=repr)
def test_a_change_answered_with_null_reads_no_result(case, anki, world):
    """These answer ``null``; an add-on answering ``true`` instead is not an error."""
    anki.raw_response = b'{"result": true, "error": null}'
    case.call(AnkiConnectClient(anki.port), world)


def test_every_wrapper_has_a_row():
    public = {n for n in dir(AnkiConnectClient) if not n.startswith('_')}
    rows = {c.method for c in CASES}
    assert public - NOT_WRAPPERS - rows == set(), 'add a row to CASES'
    assert rows - public == set()


#: Every action the plan's inventory offers or uses internally
#: (docs/planning/ASSISTANT_ANKI_PLAN.md, *The AnkiConnect action inventory*),
#: legacy and v1. ``removeDeckConfigId`` is used only by an Undo but is a
#: wrapper all the same.
INVENTORY = {
    'findNotes', 'notesInfo', 'notesModTime', 'getNoteTags', 'getTags',
    'canAddNotesWithErrorDetail', 'canAddNotes', 'addNote', 'addNotes',
    'updateNoteFields', 'updateNote', 'addTags', 'removeTags', 'updateNoteTags',
    'deleteNotes',
    'findCards', 'cardsInfo', 'cardsToNotes', 'cardsModTime', 'areSuspended', 'areDue',
    'getIntervals', 'getEaseFactors', 'suspend', 'unsuspend', 'changeDeck', 'forgetCards',
    'setDueDate', 'relearnCards', 'setEaseFactors',
    'deckNames', 'deckNamesAndIds', 'getDecks', 'getDeckStats', 'deckNameFromId',
    'getDeckConfig', 'createDeck', 'deleteDecks', 'saveDeckConfig', 'cloneDeckConfigId',
    'setDeckConfigId', 'removeDeckConfigId',
    'modelNames', 'modelNamesAndIds', 'findModelsByName', 'findModelsById', 'modelFieldNames',
    'modelFieldDescriptions', 'modelFieldsOnTemplates', 'modelTemplates', 'modelStyling',
    'modelFieldAdd', 'modelFieldRename', 'modelFieldReposition', 'modelFieldSetDescription',
    'modelFieldSetFont', 'modelFieldSetFontSize', 'updateModelTemplates', 'updateModelStyling',
    'modelTemplateAdd', 'modelTemplateRename', 'modelTemplateReposition',
    'findAndReplaceInModels', 'createModel', 'modelFieldRemove', 'modelTemplateRemove',
    'getMediaFilesNames', 'retrieveMediaFile', 'storeMediaFile', 'deleteMediaFile',
    'getNumCardsReviewedToday', 'getNumCardsReviewedByDay', 'getReviewsOfCards',
    'cardReviews', 'getLatestReviewID', 'getCollectionStatsHTML',
    'guiBrowse', 'guiEditNote', 'guiSelectNote',
    'version', 'apiReflect', 'getActiveProfile', 'multi',
}


def _sent_actions_in_source() -> set:
    """Every action name passed as a literal to ``self.invoke`` in client.py."""
    tree = ast.parse(Path(client_module.__file__).read_text(encoding='utf-8'))
    names = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ('invoke', '_suspension', '_tag_change', '_card_change')
                and node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            names.add(node.args[0].value)
    return names


def test_the_inventory_is_covered():
    covered = {c.action for c in CASES} | {'canAddNotes', 'multi'}
    assert INVENTORY - covered == set()
    assert INVENTORY - _sent_actions_in_source() == set()
    assert client_module.V1_METHODS == {
        'api.describe', 'noteTypes.deleteUnused', 'decks.update',
        # #1203 comment 16652: rescheduling with FSRS
        'collection.get', 'deckPresets.get', 'deckPresets.update', 'operations.get'}


# --------------------------------------------------------- argument checks

class TestArguments:
    def test_reads_with_no_ids_send_nothing(self, anki):
        client = AnkiConnectClient(anki.port)
        for read in (client.notes_info, client.cards_to_notes, client.are_suspended,
                     client.ease_factors, client.decks_of_cards, client.find_models_by_id):
            read([])
        assert anki.requests == []

    @pytest.mark.parametrize('change', [
        lambda c: c.delete_notes([]), lambda c: c.add_tags([], ['x']),
        lambda c: c.add_tags([1], []), lambda c: c.change_deck([], 'D'),
        lambda c: c.forget_cards([]), lambda c: c.relearn_cards([]),
        lambda c: c.set_due_date([], '1'), lambda c: c.delete_decks([]),
        lambda c: c.set_ease_factors([1], [1, 2]), lambda c: c.add_notes([]),
        lambda c: c.update_note(1), lambda c: c.add_tags([1], ['two words']),
        lambda c: c.save_deck_config({'new': {}}), lambda c: c.store_media_file('a', 'text'),
        lambda c: c.add_note({'deckName': 'D', 'modelName': 'Basic', 'fields': {}}),
        lambda c: c.create_model('M', [], [{'Front': 'x', 'Back': ''}]),
        lambda c: c.notes_info('123'), lambda c: c.model_field_add('M', 'F', -1),
    ])
    def test_a_change_with_nothing_to_change_is_refused_before_sending(self, anki, change):
        with pytest.raises(ValueError):
            change(AnkiConnectClient(anki.port))
        assert anki.requests == []

    def test_can_add_notes_falls_back_on_an_older_add_on(self, anki):
        anki.missing_actions.add('canAddNotesWithErrorDetail')
        result = AnkiConnectClient(anki.port).can_add_notes(
            [{'deckName': 'Default', 'modelName': 'Basic', 'fields': {'Front': 'x'}}])
        assert result == [{'canAdd': True, 'error': None}]
        assert anki.actions() == ['canAddNotesWithErrorDetail', 'canAddNotes']

    def test_add_notes_is_refused_whole_when_one_fails(self, anki):
        good = {'deckName': 'Default', 'modelName': 'Basic', 'fields': {'Front': 'x'}}
        bad = {'deckName': 'Nowhere', 'modelName': 'Basic', 'fields': {'Front': 'y'}}
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).add_notes([good, bad])
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED
        assert anki.notes == {}


# ------------------------------------------------------- capability (apiReflect)

class TestCapability:
    def test_missing_actions_reads_apireflect(self, anki):
        anki.missing_actions.add('setDueDate')
        client = AnkiConnectClient(anki.port)
        assert client.missing_actions(['suspend', 'setDueDate']) == ['setDueDate']
        assert anki.requests[-1]['params'] == {
            'scopes': ['actions'], 'actions': ['suspend', 'setDueDate']}

    def test_require_actions_names_what_is_missing(self, anki):
        anki.missing_actions.update({'setDueDate', 'relearnCards'})
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).require_actions(['suspend', 'setDueDate', 'relearnCards'])
        assert exc.value.kind is AnkiErrorKind.ACTION_MISSING
        assert 'setDueDate' in exc.value.detail and 'relearnCards' in exc.value.detail
        assert not exc.value.retryable
        assert exc.value.to_dict()['kind'] == 'action_missing'

    def test_a_missing_action_still_answers_as_anki_does(self, anki):
        anki.missing_actions.add('setDueDate')
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).set_due_date([1], '1')
        # The wire does not guess: an unknown action is Anki refusing. The
        # probe (#1203 Wave 2) uses apiReflect to say "missing" first.
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED
        assert 'unsupported action' in exc.value.detail

    def test_an_add_on_without_the_actions_scope_reports_nothing(self, anki):
        anki.raw_response = b'{"result": {"scopes": []}, "error": null}'
        assert AnkiConnectClient(anki.port).api_reflect() == []

    def test_reflect_without_names_lists_everything(self, anki):
        names = AnkiConnectClient(anki.port).api_reflect()
        assert 'findNotes' in names and 'storeMediaFile' in names
        assert 'params' in anki.requests[-1] and 'actions' not in anki.requests[-1]['params']


# --------------------------------------------------------------- multi

class TestMulti:
    def test_multi_is_not_atomic_and_every_slot_is_answered(self, anki):
        anki.add_note({'Front': 'a'}, note_id=1)
        anki.add_note({'Front': 'b'}, note_id=2)
        anki.add_note({'Front': 'c'}, note_id=3)
        anki.fail_if = lambda action, params: (
            'collection is busy' if params.get('notes') == [2] else None)
        items = AnkiConnectClient(anki.port).multi_items([
            {'action': 'addTags', 'params': {'notes': [n], 'tags': 'WIMI::assistant'}}
            for n in (1, 2, 3)])
        assert [i.ok for i in items] == [True, False, True]
        assert items[1] == MultiItem('addTags', False, None, 'collection is busy')
        # The item after the failure still ran: there is no rollback.
        assert anki.notes[3]['tags'] == ['WIMI::assistant']
        assert anki.notes[2]['tags'] == []

    def test_the_old_multi_still_raises_on_the_first_failed_item(self, anki):
        anki.fail_actions['deckNames'] = 'nope'
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).multi([{'action': 'version'}, {'action': 'deckNames'}])
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED

    def test_a_slot_that_is_not_an_envelope_is_protocol(self, anki):
        anki.raw_response = b'{"result": [6, {"result": 1, "error": null}], "error": null}'
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).multi_items([{'action': 'version'},
                                                      {'action': 'version'}])
        assert exc.value.kind is AnkiErrorKind.PROTOCOL

    def test_a_wrong_count_is_protocol(self, anki):
        anki.raw_response = b'{"result": [{"result": 6, "error": null}], "error": null}'
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).multi_items([{'action': 'version'},
                                                      {'action': 'version'}])
        assert exc.value.kind is AnkiErrorKind.PROTOCOL

    def test_empty_multi_sends_nothing(self, anki):
        assert AnkiConnectClient(anki.port).multi_items([]) == []
        assert anki.requests == []

    def test_a_whole_multi_refused_raises(self, anki):
        anki.fail_actions['multi'] = 'busy'
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).multi_items([{'action': 'version'}])
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED


# --------------------------------------------------------------- the fake

class TestFakeBehaviour:
    def test_delete_decks_without_cards_too_is_refused(self, anki):
        anki.add_note({'Front': 'a'}, deck='Gone', note_id=1)
        client = AnkiConnectClient(anki.port)
        with pytest.raises(AnkiError) as exc:
            client.invoke('deleteDecks', {'decks': ['Gone'], 'cardsToo': False})
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED
        assert 'Gone' in anki.decks and 1 in anki.notes
        client.delete_decks(['Gone'])
        assert 'Gone' not in anki.decks and 1 not in anki.notes

    def test_delete_decks_takes_subdecks(self, anki):
        anki.add_note({'Front': 'a'}, deck='Top::Sub', note_id=1)
        anki.add_deck('Top')
        AnkiConnectClient(anki.port).delete_decks(['Top'])
        assert 'Top::Sub' not in anki.decks

    def test_a_shared_preset_changes_for_every_deck_using_it(self, anki):
        shared = anki.add_preset('Shared')
        anki.add_deck('A', preset_id=shared)
        anki.add_deck('B', preset_id=shared)
        client = AnkiConnectClient(anki.port)
        client.save_deck_config({'id': shared, 'new': {'delays': [2.0]}})
        assert client.deck_config('B')['new']['delays'] == [2.0]
        clone = client.clone_deck_config_id('A only', shared)
        assert client.set_deck_config_id(['A'], clone)
        client.save_deck_config({'id': clone, 'new': {'delays': [9.0]}})
        assert client.deck_config('A')['new']['delays'] == [9.0]
        assert client.deck_config('B')['new']['delays'] == [2.0]
        assert client.remove_deck_config_id(clone)
        assert client.deck_config('A')['id'] == 1

    def test_card_info_follows_the_notes_fields(self, anki):
        nid = anki.add_note({'Front': 'a', 'Back': 'b'})
        cid = anki.notes[nid]['cards'][0]
        client = AnkiConnectClient(anki.port)
        client.update_note_fields(nid, {'Front': 'changed'})
        assert client.cards_info([cid])[0]['fields']['Front']['value'] == 'changed'

    def test_relearning_a_new_card_is_refused(self, anki):
        nid = anki.add_note({'Front': 'a'})
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).relearn_cards(anki.notes[nid]['cards'])
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED

    def test_the_eight_784_knobs_still_work(self, anki):
        anki.add_card(11, note_id=5)
        anki.searches['s'] = [11]
        client = AnkiConnectClient(anki.port)
        assert client.find_cards('s') == [11]
        assert client.cards_info([11])[0]['deckName'] == 'Default'


class TestFailures:
    def test_anki_not_running_is_unavailable(self):
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(_closed_port()).active_profile()
        assert exc.value.kind is AnkiErrorKind.UNAVAILABLE

    def test_anki_stopped_after_starting_is_unavailable(self):
        fake = FakeAnkiConnect().start()
        port = fake.port
        fake.stop()
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(port).deck_names()
        assert exc.value.kind is AnkiErrorKind.UNAVAILABLE

    def test_anki_closing_mid_conversation_is_unavailable(self, anki):
        client = AnkiConnectClient(anki.port)
        assert client.deck_names() == ['Default']
        anki.closed = True
        with pytest.raises(AnkiError) as exc:
            client.deck_names()
        assert exc.value.kind is AnkiErrorKind.UNAVAILABLE
        anki.closed = False
        assert client.deck_names() == ['Default']

    def test_one_slow_action_times_out_and_others_do_not(self, anki):
        anki.delays['getDeckStats'] = 1.0
        client = AnkiConnectClient(anki.port, timeout=0.2)
        with pytest.raises(AnkiError) as exc:
            client.deck_stats(['Default'])
        assert exc.value.kind is AnkiErrorKind.UNAVAILABLE
        assert client.deck_names() == ['Default']

    def test_an_action_error_is_action_failed_with_ankis_text(self, anki):
        anki.fail_actions['addNote'] = 'collection is not available'
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).add_note(
                {'deckName': 'Default', 'modelName': 'Basic', 'fields': {'Front': 'x'}})
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED
        assert 'collection is not available' in exc.value.detail


# --------------------------------------------------------------- API v1

class TestApiV1:
    def test_the_envelope_is_json_rpc_at_api_v1(self, anki):
        client = AnkiConnectClient(anki.port)
        description = client.api_describe()
        assert description['apiMajor'] == 1
        request = anki.v1_requests[-1]
        assert request['jsonrpc'] == '2.0' and request['method'] == 'api.describe'
        assert isinstance(request['id'], int) and 'params' not in request
        assert anki.requests == [], 'v1 must not reach the legacy API'

    def test_it_goes_through_the_same_transport_to_the_v1_path(self):
        seen = []

        def transport(url, body, timeout, max_bytes):
            seen.append((url, json.loads(body)))
            request = json.loads(body)
            return json.dumps({'jsonrpc': '2.0', 'id': request['id'],
                               'result': {'methods': []}}).encode()

        AnkiConnectClient(8765, transport=transport).api_describe()
        assert seen[0][0] == 'http://127.0.0.1:8765/api/v1'

    def test_ids_increase_and_a_mismatch_is_protocol(self, anki):
        client = AnkiConnectClient(anki.port)
        client.api_describe()
        client.api_describe()
        assert [r['id'] for r in anki.v1_requests] == [1, 2]

        def transport(url, body, timeout, max_bytes):
            return b'{"jsonrpc": "2.0", "id": 99, "result": {"methods": []}}'

        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(8765, transport=transport).api_describe()
        assert exc.value.kind is AnkiErrorKind.PROTOCOL

    @pytest.mark.parametrize('reply', [None, b'null', b'{"result": null, "error": null}'])
    def test_an_add_on_without_v1_is_action_missing(self, anki, reply):
        anki.v1 = False
        anki.v1_absent_reply = reply
        client = AnkiConnectClient(anki.port)
        with pytest.raises(AnkiError) as exc:
            client.rename_deck('Default', 'Main')
        assert exc.value.kind is AnkiErrorKind.ACTION_MISSING
        assert client.has_api_v1() is False

    @pytest.mark.parametrize('status', [404, 405])
    def test_a_404_or_405_is_action_missing(self, anki, status):
        anki.v1_http_status = status
        assert AnkiConnectClient(anki.port).has_api_v1() is False

    def test_another_http_status_is_protocol(self, anki):
        anki.v1_http_status = 413
        with pytest.raises(HttpStatusError) as exc:
            AnkiConnectClient(anki.port).api_describe()
        assert exc.value.kind is AnkiErrorKind.PROTOCOL and exc.value.status == 413

    def test_has_api_v1_with_anki_closed_raises(self):
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(_closed_port()).has_api_v1()
        assert exc.value.kind is AnkiErrorKind.UNAVAILABLE

    def test_an_unknown_method_is_action_missing(self, anki):
        anki.missing_actions.add('decks.update')
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).rename_deck('Default', 'Main')
        assert exc.value.kind is AnkiErrorKind.ACTION_MISSING

    def test_an_application_error_is_action_failed(self, anki):
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).rename_deck('Nowhere', 'Main')
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED
        assert 'Deck not found' in exc.value.detail

    def test_only_the_listed_methods_may_be_called(self, anki):
        with pytest.raises(ValueError):
            AnkiConnectClient(anki.port).invoke_v1('collection.undo')
        assert anki.v1_requests == []

    def test_rename_deck(self, anki):
        anki.add_note({'Front': 'a'}, deck='Old::Sub', note_id=1)
        result = AnkiConnectClient(anki.port).rename_deck('Old', 'New')
        assert result['name'] == 'New'
        assert anki.v1_requests[-1]['params'] == {'deck': {'name': 'Old'}, 'name': 'New'}
        assert 'New::Sub' in anki.decks
        assert anki.cards[anki.notes[1]['cards'][0]]['deckName'] == 'New::Sub'

    def test_delete_unused_note_types_reports_each(self, anki):
        anki.add_model('Unused', ['A'], [['C', {'Front': '{{A}}', 'Back': ''}]])
        anki.add_note({'Front': 'a'}, note_id=1)
        items = AnkiConnectClient(anki.port).delete_unused_note_types(['Unused', 'Basic'])
        assert 'result' in items[0] and 'error' in items[1]
        assert 'Unused' not in anki.models and 'Basic' in anki.models
        assert anki.v1_requests[-1]['params'] == {
            'noteTypes': [{'name': 'Unused'}, {'name': 'Basic'}]}

    # -- rescheduling with FSRS (#1203 comment 16652)

    def test_v1_methods_lists_the_available_ones(self, anki):
        client = AnkiConnectClient(anki.port)
        assert 'deckPresets.update' in client.v1_methods()
        anki.missing_actions.add('deckPresets.update')
        assert 'deckPresets.update' not in client.v1_methods()
        anki.v1 = False
        assert client.v1_methods() is None

    def test_a_method_listed_unavailable_is_left_out(self):
        def transport(url, body, timeout, max_bytes):
            return json.dumps({'jsonrpc': '2.0', 'id': json.loads(body)['id'], 'result': {
                'methods': [{'name': 'deckPresets.update', 'available': False,
                             'reason': 'no'}, {'name': 'collection.get'}]}}).encode()

        assert AnkiConnectClient(8765, transport=transport).v1_methods() == {'collection.get'}

    def test_collection_scheduler_and_preset_settings(self, anki):
        client = AnkiConnectClient(anki.port)
        assert client.collection_scheduler() == 'fsrs'
        anki.fsrs = False
        assert client.collection_scheduler() == 'sm2'
        preset = client.deck_preset(1)
        assert preset['settings']['desiredRetention'] == 0.9
        assert anki.v1_requests[-1]['params'] == {'preset': {'id': '1'}}

    def test_update_deck_preset_sends_one_update_and_waits(self, anki):
        anki.operation_polls_running = 2
        slept = []
        result = AnkiConnectClient(anki.port).update_deck_preset(
            1, {'desiredRetention': 0.85}, reschedule_fsrs=True, sleep=slept.append)
        assert result['settings']['desiredRetention'] == 0.85
        updates = [r for r in anki.v1_requests if r['method'] == 'deckPresets.update']
        assert [u['params'] for u in updates] == [{
            'preset': {'id': '1'}, 'settings': {'desiredRetention': 0.85},
            'rescheduleFsrs': True}]
        assert len(slept) == 2
        assert anki.reschedules == [{'preset_id': 1, 'settings': {'desiredRetention': 0.85}}]

    def test_unsupported_capability_in_the_operation_says_so(self, anki):
        anki.fsrs_reschedule = False
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).update_deck_preset(
                1, {'desiredRetention': 0.85}, reschedule_fsrs=True)
        assert exc.value.detail == client_module.FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE
        assert anki.presets[1]['desiredRetention'] == 0.9

    def test_unsupported_capability_at_the_call_says_so(self):
        def transport(url, body, timeout, max_bytes):
            return json.dumps({'jsonrpc': '2.0', 'id': json.loads(body)['id'], 'error': {
                'code': 1006, 'message': 'This Anki release cannot reschedule cards with FSRS.',
                'data': {'type': 'unsupportedCapability'}}}).encode()

        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(8765, transport=transport).update_deck_preset(
                1, {'desiredRetention': 0.85}, reschedule_fsrs=True)
        assert exc.value.detail == client_module.FSRS_RESCHEDULE_UNSUPPORTED_MESSAGE

    def test_an_operation_still_running_past_the_wait_is_action_failed(self, anki):
        anki.operation_polls_running = 1_000
        with pytest.raises(AnkiError) as exc:
            AnkiConnectClient(anki.port).update_deck_preset(
                1, {'desiredRetention': 0.85}, reschedule_fsrs=True, wait_s=0.0,
                sleep=lambda _s: None)
        assert exc.value.kind is AnkiErrorKind.ACTION_FAILED
        assert 'still running' in exc.value.detail

    @pytest.mark.parametrize('method, result', [
        ('api_describe', {'methods': 'all'}),
        ('rename_deck', {'id': '1'}),
        ('delete_unused_note_types', {'items': [{'result': {}}]}),
    ])
    def test_a_malformed_v1_result_is_protocol(self, method, result):
        def transport(url, body, timeout, max_bytes):
            return json.dumps({'jsonrpc': '2.0', 'id': json.loads(body)['id'],
                               'result': result}).encode()

        client = AnkiConnectClient(8765, transport=transport)
        call = {'api_describe': lambda: client.api_describe(),
                'rename_deck': lambda: client.rename_deck('a', 'b'),
                'delete_unused_note_types': lambda: client.delete_unused_note_types(['x'])}
        with pytest.raises(AnkiError) as exc:
            call[method]()
        assert exc.value.kind is AnkiErrorKind.PROTOCOL


# ---------------------------------------------------- rule 5: never sent

class TestNeverSent:
    def test_sync_is_refused_before_sending(self, anki):
        client = AnkiConnectClient(anki.port)
        with pytest.raises(ValueError):
            client.invoke('sync')
        with pytest.raises(ValueError):
            client.multi_items([{'action': 'version'}, {'action': 'sync'}])
        with pytest.raises(ValueError):
            client.multi([{'action': 'sync'}])
        assert anki.requests == []

    @pytest.mark.parametrize('key', ['url', 'path'])
    def test_store_media_file_with_a_url_or_path_is_refused(self, anki, key):
        client = AnkiConnectClient(anki.port)
        params = {'filename': 'a.png', key: '/etc/passwd'}
        with pytest.raises(ValueError):
            client.invoke('storeMediaFile', params)
        with pytest.raises(ValueError):
            client.multi_items([{'action': 'storeMediaFile', 'params': params}])
        assert anki.requests == []

    @pytest.mark.parametrize('kind', ['audio', 'video', 'picture'])
    @pytest.mark.parametrize('source', ['url', 'path'])
    def test_note_attachments_pass_through_unchanged(self, anki, kind, source):
        """Owner on PR #1210, "Drop it": a note's attachments, url or path, are sent as given."""
        attachment = [{source: 'http://example.invalid/a.png' if source == 'url'
                       else '/tmp/a.png', 'filename': 'a.png', 'fields': ['Front']}]
        note = {'deckName': 'Default', 'modelName': 'Basic', 'fields': {'Front': 'x'},
                kind: attachment}
        client = AnkiConnectClient(anki.port)
        client.add_note(note)
        assert anki.requests[-1]['params']['note'][kind] == attachment
        client.add_notes([dict(note, fields={'Front': 'y'})])
        assert anki.requests[-1]['params']['notes'][0][kind] == attachment
        client.can_add_notes([dict(note, fields={'Front': 'z'})])
        assert anki.requests[-1]['params']['notes'][0][kind] == attachment
        nid = next(iter(anki.notes))
        client.update_note_fields(nid, {'Back': 'b'}, **{kind: attachment})
        assert anki.requests[-1]['params']['note'] == {
            'id': nid, 'fields': {'Back': 'b'}, kind: attachment}
        client.invoke('updateNoteFields', {'note': {'id': nid, 'fields': {}, kind: attachment}})
        assert anki.requests[-1]['params']['note'][kind] == attachment
        client.multi_items([{'action': 'addNote', 'params': {
            'note': dict(note, fields={'Front': 'w'})}}])
        # The fake records the multi and then each inner action; read the multi.
        outer = [r for r in anki.requests if r['action'] == 'multi'][-1]
        inner = outer['params']['actions'][0]['params']['note']
        assert inner[kind] == attachment

    def test_a_malformed_attachment_list_is_refused_before_sending(self, anki):
        with pytest.raises(ValueError):
            AnkiConnectClient(anki.port).add_note(
                {'deckName': 'Default', 'modelName': 'Basic', 'fields': {'Front': 'x'},
                 'picture': 'http://example.invalid/a.png'})
        assert anki.requests == []

    def test_nested_multi_is_refused(self):
        with pytest.raises(ValueError):
            check_allowed('multi', {'actions': [{'action': 'multi', 'params': {
                'actions': [{'action': 'sync'}]}}]})

    def test_the_wrapper_sends_bytes_only(self, anki):
        AnkiConnectClient(anki.port).store_media_file('n.png', b'x')
        assert set(anki.requests[-1]['params']) == {'filename', 'data', 'deleteExisting'}


#: The calls that put an action on the wire when given its name first.
_SENDERS = {'invoke', 'check_allowed', '_dispatch'}


def _callee(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', '')


def _offending_calls(source: str) -> list:
    """``sync`` sent, or ``storeMediaFile`` sent a ``url``/``path``, in ``source``.

    Looks at every call whose first argument is a string literal naming an
    action, and at every ``{'action': ...}`` dict literal, which is how a
    ``multi`` item is written.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
                and _callee(node) in _SENDERS):
            action = node.args[0].value
            params = node.args[1] if len(node.args) > 1 else None
        elif isinstance(node, ast.Dict):
            keys = [k.value if isinstance(k, ast.Constant) else None for k in node.keys]
            if 'action' not in keys:
                continue
            value = node.values[keys.index('action')]
            if not isinstance(value, ast.Constant):
                continue
            action = value.value
            params = node.values[keys.index('params')] if 'params' in keys else None
        else:
            continue
        if action == 'sync':
            found.append(f'line {node.lineno}: sync')
        if action == 'storeMediaFile' and isinstance(params, ast.Dict):
            keys = {k.value for k in params.keys if isinstance(k, ast.Constant)}
            if keys & {'url', 'path'}:
                found.append(f'line {node.lineno}: storeMediaFile with ' + ', '.join(
                    sorted(keys & {'url', 'path'})))
    return found


def test_no_source_sends_sync_or_a_media_url_or_path():
    offenders = []
    for path in sorted((REPO / 'src').rglob('*.py')):
        for hit in _offending_calls(path.read_text(encoding='utf-8')):
            offenders.append(f'{path.relative_to(REPO)} {hit}')
    assert offenders == []


@pytest.mark.parametrize('planted', [
    "client.invoke('sync')",
    "client.multi([{'action': 'sync'}])",
    "client.invoke('storeMediaFile', {'filename': 'a', 'url': 'http://x'})",
    "client.multi_items([{'action': 'storeMediaFile', 'params': {'path': '/a'}}])",
])
def test_the_sweep_can_fail(planted):
    """Control: each shape the sweep looks for is found when it is there."""
    assert _offending_calls(planted)


@pytest.mark.parametrize('allowed', [
    "client.invoke('addNote', {'note': {'picture': [{'url': 'http://x'}]}})",
    "client.multi([{'action': 'updateNoteFields', 'params': {'note': {'audio': [{'path': '/a'}]}}}])",
    "client.invoke('addNotes', {'notes': [{'video': [{'url': 'http://x', 'path': '/a'}]}]})",
])
def test_the_sweep_does_not_flag_note_attachments(allowed):
    """Owner on PR #1210, "Drop it": a note's attachments with a url or path are allowed."""
    assert _offending_calls(allowed) == []