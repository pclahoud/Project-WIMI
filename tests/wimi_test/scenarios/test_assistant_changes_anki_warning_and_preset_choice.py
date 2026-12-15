"""#1203 Wave 6: an irreversible Anki change says so, and a shared preset's
change lets the student choose which decks it changes.

Two changes filed over stdio, both of which ask first (owner's Q1, Q2):

* deleting a deck, which WIMI cannot undo: its card carries *"This cannot
  be undone from WIMI."* above Accept, and once accepted it has no Undo and
  still says so (and no *Show in Anki*: the deck is gone);
* changing deck options a preset shares with two other decks (Q4): the card
  asks *Which decks does this change?* with "Only Cardiology" chosen by
  default. The student chooses "Every deck using these options" and accepts,
  and the shared preset itself changes in Anki.

The choice is made by setting the select's value and firing its ``input``
and ``change`` events from the page; Accept is a real, hit-tested click.
Against the fake AnkiConnect only.

Mutation check, run and red: drop the warning line from proposal_cards.js
(``remoteLines``).
"""
from __future__ import annotations

import pytest

from database.proposal_ops import IRREVERSIBLE_TEXT
from tests._fake_ankiconnect import FakeAnkiConnect
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.anki_assistant import (actions_of, card_css, file_stdio, open_changes,
                                     status_of, switch_on)
from _helpers.anki_settings import poll


@pytest.mark.slow
@pytest.mark.regression
def test_the_irreversible_warning_and_the_shared_preset_choice(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    with FakeAnkiConnect() as anki:
        shared = anki.add_preset('Shared')
        for deck in ('Cardiology', 'Renal', 'Neuro'):
            anki.add_deck(deck, preset_id=shared)
        anki.add_deck('Old stuff')
        switch_on(wimi_session, wimi_page, anki.port)
        delete = file_stdio(wimi_session, 'anki.delete_deck', {'deck': 'Old stuff'})
        options = file_stdio(wimi_session, 'anki.set_deck_options',
                             {'deck': 'Cardiology', 'changes': {'new.delays': [2.0]}})

        open_changes(wimi_page)

        # -- the irreversible deck delete -----------------------------------------------
        card = card_css(delete)
        shape = wimi_page.eval_js(f"""(() => {{
            const card = document.querySelector('{card}');
            const warning = card.querySelector('[data-testid="proposal-irreversible"]');
            const accept = card.querySelector('[data-action="accept"]');
            return {{
                warning: warning && warning.textContent,
                above: !!(warning && accept &&
                    (warning.compareDocumentPosition(accept) & Node.DOCUMENT_POSITION_FOLLOWING)),
            }};
        }})()""")
        assert shape == {'warning': IRREVERSIBLE_TEXT, 'above': True}, shape
        wimi_page.locator(css=f'{card} [data-action="accept"]').click()
        assert poll(wimi_page, f"document.querySelector('{card}').dataset.status",
                    'applied', timeout_ms=20000) == 'applied', status_of(db, delete)
        assert 'Old stuff' not in anki.decks
        assert actions_of(wimi_page, delete) == [], 'an irreversible change offered Undo'
        assert wimi_page.eval_js(
            f"document.querySelector('{card} [data-testid=\"proposal-irreversible\"]')"
            ".textContent") == IRREVERSIBLE_TEXT

        # -- the shared preset's choice -----------------------------------------------------
        card = card_css(options)
        select = f"document.querySelector('{card} select[data-field-key=\"scope\"]')"
        assert wimi_page.eval_js(f"{select}.value") == 'this_deck'
        labels = wimi_page.eval_js(f"[...{select}.options].map(o => o.textContent)")
        assert labels[0].startswith('Only Cardiology'), labels
        assert labels[1].startswith('Every deck using these options'), labels
        wimi_page.eval_js(f"(() => {{ const s = {select}; s.value = 'every_deck';"
                          " s.dispatchEvent(new Event('input', {bubbles: true}));"
                          " s.dispatchEvent(new Event('change', {bubbles: true})); })()")
        wimi_page.locator(css=f'{card} [data-action="accept"]').click()
        assert poll(wimi_page, f"document.querySelector('{card}').dataset.status",
                    'applied', timeout_ms=20000) == 'applied', status_of(db, options)
        assert anki.deck_presets['Cardiology'] == shared, 'a copy was made: the choice was lost'
        assert anki.presets[shared]['new']['delays'] == [2.0]
