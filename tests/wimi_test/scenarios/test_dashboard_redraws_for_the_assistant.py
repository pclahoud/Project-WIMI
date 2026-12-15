"""#1193 Wave 11 (owner, #1199): the dashboard redraws its exam cards and
Quick Analytics when an assistant logs an entry.

Until then the dashboard listened only for a change to an EXAM, so an entry
an assistant logged left the card's "N logged" and Quick Analytics' This
Week stale. An outside client calls the REAL ``propose_entry`` on the in-app
server, which applies it and announces ``assistantEvent`` ``applied``:

* the exam card reads "2 logged" and carries the short highlight;
* Quick Analytics' This Week goes from 1 to 2;
* the card's Edit button, which had focus, still has it: the redraw
  replaced the node, and focus moved to its replacement. (Focus is put
  there with ``.focus()``: a real click would navigate away.)
"""
from __future__ import annotations

from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.screen_driving import call_tool, enable_writes, in_app_server
from _helpers.w114_form_ready import poll

THIS_WEEK = ("(document.querySelector('[data-tour-anchor=dashboard-preview-this-week]"
             " .preview-stat-value') || {}).textContent")


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_entry_redraws_the_exam_card_and_quick_analytics(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W11 dashboard")
    assert seeded["session"].date_encountered == date.today()
    db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])
    exam_id = seeded["exam"].id
    logged = f"document.querySelector('[data-testid=dashboard-exam-{exam_id}-logged-count]')"
    card = f"document.querySelector('[data-testid=dashboard-exam-card-{exam_id}]')"
    edit = f"dashboard-exam-{exam_id}-edit-btn"

    wimi_page.goto("dashboard")
    assert poll(wimi_page, f"!!{logged} && {logged}.textContent.trim() === '1 logged'",
                timeout_ms=30000)
    assert poll(wimi_page, f"{THIS_WEEK} === '1'", timeout_ms=30000)
    enable_writes(wimi_page)
    wimi_page.eval_js(f"document.querySelector('[data-testid={edit}]').focus(); true")
    assert wimi_page.eval_js("document.activeElement.dataset.testid") == edit

    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_entry", {
            "review_session_id": seeded["session"].id, "user_answer": "B",
            "correct_answer": "D", "question_id": "FROM-AI",
            "primary_subject_ids": [seeded["subject"].id]})
        assert reply.get("status") == "applied", reply
        assert poll(wimi_page, f"{logged}.textContent.trim() === '2 logged'", timeout_ms=15000)
        assert poll(wimi_page, f"{card}.classList.contains('assistant-redrawn')",
                    timeout_ms=1500)
        assert poll(wimi_page, f"{THIS_WEEK} === '2'", timeout_ms=15000)

    assert wimi_page.eval_js("document.activeElement.dataset.testid") == edit
    assert wimi_page.eval_js("AssistantRedraw.counts().dashboard") >= 1
