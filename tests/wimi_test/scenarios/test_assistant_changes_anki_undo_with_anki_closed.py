"""#1203 Wave 6: Undo of an assistant's change in Anki, pressed while Anki
is closed, says so and leaves the change as it was.

Undo of an Anki change is a job on WIMI's Anki worker (plan, *Design 3*).
With Anki not answering, the job undoes nothing and its sentence, *"Nothing
was undone: Anki is not open. Open Anki, then press Undo again."*, stays on
the card. The change stays applied, its card keeps its Undo (so the student
can press it again once Anki is open), and the card in Anki is untouched.

Against the fake AnkiConnect only: the change is filed over stdio and
accepted through the app while the fake answers; then the fake is stopped,
which is Anki not running.

Mutation check, run and red: drop the job's error line from
proposal_cards.js (``remoteLines``).
"""
from __future__ import annotations

import pytest

from app.anki.assistant_changes import UNDO_ANKI_CLOSED_MESSAGE
from tests._fake_ankiconnect import FakeAnkiConnect
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.anki_assistant import (accept_through_the_app, actions_of, card_css,
                                     file_stdio, open_changes, status_of, switch_on)
from _helpers.anki_settings import poll


@pytest.mark.slow
@pytest.mark.regression
def test_an_undo_with_anki_closed_says_so_and_leaves_the_card_as_it_was(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    with FakeAnkiConnect() as anki:
        anki.add_deck('Cardiology')
        anki.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                      note_id=1001, queue=2, type=2)
        cid = anki.notes[1001]['cards'][0]
        switch_on(wimi_session, wimi_page, anki.port)
        pid = file_stdio(wimi_session, 'anki.suspend_cards', {'card_ids': [cid]})
        accept_through_the_app(wimi_page, wimi_session, pid)
        assert anki.cards[cid]['queue'] == -1

        open_changes(wimi_page)
        card = card_css(pid)
        assert actions_of(wimi_page, pid) == ['undo-change', 'show-in-anki']

        anki.stop()  # Anki is closed
        requests_before = len(anki.requests)
        wimi_page.locator(css=f'{card} [data-action="undo-change"]').click()

        error = f"document.querySelector('{card} [data-testid=\"proposal-remote-error\"]')"
        assert poll(wimi_page, f"{error} && {error}.textContent", UNDO_ANKI_CLOSED_MESSAGE,
                    timeout_ms=20000) == UNDO_ANKI_CLOSED_MESSAGE, \
            wimi_page.eval_js(f"document.querySelector('{card}').innerText")
        assert wimi_page.eval_js(f"{error}.dataset.state") == 'undo-refused'

        # The card as it was: applied, Undo still offered, nothing under way.
        assert wimi_page.eval_js(f"document.querySelector('{card}').dataset.status") == 'applied'
        assert actions_of(wimi_page, pid) == ['undo-change', 'show-in-anki']
        assert not wimi_page.eval_js(
            f"!!document.querySelector('{card} [data-testid=\"proposal-progress\"]')")
        assert status_of(db, pid) == 'applied'
        # And in Anki: nothing reached it, and the card is still suspended.
        assert len(anki.requests) == requests_before
        assert anki.cards[cid]['queue'] == -1
