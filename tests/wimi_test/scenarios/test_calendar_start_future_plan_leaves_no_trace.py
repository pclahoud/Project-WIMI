"""Starting a future plan dates the session today, and backing out of
Session setup leaves no row behind (#1058, owner 2026-11-17).

- **A future plan starts today** (*"Today."*): Start on a plan dated after
  today pre-fills Session setup with today's local date. A past plan keeps
  its own date (#778 decision 4).
- **Backing out leaves no trace** (*"Remove it."*): Start on an occurrence of
  a weekly series that has no row of its own used to materialise that row
  before Session setup opened, so leaving the page left it behind. Start now
  writes nothing; the row is made only when Start Session creates the
  session, inside the same transaction.

Every press is a real hit-tested click through the locator, from the
calendar's own day panel, so the page's real Start is what is tested. The
oracle for "today" is read from the page (``LocalDate.today()``), never
computed here, so the test means the same thing in any zone (#286).
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from _helpers.plan_start import FORM_READY, SETUP_READY, press_start
from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_CAL_READY = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)


def _rows(db) -> int:
    return db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions")["n"]


def _start_from_calendar(page: WimiPage, day: date) -> None:
    page.goto("calendar", query={"date": day.isoformat()})
    assert poll(page, _CAL_READY, timeout_ms=30000), "the calendar gate never released"
    page.locator(css=f'#cal-grid td[data-date="{day.isoformat()}"]').click()
    assert poll(page, "document.querySelectorAll('#cal-day-list .cal-day-actions button').length > 0",
                timeout_ms=10000), "the day panel did not list the plan"
    start = page.locator(css="#cal-day-list .cal-day-actions button:nth-child(1)")
    assert page.eval_js("document.querySelector('#cal-day-list .cal-day-actions button')"
                        ".textContent") == "Start"
    start.click()
    assert poll(page, "window.location.href.includes('session_setup.html')",
                timeout_ms=15000), "Start did not open Session setup"
    assert poll(page, FORM_READY, timeout_ms=30000), "Session setup never became ready on the plan"


@pytest.mark.slow
@pytest.mark.regression
def test_a_future_plan_starts_today_and_a_past_one_keeps_its_date(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Future Plan Exam")
    db.create_question_source(source_name="Bank F", exam_context=exam.exam_name)
    future_day = date.today() + timedelta(days=3)
    db.create_planned_session(future_day, exam_context_id=exam.id, title="Next week's block")

    _start_from_calendar(wimi_page, future_day)
    page_today = wimi_page.eval_js("LocalDate.today()")
    prefilled = wimi_page.eval_js("document.getElementById('session-date').value")
    # The oracle must differ from the plan's day, or the assertion is a tautology.
    assert page_today < future_day.isoformat(), (page_today, future_day)
    assert prefilled == page_today, (
        f"a plan for {future_day} pre-filled {prefilled}, not today ({page_today})")

    # Control the other way: a past plan keeps its own date (#778 decision 4).
    past_day = date.fromisoformat(page_today) - timedelta(days=4)
    past = db.create_planned_session(past_day, exam_context_id=exam.id, title="Missed block")
    wimi_page.goto("session-setup", query={"exam_id": exam.id, "planned_id": past["id"]})
    assert poll(wimi_page, FORM_READY, timeout_ms=30000), "Session setup never became ready"
    assert wimi_page.eval_js("document.getElementById('session-date').value") == past_day.isoformat()


@pytest.mark.slow
@pytest.mark.regression
def test_backing_out_of_a_started_occurrence_leaves_no_row(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Series Exam")
    db.create_question_source(source_name="Bank S", exam_context=exam.exam_name)
    db.create_planned_session(date.today() - timedelta(days=7), exam_context_id=exam.id,
                              title="Weekly block", planned_questions=25,
                              recurrence_rule="FREQ=WEEKLY")
    occurrence = date.today() + timedelta(days=7)
    assert db.get_calendar_range(occurrence, occurrence)["planned"][0]["id"] is None
    before = _rows(db)

    _start_from_calendar(wimi_page, occurrence)
    # The plan's values still arrive for an occurrence with no row of its own.
    # (#831 Wave 2: the plan's question count is a reminder line, not a field.)
    assert wimi_page.eval_js(
        "document.getElementById('session-planned-questions').textContent") == "Planned: 25 questions"
    assert wimi_page.eval_js("document.getElementById('session-name').value") == "Weekly block"
    assert _rows(db) == before, "pressing Start wrote an occurrence row"

    # Back out with the page's own Back link.
    wimi_page.locator(css='a.back-button[href="index.html"]').click()
    assert poll(wimi_page, "window.location.href.includes('index.html')",
                timeout_ms=15000), "Back did not leave Session setup"
    assert _rows(db) == before, "backing out of Session setup left an occurrence row behind"
    assert db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"] == 0


@pytest.mark.slow
@pytest.mark.regression
def test_starting_an_occurrence_links_exactly_one_row(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Series Start Exam")
    bank = db.create_question_source(source_name="Bank T", exam_context=exam.exam_name)
    series = db.create_planned_session(date.today() - timedelta(days=7), exam_context_id=exam.id,
                                       question_source_id=bank.id,
                                       title="Weekly start", planned_questions=20,
                                       recurrence_rule="FREQ=WEEKLY")
    occurrence = date.today() + timedelta(days=7)
    before = _rows(db)

    _start_from_calendar(wimi_page, occurrence)
    page_today = wimi_page.eval_js("LocalDate.today()")
    assert poll(wimi_page, SETUP_READY, timeout_ms=5000)
    press_start(wimi_page)
    assert poll(wimi_page, "window.location.href.includes('question_entry.html')",
                timeout_ms=15000), "Start Session did not leave Session setup"

    rows = db.fetchall(
        "SELECT ps.id, ps.status, ps.planned_date, rs.date_encountered "
        "FROM planned_sessions ps LEFT JOIN review_sessions rs ON rs.id = ps.review_session_id "
        "WHERE ps.recurrence_parent_id = ?", (series["id"],))
    assert _rows(db) == before + 1, "starting the occurrence should add exactly its own row"
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["status"] == "started" and row["planned_date"] == occurrence.isoformat(), dict(row)
    assert str(row["date_encountered"]) == page_today, (
        f"the session is dated {row['date_encountered']}, not today ({page_today})")
    assert db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"] == 1
