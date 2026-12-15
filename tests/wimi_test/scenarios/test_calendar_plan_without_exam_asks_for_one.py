"""Starting a plan with no exam asks for the exam instead of bouncing to the
dashboard (#1046).

#1046, seen on master ``dfd11fe8``: *"With no exam, exam_id is left off the
URL ... Session setup shows 'Missing Exam … Redirecting' and lands on the
dashboard."* Chapter 34 and #778's decision 1 promise: *"You will be asked
for one when you start it."*

Here Session setup is opened the way the Calendar's Start and the dashboard
reminder open it for such a plan (``?planned_id=`` alone). The page must
stay, offer the profile's exams in a picker, and, once one is chosen with
real input, fill the rest of the form for that exam. The started session
belongs to that exam and the plan row keeps it.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.plan_start import (FORM_READY, SETUP_READY, choose_bank,
                                 choose_by_typing, press_start)
from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

PICKER_SHOWN = ("(() => { const c = document.querySelector('[data-testid=\"session-exam-choice\"]');"
                " return !!c && !c.hidden && getComputedStyle(c).display !== 'none'"
                " && c.options.length > 1; })()")


@pytest.mark.slow
@pytest.mark.regression
def test_a_plan_with_no_exam_asks_for_one_and_starts_under_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    db.create_exam_context(exam_name="Decoy Exam")
    exam = db.create_exam_context(exam_name="Chosen Exam")
    bank = db.create_question_source(source_name="Chosen Bank", exam_context=exam.exam_name)
    plan = db.create_planned_session(date.today(), title="No exam yet", planned_questions=30)
    assert plan["exam_context_id"] is None

    wimi_page.goto("session-setup", query={"planned_id": plan["id"]})
    assert poll(wimi_page, SETUP_READY, timeout_ms=30000), "Session setup never released its gate"
    # The old page redirected after 1.5 s; wait past that before judging.
    wimi_page.wait_for_timeout(2500)
    assert "session_setup.html" in wimi_page.eval_js("window.location.href"), (
        "Session setup left for " + wimi_page.eval_js("window.location.href"))
    assert poll(wimi_page, PICKER_SHOWN, timeout_ms=5000), "no exam picker was offered"
    assert wimi_page.eval_js("document.getElementById('session-exam').hidden") is True

    choose_by_typing(wimi_page, '[data-testid="session-exam-choice"]', "Chosen Exam")
    assert poll(wimi_page, "window.location.search.includes('exam_id=%d')" % exam.id,
                timeout_ms=10000), "choosing the exam did not open the form for it"
    assert poll(wimi_page, FORM_READY, timeout_ms=30000), "the form never became ready for the exam"
    assert wimi_page.eval_js("document.getElementById('session-exam').value") == "Chosen Exam"
    # The plan's 30 questions are a reminder now; nothing is typed (#831 Wave 2).
    assert wimi_page.eval_js(
        "document.getElementById('session-planned-questions').textContent") == "Planned: 30 questions"

    choose_bank(wimi_page, "Chosen Bank")
    choose_by_typing(wimi_page, "#session-duration-preset", "No Limit")
    press_start(wimi_page)

    assert poll(wimi_page, "window.location.href.includes('question_entry.html')",
                timeout_ms=15000), "Start did not leave Session setup"
    row = db.fetchone(
        "SELECT ps.status, ps.exam_context_id AS plan_exam, rs.exam_context_id AS session_exam, "
        "rs.question_source_id FROM planned_sessions ps "
        "JOIN review_sessions rs ON rs.id = ps.review_session_id WHERE ps.id = ?", (plan["id"],))
    assert row is not None, "the plan was not linked to a session"
    assert row["status"] == "started"
    assert row["session_exam"] == exam.id
    assert row["plan_exam"] == exam.id, "the plan row did not keep the exam it was started with"
    assert row["question_source_id"] == bank.id
