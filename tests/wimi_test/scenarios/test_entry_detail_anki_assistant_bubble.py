"""#1203 Wave 6: the entry page's Anki panel marks a card an assistant
changed in Anki, and its bubble's Undo undoes it in Anki.

Plan, *Design 4.2*: the panel draws assistant_mark.js's *Entered by the AI
assistant* on a cached card the assistant touched, when that card is one of
the entry's matches, and the bubble's Undo calls the undo slot. An Anki
change's ``can_undo`` is null (whether Anki still holds what it left needs
Anki), so the bubble offers Undo, which is a job: the bubble says WIMI is
undoing it in Anki, then what Anki answered.

The suspend is filed over stdio and accepted through the app, against the
fake AnkiConnect only; the Undo is a real, hit-tested click on the bubble.

Mutation checks, each run and red: never read the marks in
anki_stats_panel.js (``loadMarks``); offer Undo only when ``can_undo`` is
true in assistant_mark.js.
"""
from __future__ import annotations

import pytest

from tests._fake_ankiconnect import FakeAnkiConnect
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.anki_assistant import accept_through_the_app, file_stdio, status_of, switch_on
from _helpers.anki_entry import open_entry, seed, stock, wait_for_cards
from _helpers.anki_settings import poll_true

ROW = '#anki-cards .anki-card[data-card-id="101"]'
OTHER = '#anki-cards .anki-card[data-card-id="102"]'
BUBBLE = f'{ROW} .assistant-mark'
PANEL_STATUS = "document.getElementById('anki-status').textContent"


@pytest.mark.slow
@pytest.mark.regression
def test_an_assistant_suspend_is_marked_on_its_card_and_undone_from_the_bubble(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = seed(db)
    with FakeAnkiConnect() as anki:
        stock(anki)
        # The suspend tags the card's note WIMI::assistant (owner's R2-Q3), so
        # the note the stock cards belong to exists in the fake's collection.
        anki.notes[10] = {'noteId': 10, 'modelName': 'Basic', 'tags': [], 'cards': [101, 102],
                          'fields': {'Front': {'value': 'The aorta', 'order': 0},
                                     'Back': {'value': 'Largest artery', 'order': 1}},
                          'mod': 0, 'profile': anki.profile}
        switch_on(wimi_session, wimi_page, anki.port)
        pid = file_stdio(wimi_session, 'anki.suspend_cards', {'card_ids': [101]})
        accept_through_the_app(wimi_page, wimi_session, pid)
        assert anki.cards[101]['queue'] == -1

        open_entry(wimi_page, world['entry'].id)
        wait_for_cards(wimi_page, 2)
        assert poll_true(wimi_page, f"!!document.querySelector('{BUBBLE}')"), \
            wimi_page.eval_js(PANEL_STATUS)
        assert wimi_page.eval_js(
            f"document.querySelector('{BUBBLE} .assistant-mark-text').textContent"
        ) == 'Entered by the AI assistant'
        assert wimi_page.eval_js(f"document.querySelector('{BUBBLE}').dataset.proposalId") \
            == str(pid)
        assert not wimi_page.eval_js(f"!!document.querySelector('{OTHER} .assistant-mark')"), \
            'a card the assistant did not touch is marked'
        assert 'Suspended' in wimi_page.eval_js(
            f"document.querySelector('{ROW} .anki-card-head').innerText")

        wimi_page.locator(css=f'{BUBBLE} [data-testid="assistant-mark-undo"]').click()
        for _ in range(200):
            if status_of(db, pid) == 'undone':
                break
            wimi_page.wait_for_timeout(100)
        assert status_of(db, pid) == 'undone', wimi_page.eval_js(PANEL_STATUS)
        assert anki.cards[101]['queue'] == 2
        # The change is gone, and its bubble with it.
        assert poll_true(wimi_page, f"!document.querySelector('{BUBBLE}')"), \
            'the bubble stayed after its change was undone'
