"""Starting a planned session gives the session what the student chose on
Session setup, not the plan's own bank and length (#1045).

#1045, seen on master ``dfd11fe8``: *"started Overdue plan (no bank), chose
UWorld and 45 minutes, and pressed Start. review_sessions held
question_source_id=None, session_duration_minutes=None."* The page's plan
branch called ``startPlannedSession`` with neither value, and
``start_planned_session`` used the plan's.

Here the plan names Bank A and 30 minutes, so the form opens prefilled with
those; the student picks UWorld and 45 minutes with real input and presses
Start. Before the fix the session row read Bank A and 30, which is the same
defect from the other side (the plan's values winning over the form's).
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.plan_start import (FORM_READY, choose_bank, choose_by_typing,
                                 press_start)
from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


@pytest.mark.slow
@pytest.mark.regression
def test_the_bank_and_length_chosen_on_the_form_reach_the_session(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Plan Start Exam")
    planned_bank = db.create_question_source(source_name="Bank A", exam_context=exam.exam_name)
    chosen_bank = db.create_question_source(source_name="UWorld", exam_context=exam.exam_name)
    # The day does not matter here (what Session setup pre-fills as the
    # date is #1058, parked); today keeps the plan out of the past.
    plan = db.create_planned_session(date.today(), exam_context_id=exam.id,
                                     question_source_id=planned_bank.id,
                                     planned_duration_minutes=30, planned_questions=40,
                                     title="Overdue plan")

    wimi_page.goto("session-setup", query={"exam_id": exam.id, "planned_id": plan["id"]})
    assert poll(wimi_page, FORM_READY, timeout_ms=30000), "Session setup never became ready"
    # Positive control: the form really opened on the plan's values, so the
    # choices below change something.
    assert wimi_page.eval_js("SessionState.sourceSelect.getValue()") == str(planned_bank.id)
    assert wimi_page.eval_js("document.getElementById('session-duration-preset').value") == "30"

    choose_bank(wimi_page, "UWorld")
    choose_by_typing(wimi_page, "#session-duration-preset", "45 minutes")
    assert wimi_page.eval_js("document.getElementById('session-duration-preset').value") == "45"
    # No counts to type (#831 Wave 2): the session counts its entries.
    press_start(wimi_page)

    assert poll(wimi_page, "window.location.href.includes('question_entry.html')",
                timeout_ms=15000), "Start did not leave Session setup"
    row = db.fetchone(
        "SELECT ps.status, rs.question_source_id, rs.session_duration_minutes, rs.totals_source "
        "FROM planned_sessions ps JOIN review_sessions rs ON rs.id = ps.review_session_id "
        "WHERE ps.id = ?", (plan["id"],))
    assert row is not None, "the plan was not linked to a session"
    assert row["status"] == "started"
    assert row["question_source_id"] == chosen_bank.id, (
        f"the session took bank {row['question_source_id']}, not UWorld ({chosen_bank.id})")
    assert row["session_duration_minutes"] == 45
    assert row["totals_source"] == "logged", "a planned start makes a new session (#831)"
