"""Regression: proposals in one-row-per-note mode are counted and answered per note (#952).

With *Show cards on an entry: one combined row per note*, proposals were
still worked out and worded per card while the rows are per note:

- the note said *"2 cards mention ..., so WIMI marked them below"* over one
  marked row;
- whether the proposals "narrow the list" was judged by cards, so the
  confident wording could sit over a list where most rows were marked;
- a note's strip carried only its FIRST proposed card, so *Not for this
  entry* set aside one card, the note's other proposal stayed live, and the
  strip came straight back.

Owner, 2026-11-11: in note mode the note says "notes", narrowing is judged by
notes, and a note's strip answers every proposed card in it. Card mode is
unchanged and is pinned by test_entry_detail_anki_proposals.py.
"""
from __future__ import annotations

import pytest

from _helpers.anki_entry import TPL, enable_anki, open_entry, status, wait_for_cards
from _helpers.anki_settings import poll, poll_true
from tests._fake_ankiconnect import FakeAnkiConnect
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

PROPOSALS = "document.querySelectorAll('#anki-cards .anki-proposal').length"
NOTE_TEXT = "(document.querySelector('.anki-proposals-note') || {}).textContent || ''"
# Real-size ids (ms timestamps), as test_entry_detail_anki_proposals.py explains.
C = [1700000000101 + i for i in range(8)]


def _seed(db) -> int:
    exam = db.create_exam_context(exam_name='Step X')
    bank = db.create_question_source(source_name='Bank', exam_context='Step X')
    db.anki_add_template(exam.id, bank.id, TPL)
    subject = db.create_subject_node('Step X', 'Aortic dissection', 'System')
    db.create_subject_alias(subject.id, 'Step X', 'Tearing aorta')
    session = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                       total_incorrect=1, question_source_id=bank.id)
    entry = db.create_question_entry(session.id, 'A', 'B', question_id='7',
                                     primary_subject_ids=[subject.id])
    db.update_preferences(anki_display_mode='note')
    return entry.id


def _card(anki, cid, note, front):
    """Cards of one note share its fields in Anki, and WIMI caches fields per
    note, so every card of a note gets the same front here."""
    anki.add_card(cid, note_id=note, deckName='Deck A',
                  fields={'Front': {'value': front, 'order': 0}})


@pytest.mark.slow
@pytest.mark.regression
def test_a_note_with_two_proposed_cards_is_one_strip_answered_whole(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Note 10 has two cards (a forward and a reverse), both proposed; four
    other notes hold none. By cards the page said "2 cards", over one row."""
    entry_id = _seed(wimi_session.user.db)
    with FakeAnkiConnect() as anki:
        anki.searches['tag:Bank::7'] = C[:6]
        _card(anki, C[0], 10, 'Aortic dissection: tearing pain')
        _card(anki, C[1], 10, 'Aortic dissection: tearing pain')
        for i, (note, front) in enumerate([(11, 'Renal physiology'), (12, 'Nephron anatomy'),
                                           (13, 'Acid-base balance'), (14, 'Potassium')]):
            _card(anki, C[2 + i], note, front)
        enable_anki(wimi_page, anki.port)
        open_entry(wimi_page, entry_id)
        wait_for_cards(wimi_page, 5)          # five rows: one per note
        assert poll(wimi_page, PROPOSALS, 1) == 1, status(wimi_page)

        note = wimi_page.eval_js(NOTE_TEXT)
        assert note.startswith('One note mentions '), note
        assert 'cards mention' not in note, note
        strip = wimi_page.eval_js("document.querySelector('#anki-cards .anki-proposal').innerText")
        assert strip.count('Aortic dissection (subject)') == 1, strip
        ids = wimi_page.eval_js("document.querySelector('.anki-proposal [data-action=\"set-aside\"]')"
                                ".dataset.cardIds")
        assert sorted(int(x) for x in ids.split(',')) == [C[0], C[1]], ids
        anki.requests.clear()

        wimi_page.locator(css='.anki-proposal button[data-action="set-aside"]').click()
        assert poll_true(wimi_page, "document.getElementById('anki-status').textContent"
                                    " === 'Set aside for this entry.'"), status(wimi_page)
        assert wimi_page.eval_js(PROPOSALS) == 0, (
            "the note's other proposed card is still proposed, so the strip came back")
        assert anki.actions() == [], f'an answer reached Anki: {anki.actions()}'


@pytest.mark.slow
@pytest.mark.regression
def test_narrowing_is_judged_by_notes(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Two proposed cards of eight narrow by cards (2 of 8), but they are two of
    only three notes, the third holding six cards, which narrows nothing."""
    entry_id = _seed(wimi_session.user.db)
    with FakeAnkiConnect() as anki:
        anki.searches['tag:Bank::7'] = C
        _card(anki, C[0], 10, 'Aortic dissection: tearing pain')
        _card(anki, C[1], 11, 'A tearing aorta on imaging')
        for cid in C[2:]:
            _card(anki, cid, 12, 'Renal physiology')
        enable_anki(wimi_page, anki.port)
        open_entry(wimi_page, entry_id)
        wait_for_cards(wimi_page, 3)
        assert poll_true(wimi_page, "document.querySelector('.anki-proposals-weak') !== null"), \
            f'judged by cards, not notes: {wimi_page.eval_js(NOTE_TEXT)!r}'
    note = wimi_page.eval_js(NOTE_TEXT)
    assert note.startswith('2 of 3 notes mention'), note
    assert 'Open a note' in note, note
    assert wimi_page.eval_js(PROPOSALS) == 0
