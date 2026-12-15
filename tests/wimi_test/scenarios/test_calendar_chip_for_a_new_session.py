"""#831 Wave 2 (owner, on #1069): a new session's calendar chip.

A new (logged) session with nothing logged reads "Nothing logged yet", not
"0 of 0 missed"; from its first entry it shows its counted totals. An older
(typed) session's chip is unchanged. The three sit on one day, so one read
of the grid compares them.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.w114_form_ready import poll

RELEASED = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)


@pytest.mark.slow
@pytest.mark.regression
def test_the_chip_says_nothing_logged_yet_until_the_first_entry(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Cal W831")
    subject = db.create_subject_node(exam_context="Cal W831", name="S", level_type="System")
    today = date.today()

    def new_session(name):
        return db.create_review_session(
            exam_context_id=exam.id, date_encountered=today, total_questions=None,
            total_incorrect=None, totals_source="logged", session_name=name).id

    empty = new_session("Empty new")
    started = new_session("Started new")
    db.create_question_entry(started, "A", "B", reflection="r", explanation="e",
                             primary_subject_ids=[subject.id])
    db.create_question_entry(started, "", "", is_correct=True, primary_subject_ids=[subject.id])
    typed = db.create_review_session(exam_context_id=exam.id, date_encountered=today,
                                     total_questions=10, total_incorrect=2,
                                     session_name="Typed block").id
    db.conn.commit()

    wimi_page.goto("calendar")
    assert poll(wimi_page, RELEASED, timeout_ms=60000), "the calendar never released its gate"
    chips = json.loads(wimi_page.eval_js(
        "JSON.stringify(Object.fromEntries([...document.querySelectorAll('[data-session-id]')]"
        ".map(b => [b.getAttribute('data-session-id'),"
        " (b.querySelector('.cal-event-time') || {}).textContent || null])))"))
    assert chips.get(str(empty)) == "Nothing logged yet", chips
    assert chips.get(str(started)) == "1 of 2 missed", chips
    assert chips.get(str(typed)) == "2 of 10 missed", chips
