"""Removing a weekly series from the Calendar asks each time (#1003, owner
2026-11-17), and the series is reachable from any occurrence (#1043).

Before this, the page drew a series only as its occurrences: Remove on an
occurrence cancelled that date, an occurrence with no row of its own had no
Remove at all, and nothing on the page ended or deleted the series.

- *End the series here* (default): ends the day before the next unstarted
  date; the started occurrences keep their rows (plan_series_removal).
- *Delete it entirely*: the cascade; the logged sessions stay.
- Nothing started: one Remove, no choice that changes nothing.
- Remove on one date still cancels only that date, now on an occurrence
  with no row too.

Every press is a real click or key through CDP.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.a11y import real_key
from _helpers.calendar_grid import active, cell, monday_of, open_calendar, wait, wait_active

_OPEN = "!document.getElementById('cal-series-modal').hidden"
_SHUT = "document.getElementById('cal-series-modal').hidden"
_DIALOG = (
    "(() => { const t = id => document.getElementById(id);"
    " return { text: t('cal-series-text').textContent,"
    "   choices: getComputedStyle(t('cal-series-choices')).display !== 'none',"
    "   endText: t('cal-series-end-text').textContent,"
    "   deleteText: t('cal-series-delete-text').textContent,"
    "   endChecked: t('cal-series-end').checked, deleteChecked: t('cal-series-delete').checked,"
    "   confirm: t('cal-series-confirm').textContent.trim() }; })()")
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"]


def _long(d: date) -> str:
    return f"{_WEEKDAYS[d.weekday()]}, {d.day} {_MONTHS[d.month - 1]} {d.year}"


def _seed_started(session: WimiTestSession):
    """A Monday series started on its first two Mondays, the third (this
    week's, or next week's) not started and with no row of its own."""
    db = session.user.db
    exam = db.create_exam_context(exam_name="Series Remove Exam")
    first = monday_of(date.today()) - timedelta(days=14)
    series = db.create_planned_session(first, exam_context_id=exam.id, title="Weekly",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO")
    for day in (first, first + timedelta(days=7)):
        db.start_planned_session(series["id"], total_questions=10, total_incorrect=2,
                                 occurrence_date=day)
    return db, series, first


def _open_series_dialog(page: WimiPage, day: str) -> None:
    page.locator(css=f'#cal-grid td[data-date="{day}"] .cal-event[data-kind="planned"]').click()
    button = '#cal-day-list li [data-action="remove-series"]'
    wait(page, f"!!document.querySelector('{button}')", what="the day panel's Remove series")
    page.locator(css=button).click()
    wait(page, _OPEN, what="the series dialog")
    wait_active(page, lambda a: a.get("id") == "cal-series-cancel", what="the non-destructive Cancel")


def _shift_tab(page: WimiPage) -> None:
    for kind in ("rawKeyDown", "keyUp"):
        page.tab.Input.dispatchKeyEvent(type=kind, key="Tab", modifiers=8,
                                        windowsVirtualKeyCode=9, nativeVirtualKeyCode=9)
    page.wait_for_timeout(40)


@pytest.mark.slow
@pytest.mark.regression
def test_end_here_is_the_default_and_keeps_the_started_occurrences(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db, series, first = _seed_started(wimi_session)
    third = first + timedelta(days=14)
    open_calendar(wimi_session, wimi_page, day=third.isoformat())
    _open_series_dialog(wimi_page, third.isoformat())
    shown = wimi_page.eval_js(_DIALOG)
    assert shown["choices"] and shown["endChecked"] and not shown["deleteChecked"], shown
    assert shown["confirm"] == "End series", shown
    assert f"Ends the series after {_long(third - timedelta(days=1))}" in shown["endText"], shown
    assert "the 2 you started stay on your calendar" in shown["endText"], shown
    assert f"nothing from {_long(third)} on is planned" in shown["endText"], shown
    assert "the 2 you started included" in shown["deleteText"], shown

    # Enter on the default Cancel changes nothing, and focus goes back.
    real_key(wimi_page, "Enter")
    wait(wimi_page, _SHUT, what="Cancel to close", tries=30)
    wait_active(wimi_page, lambda a: a.get("text") == "Remove series", what="the Remove series button")
    assert "UNTIL" not in db.get_planned_session(series["id"])["recurrence_rule"]

    real_key(wimi_page, "Enter")   # reopen it from the focused button, by key
    wait(wimi_page, _OPEN, what="the series dialog again")
    wimi_page.locator(css="#cal-series-confirm").click()
    wait(wimi_page, _SHUT, what="the dialog to close", tries=50)

    def ended() -> bool:
        row = db.get_planned_session(series["id"])
        return bool(row) and "UNTIL=" in (row["recurrence_rule"] or "")
    for _ in range(100):
        if ended():
            break
        wimi_page.wait_for_timeout(100)
    assert ended(), db.get_planned_session(series["id"])
    assert db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions WHERE status = 'started'"
                       " AND recurrence_parent_id = ?", (series["id"],))["n"] == 2
    assert db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"] == 2
    wait(wimi_page, f"!document.querySelector('#cal-grid td[data-date=\"{third.isoformat()}\"] .cal-event')",
         what="the ended day to leave the grid", tries=50)
    assert cell(wimi_page, third.isoformat())["kinds"] == []
    wait_active(wimi_page, lambda a: a.get("id") == "cal-day-heading", what="the day heading")


@pytest.mark.slow
@pytest.mark.regression
def test_delete_entirely_is_chosen_by_keyboard_and_keeps_the_sessions(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db, series, first = _seed_started(wimi_session)
    third = first + timedelta(days=14)
    open_calendar(wimi_session, wimi_page, day=third.isoformat())
    _open_series_dialog(wimi_page, third.isoformat())
    # Back from Cancel to the radio group, then the arrow picks Delete.
    _shift_tab(wimi_page)
    wait_active(wimi_page, lambda a: a.get("id") == "cal-series-end", what="the checked End choice")
    real_key(wimi_page, "ArrowDown")
    shown = wimi_page.eval_js(_DIALOG)
    assert shown["deleteChecked"] and shown["confirm"] == "Delete series", shown
    wimi_page.locator(css="#cal-series-confirm").click()
    for _ in range(100):
        if db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions")["n"] == 0:
            break
        wimi_page.wait_for_timeout(100)
    assert db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"] == 2


@pytest.mark.slow
@pytest.mark.regression
def test_a_series_with_nothing_started_offers_one_remove(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Fresh Series Exam")
    monday = monday_of(date.today() + timedelta(days=14))
    series = db.create_planned_session(monday, exam_context_id=exam.id, title="Fresh",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO,WE")
    open_calendar(wimi_session, wimi_page, day=monday.isoformat())
    _open_series_dialog(wimi_page, monday.isoformat())
    shown = wimi_page.eval_js(_DIALOG)
    assert shown["choices"] is False, shown
    assert "Nothing in this series has been started" in shown["text"], shown
    assert shown["confirm"] == "Remove series", shown
    real_key(wimi_page, "Escape")
    wait(wimi_page, _SHUT, what="Escape to close", tries=30)
    wait_active(wimi_page, lambda a: a.get("text") == "Remove series", what="the Remove series button")
    assert db.get_planned_session(series["id"]) is not None

    real_key(wimi_page, "Enter")
    wait(wimi_page, _OPEN, what="the series dialog again")
    wimi_page.locator(css="#cal-series-confirm").click()
    for _ in range(100):
        if db.get_planned_session(series["id"]) is None:
            break
        wimi_page.wait_for_timeout(100)
    assert db.get_planned_session(series["id"]) is None
    wed = (monday + timedelta(days=2)).isoformat()
    wait(wimi_page, f"!document.querySelector('#cal-grid td[data-date=\"{wed}\"] .cal-event')",
         what="every occurrence to leave the grid", tries=50)


@pytest.mark.slow
@pytest.mark.regression
def test_remove_on_an_occurrence_with_no_row_cancels_that_date_only(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="One Date Exam")
    monday = monday_of(date.today() + timedelta(days=14))
    mon, wed = monday.isoformat(), (monday + timedelta(days=2)).isoformat()
    series = db.create_planned_session(monday, exam_context_id=exam.id, title="Weekly",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO,WE")
    open_calendar(wimi_session, wimi_page, day=mon)
    wimi_page.locator(css=f'#cal-grid td[data-date="{mon}"] .cal-event[data-kind="planned"]').click()
    remove = '#cal-day-list li [data-action="remove"]'
    wait(wimi_page, f"!!document.querySelector('{remove}')",
         what="Remove on an occurrence with no row of its own (#1043)")
    wimi_page.locator(css=remove).click()
    wait(wimi_page, "!document.getElementById('cal-remove-modal').hidden", what="the Remove dialog")
    text = wimi_page.eval_js("document.getElementById('cal-remove-text').textContent")
    assert f"This removes only {_long(monday)}" in text, text
    wimi_page.locator(css="#cal-remove-confirm").click()

    def cancelled() -> bool:
        row = db.fetchone("SELECT status FROM planned_sessions WHERE recurrence_parent_id = ?"
                          " AND planned_date = ?", (series["id"], mon))
        return bool(row) and row["status"] == "cancelled"
    for _ in range(100):
        if cancelled():
            break
        wimi_page.wait_for_timeout(100)
    assert cancelled(), "the date was never cancelled"
    wait(wimi_page, f"!document.querySelector('#cal-grid td[data-date=\"{mon}\"] .cal-event')",
         what="the cancelled date to leave the grid", tries=50)
    assert cell(wimi_page, wed)["kinds"] == ["planned"], "the series should continue"
    assert "UNTIL" not in db.get_planned_session(series["id"])["recurrence_rule"]
    assert active(wimi_page).get("tag") != "BODY"
