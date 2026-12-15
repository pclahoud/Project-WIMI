"""#1203 Wave 6: a change in Anki filed over stdio is accepted on the
Assistant changes page, made by WIMI's own Anki worker, undone, and shown in
Anki.

A stdio server has no window and nothing can be asked there, so every change
it files waits in WIMI (#1117), and WIMI's Anki worker makes it when the
student presses Accept (plan, *Design 8*). Filed from this process through
``propose_remote`` on a stdio context, against the fake AnkiConnect only.

With real, hit-tested clicks, and Anki made slow on purpose so each job is
seen under way:

* the waiting card has Accept, Reject and *Show in Anki*, and no
  "cannot be undone" warning (a suspend can be undone);
* Accept: the card says WIMI is making the change in Anki, with no Accept
  or Reject while it is under way, then moves to the history as applied, and
  the card in Anki is suspended;
* *Show in Anki* opens Anki's browser (``guiBrowse``) at ``cid:<card>`` and
  the page says so;
* *Undo this change*: the card says WIMI is undoing it in Anki, with no
  second Undo, then says it was undone, and the card in Anki is back in
  review.

Mutation check, run and red: keep Accept on an in-flight card (drop the
``in_flight`` branch in proposal_cards.js) fails at "Accept offered again
mid-change".
"""
from __future__ import annotations

import pytest

from tests._fake_ankiconnect import FakeAnkiConnect
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.anki_assistant import (actions_of, card_css, file_stdio, open_changes,
                                     status_of, switch_on)
from _helpers.anki_settings import poll, poll_true

STATUS = "document.getElementById('proposals-status').textContent"


def _progress(pid: int, state: str) -> str:
    return (f"!!document.querySelector('{card_css(pid)} "
            f"[data-testid=\"proposal-progress\"][data-state=\"{state}\"]')")


@pytest.mark.slow
@pytest.mark.regression
def test_a_stdio_anki_change_is_accepted_made_shown_and_undone(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    with FakeAnkiConnect() as anki:
        anki.add_deck('Cardiology')
        anki.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                      note_id=1001, queue=2, type=2)
        cid = anki.notes[1001]['cards'][0]
        switch_on(wimi_session, wimi_page, anki.port)
        pid = file_stdio(wimi_session, 'anki.suspend_cards', {'card_ids': [cid]})

        open_changes(wimi_page)
        card = card_css(pid)
        assert wimi_page.eval_js(f"document.querySelector('{card}')"
                                 ".closest('.proposals-section').dataset.section") == 'waiting'
        assert actions_of(wimi_page, pid) == ['accept', 'reject', 'show-in-anki']
        assert not wimi_page.eval_js(
            f"!!document.querySelector('{card} [data-testid=\"proposal-irreversible\"]')")

        # Accept, with Anki slow, so the change is seen under way.
        anki.delays['multi'] = 2.0
        wimi_page.locator(css=f'{card} [data-action="accept"]').click()
        assert poll_true(wimi_page, _progress(pid, 'in-flight')), \
            f'the card never said the change was under way: {wimi_page.eval_js(STATUS)!r}'
        assert actions_of(wimi_page, pid) == ['show-in-anki'], 'Accept offered again mid-change'
        assert poll(wimi_page, f"document.querySelector('{card}').dataset.status",
                    'applied', timeout_ms=20000) == 'applied', status_of(db, pid)
        anki.delays.clear()
        assert anki.cards[cid]['queue'] == -1
        assert wimi_page.eval_js(f"document.querySelector('{card}')"
                                 ".closest('.proposals-section').dataset.section") == 'history'
        assert actions_of(wimi_page, pid) == ['undo-change', 'show-in-anki']

        # Show in Anki: Anki's browser, at the card, and nothing else sent.
        anki.requests.clear()
        wimi_page.locator(css=f'{card} [data-action="show-in-anki"]').click()
        assert poll(wimi_page, STATUS, "Shown in Anki's browser.") == "Shown in Anki's browser."
        assert [r['params']['query'] for r in anki.requests
                if r.get('action') == 'guiBrowse'] == [f'cid:{cid}']
        assert anki.actions() == ['guiBrowse']

        # Undo, with Anki slow again: the Undo is seen under way.
        anki.delays['cardsInfo'] = 2.0
        wimi_page.locator(css=f'{card} [data-action="undo-change"]').click()
        assert poll_true(wimi_page, _progress(pid, 'undoing')), \
            f'the card never said the Undo was under way: {wimi_page.eval_js(STATUS)!r}'
        assert 'undo-change' not in actions_of(wimi_page, pid), 'a second Undo mid-undo'
        assert poll(wimi_page, f"document.querySelector('{card}').dataset.status",
                    'undone', timeout_ms=20000) == 'undone', status_of(db, pid)
        assert anki.cards[cid]['queue'] == 2
        assert 'Applied, then undone' in wimi_page.eval_js(
            f"document.querySelector('{card} .proposal-state').textContent")
