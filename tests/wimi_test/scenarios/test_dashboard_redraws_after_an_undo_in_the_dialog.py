"""#1275: an undo pressed in the Assistant changes dialog redraws the page
under it, as a change the assistant makes does (#1193 Wave 11).

Seen on machine B: an assistant made an exam, the student undid it from the
dialog the panel's Assistant changes press opens, and the dashboard kept the
exam's card until the student navigated away and back. The turn card's Undo
told the pages (``announce_undone``, #1193 Wave 10); the dialog's two Undo
buttons, ``undoAssistantProposal`` and ``undoAssistantBatch``, told nobody,
and the dashboard redraws only on ``assistantEvent``.

An outside client calls the REAL ``propose_exam`` on the in-app server, so
the card appears through the same redraw. The student then presses the
panel's Assistant changes (a hit-tested click in the panel's view), and in
the dialog over the dashboard presses Undo this change, or Undo this batch.
The card must leave the dashboard with the dashboard still loaded (no
navigation), and the dashboard's watcher must have run again.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_poll
from _helpers.screen_driving import call_tool, enable_writes, in_app_server
from _helpers.w114_form_ready import poll

NAME = "W1275 undone exam"


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("action", ["undo-change", "undo-batch"])
def test_an_undo_in_the_dialog_takes_the_card_off_the_dashboard(
        wimi_session: WimiTestSession, wimi_page: WimiPage, action: str) -> None:
    db = wimi_session.user.db
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                " && typeof AssistantRedraw === 'object'", timeout_ms=30000)
    enable_writes(wimi_page)

    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_exam", {"exam_name": NAME})
        assert reply.get("status") == "applied", reply
    exam = db.fetchone("SELECT id FROM exam_contexts WHERE exam_name = ?", (NAME,))
    assert exam is not None
    card = f"document.querySelector('[data-testid=dashboard-exam-card-{exam['id']}]')"
    assert poll(wimi_page, f"!!{card}", timeout_ms=15000), "the made exam never drew"
    pid = reply["proposal_id"]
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

    wimi_page.locator(css=f'[data-testid=proposals-dialog] [data-action="{action}"]').click()
    assert poll(wimi_page, "/^Undid 1 change/.test((document.querySelector("
                "'[data-testid=proposals-dialog] .proposals-status') || {}).textContent || '')",
                timeout_ms=15000), "the dialog did not say it undid the change"
    assert db.fetchone("SELECT id FROM exam_contexts WHERE id = ?",
                       (exam["id"],)) is None, "the undo did not take the exam away"

    assert poll(wimi_page, f"!{card}", timeout_ms=15000), (
        "the dashboard still draws the undone exam's card (#1275)")
    assert wimi_page.eval_js("window.__stillHere === 1"), "the dashboard was reloaded"
    assert wimi_page.eval_js("AssistantRedraw.counts().dashboard") > redraws
