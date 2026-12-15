"""Regression: a refusal WIMI makes itself is not worded as "Could not reach Anki" (#951).

``startAnkiJob`` refuses some requests in-process, before any job starts and
so before Anki is contacted: no search template, a question id that cannot be
searched, cards that are not this entry's, Anki switched off. Those came back
as a bare error with no ``kind``, and the panel's ``problem()`` fell through
to *"Could not reach Anki: ..."*, blaming Anki for WIMI's own check.

Owner, 2026-11-11: WIMI's own refusals are worded as WIMI's; "Could not reach
Anki" stays for real transport failures. ``api.runAnkiJob`` now marks any
error from the start step ``kind = 'local'`` (the start never contacts Anki,
so that is true of every such error), and ``problem()`` words it.

The refusal is reached the way the issue names it: a Suspend press naming a
card that is not this entry's. The fake records every request, so the test
also proves Anki was never asked.
"""
from __future__ import annotations

import pytest

from _helpers.anki_entry import enable_anki, expand, open_entry, seed, status, stock, wait_for_cards
from _helpers.anki_settings import poll_true
from tests._fake_ankiconnect import FakeAnkiConnect
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

BUTTON = '#anki-cards .anki-card[data-card-id="101"] button[data-focus-key="suspension:101"]'


@pytest.mark.slow
@pytest.mark.regression
def test_a_refusal_wimi_makes_itself_is_worded_as_wimis(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    world = seed(wimi_session.user.db)
    with FakeAnkiConnect() as anki:
        stock(anki)
        enable_anki(wimi_page, anki.port)
        open_entry(wimi_page, world['entry'].id)
        wait_for_cards(wimi_page, 2)
        assert poll_true(wimi_page, "document.getElementById('anki-status').textContent"
                                    " === 'Up to date with Anki.'"), status(wimi_page)
        expand(wimi_page, 101)
        assert poll_true(wimi_page, "Array.from(document.querySelectorAll('#anki-cards .anki-card"
                                    "[data-card-id=\"101\"] .anki-thumb img'))"
                                    ".every(i => i.getAttribute('src') !== null)"), status(wimi_page)
        anki.requests.clear()

        # A card id this entry's match never found: startAnkiJob refuses it.
        wimi_page.eval_js(f"document.querySelector('{BUTTON}').dataset.cardIds = '99999'")
        wimi_page.locator(css=BUTTON).click()
        assert poll_true(wimi_page, "document.getElementById('anki-status').textContent"
                                    ".includes(\"not this entry's\")"), status(wimi_page)

        text = wimi_page.eval_js("document.getElementById('anki-status').textContent")
        assert not text.startswith('Could not reach Anki'), (
            f"WIMI's own refusal was worded as a failure to reach Anki: {text!r}")
        assert text.startswith('WIMI could not ask Anki: '), text
        assert anki.actions() == [], f'Anki was contacted for a refused request: {anki.actions()}'
