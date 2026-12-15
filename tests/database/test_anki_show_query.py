"""Where *Show in Anki* points for one assistant change (#1203 Wave 6).

``database.anki_show.show_in_anki_query`` is pure: one case per kind of
change, and the cases that must offer nothing (#174: no control that cannot
work), because the Assistant changes page draws the button from it.
"""
from __future__ import annotations

import pytest

from database.anki_show import MAX_IDS, show_in_anki_query

pytestmark = pytest.mark.unit


@pytest.mark.parametrize('op', ['anki.suspend_cards', 'anki.unsuspend_cards',
                                'anki.move_cards', 'anki.forget_cards',
                                'anki.set_due_date', 'anki.relearn_cards',
                                'anki.set_ease_factors'])
def test_a_card_change_shows_its_cards(op):
    assert show_in_anki_query(op, 'applied', {'card_ids': [11, 12]}, {}) == 'cid:11,12'


def test_a_note_change_shows_its_notes():
    assert show_in_anki_query('anki.tag_notes', 'applied', {'note_ids': [5, 6]}, {}) == 'nid:5,6'
    assert show_in_anki_query('anki.update_note', 'pending', {'note_id': 5}, None) == 'nid:5'
    assert show_in_anki_query('anki.add_image_to_note', 'failed', {'note_id': 7}, None) == 'nid:7'


def test_added_notes_show_only_once_made_and_not_after_their_undo():
    payload = {'notes': [{'fields': {}}, {'fields': {}}]}
    assert show_in_anki_query('anki.add_notes', 'applied', payload,
                              {'notes': [41, None, 42]}) == 'nid:41,42'
    assert show_in_anki_query('anki.add_notes', 'pending', payload, None) is None
    assert show_in_anki_query('anki.add_notes', 'undone', payload, {'notes': [41]}) is None
    assert show_in_anki_query('anki.add_notes', 'applied', payload, {'notes': []}) is None


def test_a_deletion_that_was_made_offers_nothing():
    assert show_in_anki_query('anki.delete_notes', 'applied', {'note_ids': [5]}, {}) is None
    assert show_in_anki_query('anki.delete_deck', 'applied', {'deck': 'A'}, {}) is None
    assert show_in_anki_query('anki.delete_note_type', 'applied', {'note_type': 'B'}, {}) is None
    # Not made yet: the student may look before answering.
    assert show_in_anki_query('anki.delete_notes', 'pending', {'note_ids': [5]}, None) == 'nid:5'
    assert show_in_anki_query('anki.delete_deck', 'pending', {'deck': 'A'}, None) == 'deck:"A"'


def test_a_deck_is_searched_by_its_name_the_new_one_once_renamed():
    assert show_in_anki_query('anki.create_deck', 'applied', {'deck': 'A::B'}, {}) == 'deck:"A::B"'
    assert show_in_anki_query('anki.create_deck', 'pending', {'deck': 'A'}, None) is None
    assert show_in_anki_query('anki.rename_deck', 'applied', {'deck': 'Old', 'new_name': 'New'},
                              {'new_name': 'New'}) == 'deck:"New"'
    assert show_in_anki_query('anki.rename_deck', 'stale', {'deck': 'Old', 'new_name': 'New'},
                              None) == 'deck:"Old"'
    assert show_in_anki_query('anki.set_deck_options', 'applied',
                              {'deck': 'Cardio', 'changes': {}}, {}) == 'deck:"Cardio"'


def test_a_name_is_escaped_as_anki_reads_it():
    """``*`` and ``_`` are wildcards in a deck or note search, and a quote
    would end the name early: each is escaped, so the search names exactly
    the deck the change touched."""
    assert (show_in_anki_query('anki.set_deck_options', 'applied',
                               {'deck': 'A_"b"*\\c', 'changes': {}}, {})
            == 'deck:"A\\_\\"b\\"\\*\\\\c"')


def test_a_note_type_is_searched_by_its_name():
    assert show_in_anki_query('anki.edit_note_type', 'applied',
                              {'note_type': 'Basic', 'edit': {}}, {}) == 'note:"Basic"'
    assert show_in_anki_query('anki.create_note_type', 'applied',
                              {'note_type': 'Mine'}, {}) == 'note:"Mine"'
    assert show_in_anki_query('anki.create_note_type', 'pending', {'note_type': 'Mine'}, None) is None


@pytest.mark.parametrize('op,status,payload', [
    ('anki.set_card_verdict', 'applied', {'entry_id': 1, 'card_id': 11}),  # a WIMI change (Q14)
    ('anki.delete_media_file', 'pending', {'filename': 'x.png'}),          # not searchable
    ('anki.suspend_cards', 'rejected', {'card_ids': [11]}),                  # turned down
    ('entry.create', 'applied', {'card_ids': [11]}),                         # not Anki at all
    ('anki.suspend_cards', 'applied', {'card_ids': []}),                     # nothing named
    ('anki.set_deck_options', 'applied', {'deck': '  '}),                    # no name
])
def test_nothing_to_show(op, status, payload):
    assert show_in_anki_query(op, status, payload, {}) is None


def test_a_huge_change_names_at_most_max_ids():
    ids = list(range(1, MAX_IDS + 50))
    query = show_in_anki_query('anki.suspend_cards', 'applied', {'card_ids': ids}, {})
    assert query.count(',') == MAX_IDS - 1


def test_ids_that_are_not_ids_are_left_out():
    assert show_in_anki_query('anki.suspend_cards', 'applied',
                              {'card_ids': [True, 0, -3, '7', 9, 9]}, {}) == 'cid:9'
