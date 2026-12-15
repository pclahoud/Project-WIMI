"""#1077 change 3: Review proposals opens a dialog over the page in view.

Owner, 2026-11-21: "Review proposals opens a dialog over whatever page is
open, with the same cards, Accept, Reject and Undo. The page stays for
history."

The student presses Review proposals in the panel (a hit-tested click in
the panel's own view) while Settings is in the main view. The main view
must stay on Settings and show a dialog -- a named ``role=dialog`` with
``aria-modal``, the cards inside -- loaded on demand, since Settings links
none of the cards' files. Accepting a card there applies it, Undo reverses
it, and Escape closes the dialog leaving Settings where it was. The
operation is a test one (``database.proposal_test_ops``), registered in
this process and in the --test-mode app, as in
``test_assistant_proposals_review.py``.
"""
from __future__ import annotations

import pytest

from database.proposal_test_ops import register_test_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_poll
from _helpers.w114_form_ready import poll

DIALOG = "document.querySelector('[data-testid=proposals-dialog] [role=dialog]')"


@pytest.fixture(autouse=True)
def _ops():
    register_test_ops()


def _source(db, name):
    return db.fetchone("SELECT * FROM question_sources WHERE source_name = ?", (name,))


@pytest.mark.slow
@pytest.mark.regression
def test_the_dialog_opens_over_settings_and_accepts_there(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    pid = filed["proposal_id"]

    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && !document.querySelector('[data-page-gated][inert]')")
    wimi_page.eval_js("window.__stillHere = 1; true")
    assert wimi_page.eval_js("typeof window.ProposalCards") == "undefined", (
        "Settings must not already carry the cards, or this proves nothing about loading them")
    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')")
            tab_click(tab, "#assistant-review")
            card = f"[data-testid=proposals-dialog] [data-proposal-id=\"{pid}\"]"
            assert poll(wimi_page, f"!!document.querySelector('{card}')", timeout_ms=20000), (
                "no dialog with the card appeared over Settings")
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")

    assert wimi_page.eval_js("window.__stillHere === 1"), "the main view navigated away"
    shape = wimi_page.eval_js(f"""(() => {{
        const d = {DIALOG};
        const title = document.getElementById(d.getAttribute('aria-labelledby'));
        return {{ modal: d.getAttribute('aria-modal'), title: title && title.textContent,
                  tag: title && title.tagName, surface: d.hasAttribute('data-modal-surface'),
                  all: d.querySelector('[data-testid=proposals-dialog-all]').getAttribute('href'),
                  inside: d.contains(document.activeElement) }};
    }})()""")
    # The title read "Assistant proposals" until #1117 Wave 5.
    assert shape == {"modal": "true", "title": "Assistant changes", "tag": "H2",
                     "surface": True, "all": "assistant_proposals.html",
                     "inside": True}, shape

    card = f'[data-testid=proposals-dialog] [data-proposal-id="{pid}"]'
    wimi_page.locator(css=f"{card} [data-action=\"accept\"]").click()
    assert poll(wimi_page, f"document.querySelector('{card}').dataset.status === 'applied'",
                timeout_ms=15000), "the card did not show accepted"
    assert _source(db, "UWorld") is not None

    wimi_page.locator(css='[data-testid=proposals-dialog] [data-action="undo-batch"]').click()
    assert poll(wimi_page, "(document.querySelector('[data-testid=proposals-dialog]"
                " .proposals-status') || {}).textContent === 'Undid 1 change.'",
                timeout_ms=15000)
    assert not _source(db, "UWorld")["is_active"]

    wimi_page.eval_js(f"{DIALOG}.dispatchEvent(new KeyboardEvent('keydown',"
                      " {key: 'Escape', bubbles: true})); true")
    assert poll(wimi_page, "!document.querySelector('[data-testid=proposals-dialog]')")
    assert wimi_page.eval_js("window.__stillHere === 1 && location.pathname.endsWith('settings.html')")


@pytest.mark.slow
@pytest.mark.regression
def test_on_the_profile_picker_the_press_opens_the_page(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """A page that cannot hold the dialog says so, and the press falls back
    to the Assistant proposals page as before #1077."""
    wimi_page.goto("profile-select")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')")
            tab_click(tab, "#assistant-review")
            assert poll(wimi_page, "location.pathname.endsWith('assistant_proposals.html')",
                        timeout_ms=20000), "the press did not open the proposals page"
    finally:
        # The main view has just navigated; wait for its API before closing.
        poll(wimi_page, "typeof api === 'object' && document.readyState === 'complete'")
        call(wimi_page, "await api.closeAssistantPanel()")
