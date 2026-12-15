"""The calendar grid always has one reachable, visible cell, and its labels
count what is there (#1056 items 1, 5 and 6).

1. With weekends hidden, August 2026's month view made its hidden Saturday
   the only Tab stop, so Tab passed the grid by; PageDown from 1 July
   landed on that hidden Saturday and ``focus()`` did nothing; and a plan on
   a hidden weekend had no trace anywhere.
5. An exam-day cell's label said *"0 items"*.
6. ``?date=2026-02-30`` selected a day that does not exist.

Plus one found on the way: every "+N more" button opened the LAST such
day in the grid, because its handler closed over a loop ``var``.

All keys and clicks are real (CDP). Each assertion that something is
reachable is paired with the weekday it should reach.
"""
from __future__ import annotations

from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.a11y import real_key
from _helpers.calendar_grid import active, cell, open_calendar, wait, wait_active


@pytest.mark.slow
@pytest.mark.regression
def test_hidden_weekends_leave_a_visible_tab_stop_and_a_trace(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Weekend Exam")
    db.create_planned_session(date(2026, 8, 8), exam_context_id=exam.id, title="Saturday block")
    open_calendar(wimi_session, wimi_page, view="month", weekends=False, day="2026-08-01")

    stop = wimi_page.eval_js(
        "(() => { const c = [...document.querySelectorAll('#cal-grid td')].filter(t => t.tabIndex === 0);"
        " return c.map(t => ({date: t.getAttribute('data-date'), visible: t.offsetParent !== null})); })()")
    assert stop == [{"date": "2026-08-03", "visible": True}], stop
    # A real Tab from the toolbar's last control lands in the grid.
    wimi_page.eval_js("document.getElementById('cal-export').focus()")
    real_key(wimi_page, "Tab")
    got = active(wimi_page)
    assert got.get("tag") == "TD" and got.get("date") == "2026-08-03" and got.get("visible"), got

    # The hidden Saturday's plan is announced on its Friday and reachable.
    friday = cell(wimi_page, "2026-08-07")
    assert friday["more"] == ["1 on the weekend"], friday
    assert "1 on the weekend" in friday["label"], friday
    wimi_page.locator(css='#cal-grid td[data-date="2026-08-07"] .cal-weekend-more').click()
    heading = wait(wimi_page, "(() => { const p = document.getElementById('cal-day-panel');"
                   " return p.hidden ? null : document.getElementById('cal-day-heading').textContent; })()",
                   what="the day panel")
    assert heading == "Saturday, 8 August 2026", heading


@pytest.mark.slow
@pytest.mark.regression
def test_page_down_onto_a_hidden_saturday_lands_on_a_weekday(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_session.user.db.create_exam_context(exam_name="Page Exam")
    open_calendar(wimi_session, wimi_page, view="month", weekends=False, day="2026-07-01")
    wimi_page.eval_js("document.querySelector('#cal-grid td[data-date=\"2026-07-01\"]').focus()")
    wait_active(wimi_page, lambda a: a.get("date") == "2026-07-01", what="1 July")
    real_key(wimi_page, "PageDown")
    # 1 August 2026 is a Saturday: the first weekday of the month is the 3rd.
    wait_active(wimi_page, lambda a: a.get("date") == "2026-08-03" and a.get("visible"),
                what="Monday 3 August, a visible cell")


@pytest.mark.slow
@pytest.mark.regression
def test_an_exam_day_cell_does_not_claim_zero_items(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Dated Exam", exam_date=date(2026, 9, 16))
    db.create_planned_session(date(2026, 9, 15), exam_context_id=exam.id, title="Eve")
    open_calendar(wimi_session, wimi_page, day="2026-09-16")
    exam_day = cell(wimi_page, "2026-09-16")["label"]
    assert "0 items" not in exam_day and "exam day for Dated Exam" in exam_day, exam_day
    # Control: a day with a plan still counts it.
    assert "1 item" in cell(wimi_page, "2026-09-15")["label"]


@pytest.mark.slow
@pytest.mark.regression
def test_an_impossible_date_in_the_link_falls_back_to_today(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_session.user.db.create_exam_context(exam_name="Link Exam")
    open_calendar(wimi_session, wimi_page, day="2026-02-30")
    got = wimi_page.eval_js(
        "({anchor: CalendarState.anchor, selected: CalendarState.selectedDay, today: LocalDate.today(),"
        "  stop: [...document.querySelectorAll('#cal-grid td')].filter(t => t.tabIndex === 0)"
        "    .map(t => t.getAttribute('data-date'))})")
    assert got["anchor"] == got["today"] and got["selected"] is None, got
    assert got["stop"] == [got["today"]], got
    # Control: a real day in the link is still honoured.
    open_calendar(wimi_session, wimi_page, day="2026-02-27")
    assert wimi_page.eval_js("CalendarState.selectedDay") == "2026-02-27"


@pytest.mark.slow
@pytest.mark.regression
def test_each_more_button_opens_its_own_day(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Busy Exam")
    for day in (date(2026, 9, 14), date(2026, 9, 16)):
        for n in range(4):
            db.create_planned_session(day, exam_context_id=exam.id, title=f"Block {n}")
    open_calendar(wimi_session, wimi_page, day="2026-09-16")
    wimi_page.locator(css='#cal-grid td[data-date="2026-09-14"] .cal-more').click()
    heading = wait(wimi_page, "(() => { const p = document.getElementById('cal-day-panel');"
                   " return p.hidden ? null : document.getElementById('cal-day-heading').textContent; })()",
                   what="the day panel")
    assert heading == "Monday, 14 September 2026", heading
