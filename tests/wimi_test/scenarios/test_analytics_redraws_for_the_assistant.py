"""#1193 Wave 11: the analytics dashboard redraws when an assistant's change
lands, highlights the figure that moved, and keeps focus.

Until this wave the page had no listener: an entry an assistant logged
showed only on the next five-minute auto refresh or a reload. Here an
outside client calls the REAL ``propose_entry`` on the in-app server, which
applies it and announces ``assistantEvent`` ``applied``:

* Total Entries goes from 1 to 2, and that card (and only a card whose
  figure changed) carries the short highlight;
* the period button the student pressed keeps focus.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.screen_driving import call_tool, enable_writes, in_app_server
from _helpers.w114_form_ready import centre_of, poll, real_click

TOTAL = "document.getElementById('totalEntries').textContent.trim()"
CARD = "document.querySelector('[data-testid=analytics-stat-total-entries]')"


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_entry_redraws_the_figures_and_keeps_focus(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W11 analytics")
    db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("analytics", query={"exam": seeded["exam"].id})
    assert poll(wimi_page, f"window.dashboard && window.dashboard.isReady && {TOTAL} === '1'",
                timeout_ms=30000)

    button = "[data-testid=analytics-activity-period-30d]"
    real_click(wimi_page, centre_of(wimi_page, button))
    assert poll(wimi_page, f"document.activeElement === document.querySelector('{button}')")

    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_entry", {
            "review_session_id": seeded["session"].id, "user_answer": "B",
            "correct_answer": "D", "question_id": "FROM-AI",
            "primary_subject_ids": [seeded["subject"].id]})
        assert reply.get("status") == "applied", reply
        assert poll(wimi_page, f"{TOTAL} === '2'", timeout_ms=15000)
        assert poll(wimi_page, f"{CARD}.classList.contains('assistant-redrawn')",
                    timeout_ms=1500)

    assert wimi_page.eval_js(
        f"document.activeElement === document.querySelector('{button}')") is True
    # Only a card whose figure changed is highlighted.
    assert wimi_page.eval_js(
        "document.querySelector('[data-testid=analytics-stat-avg-difficulty]')"
        ".classList.contains('assistant-redrawn')") is False
    assert wimi_page.eval_js("AssistantRedraw.counts().analytics") >= 1
