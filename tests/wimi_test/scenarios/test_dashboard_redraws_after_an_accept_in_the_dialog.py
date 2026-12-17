"""#1290: an Accept pressed in the Assistant changes dialog redraws the page
under it, as a change the assistant makes at once does (#1193 Wave 11).

What waits for an Accept in that dialog is a change nobody is waiting on any
more: a change filed over stdio (``--mcp-server`` has no window to apply it
in), or a removal whose tool stopped waiting (Stop, New, a profile switch).
A tool still waiting on its removal announces the change itself
(``direct_changes.apply_now``); with nobody waiting, only the slot that
accepted it can. ``acceptProposals`` told nobody, and the dashboard redraws
only on ``assistantEvent``.

The change is filed straight into the store, as the stdio server files it:
pending, with no waiter. The student presses the panel's Assistant changes
(a hit-tested click in the panel's view) and, in the dialog over the
dashboard, Accept. The new exam's card must appear with the dashboard still
loaded (no navigation), and the dashboard's watcher must have run again.
The sibling for an Undo there is
``test_dashboard_redraws_after_an_undo_in_the_dialog.py`` (#1275).
"""
from __future__ import annotations

import pytest

from database.proposal_ops import register_builtin_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_poll
from _helpers.w114_form_ready import poll

NAME = "W1290 accepted exam"


@pytest.fixture(autouse=True)
def _ops():
    # This process files the change; the app registers its own at startup.
    register_builtin_ops()


@pytest.mark.slow
@pytest.mark.regression
def test_an_accept_in_the_dialog_puts_the_card_on_the_dashboard(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && typeof AssistantRedraw === 'object'", timeout_ms=30000)

    filed = db.create_proposal("exams.create_exam", {"exam_name": NAME},
                               origin_kind="mcp", origin_client="stdio")
    pid = filed["proposal_id"]
    assert db.fetchone("SELECT id FROM exam_contexts WHERE exam_name = ?", (NAME,)) is None
    wimi_page.eval_js("window.__stillHere = 1; true")
    redraws = wimi_page.eval_js("AssistantRedraw.counts().dashboard")

    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')")
            tab_click(tab, "#assistant-review")
            in_dialog = f'[data-testid=proposals-dialog] [data-proposal-id="{pid}"]'
            assert poll(wimi_page, f"!!document.querySelector('{in_dialog}')",
                        timeout_ms=20000), "no dialog with the change appeared"
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")

    card_el = f'[data-testid=proposals-dialog] [data-proposal-id="{pid}"]'
    wimi_page.locator(css=f'{card_el} [data-action="accept"]').click()
    assert poll(wimi_page, f"document.querySelector('{card_el}').dataset.status === 'applied'",
                timeout_ms=15000), "the dialog's card did not show accepted"
    exam = db.fetchone("SELECT id FROM exam_contexts WHERE exam_name = ?", (NAME,))
    assert exam is not None, "the accept did not make the exam"

    card = f"document.querySelector('[data-testid=dashboard-exam-card-{exam['id']}]')"
    assert poll(wimi_page, f"!!{card}", timeout_ms=15000), (
        "the dashboard does not draw the accepted exam's card (#1290)")
    assert wimi_page.eval_js("window.__stillHere === 1"), "the dashboard was reloaded"
    assert wimi_page.eval_js("AssistantRedraw.counts().dashboard") > redraws
