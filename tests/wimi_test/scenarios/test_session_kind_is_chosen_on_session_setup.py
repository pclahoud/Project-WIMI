"""Session setup asks what kind of session it is, and the answer is stored
(#998, owner 2026-11-17).

The choice is required and starts on Practice; the student here picks
Practice exam with a hit-tested click on its radio and presses Start. The
second test starts a planned session the same way, because that path goes
through ``startPlannedSession`` rather than ``createReviewSession`` (#1045)
and would otherwise record no kind at all.

Before #998 there is no radio to click and the row has no ``session_kind``
column, so both fail at the first assertion about the kind.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.plan_start import (FORM_READY, SETUP_READY, choose_bank,
                                 press_start)
from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

LEFT = "window.location.href.includes('question_entry.html')"


def _kind_checked(page: WimiPage) -> str:
    return page.eval_js(
        "(() => { const r = document.querySelector('input[name=\"session-kind\"]:checked');"
        " return r ? r.value : null; })()")


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_session_records_the_kind_chosen(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Kind Setup Exam")
    db.create_question_source(source_name="Kind Bank", exam_context=exam.exam_name)

    wimi_page.goto("session-setup", query={"exam_id": exam.id})
    assert poll(wimi_page, SETUP_READY + " && !!SessionState.sourceSelect",
                timeout_ms=30000), "Session setup never became ready"
    # Positive control and the stated default: Practice is chosen to start.
    assert _kind_checked(wimi_page) == "practice"

    real_click(wimi_page, centre_of(wimi_page, '[data-testid="session-kind-practice-exam"]'))
    assert _kind_checked(wimi_page) == "practice_exam"
    choose_bank(wimi_page, "Kind Bank")
    press_start(wimi_page)

    assert poll(wimi_page, LEFT, timeout_ms=15000), "Start did not leave Session setup"
    row = db.fetchone("SELECT session_kind FROM review_sessions WHERE exam_context_id = ?",
                      (exam.id,))
    assert row is not None, "no session was created"
    assert row["session_kind"] == "practice_exam"


@pytest.mark.slow
@pytest.mark.regression
def test_starting_a_planned_session_records_the_kind_chosen(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Kind Plan Exam")
    bank = db.create_question_source(source_name="Plan Bank", exam_context=exam.exam_name)
    plan = db.create_planned_session(date.today(), exam_context_id=exam.id,
                                     question_source_id=bank.id, planned_questions=40,
                                     title="Mock exam")

    wimi_page.goto("session-setup", query={"exam_id": exam.id, "planned_id": plan["id"]})
    assert poll(wimi_page, FORM_READY, timeout_ms=30000), "Session setup never became ready"
    assert _kind_checked(wimi_page) == "practice"

    real_click(wimi_page, centre_of(wimi_page, '[data-testid="session-kind-practice-exam"]'))
    press_start(wimi_page)

    assert poll(wimi_page, LEFT, timeout_ms=15000), "Start did not leave Session setup"
    row = db.fetchone(
        "SELECT rs.session_kind FROM planned_sessions ps"
        " JOIN review_sessions rs ON rs.id = ps.review_session_id WHERE ps.id = ?",
        (plan["id"],))
    assert row is not None, "the plan was not linked to a session"
    assert row["session_kind"] == "practice_exam"
