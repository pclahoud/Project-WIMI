"""A key that crosses the calendar grid's edge lands on the day it names (#1025).

Crossing the edge reloads the range. ``reload()`` used to read the focused
cell before redrawing, and that cell was still the one the key left, so the
day the key asked for was overwritten and focus fell back to the new range's
first cell: ArrowLeft from a Monday landed on the previous Monday.

The older keyboard scenario reached the edge only when today was a Monday.
These pin the week with ``?date=``, so they cross the edge every day of the
week. Each case starts on a day whose target is outside the drawn range, and
the target is never the new range's first cell, which was the wrong answer.
ArrowRight from a Sunday is deliberately absent: its right answer IS the next
range's first cell, so it passed with the bug in place (measured).
Assertions read ``document.activeElement`` (CLAUDE.md, Testing).
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.a11y import real_key

_READY = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)
_ACTIVE_DATE = ("(() => { const a = document.activeElement;"
                " return a && a.getAttribute ? a.getAttribute('data-date') : null; })()")

# Monday 2026-11-16 starts the pinned week; the month is November 2026.
MONDAY = "2026-11-16"


def _wait(page: WimiPage, expr: str, *, what: str, tries: int = 300) -> None:
    for _ in range(tries):
        if page.eval_js(expr):
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def _wait_active(page: WimiPage, expected: str, *, tries: int = 50) -> None:
    got = None
    for _ in range(tries):
        got = page.eval_js(_ACTIVE_DATE)
        if got == expected:
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"focus is on {got!r}, expected the cell for {expected}")


def _open(session: WimiTestSession, page: WimiPage, view: str) -> None:
    session.user.db.create_exam_context(exam_name="Edge Exam")
    session.user.db.update_preferences(calendar_default_view=view, show_weekend_in_calendar=True)
    page.goto("calendar", query={"date": MONDAY})
    _wait(page, _READY, what="the calendar gate to release")


def _focus(page: WimiPage, day: str) -> None:
    page.eval_js(f"document.querySelector('#cal-grid td[data-date=\"{day}\"]').focus()")
    _wait_active(page, day)


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("key,start,expected", [
    ("ArrowLeft", MONDAY, "2026-11-15"),       # the #1025 report: Monday -> Sunday before
    ("ArrowUp", "2026-11-18", "2026-11-11"),     # Wednesday -> a week earlier
    ("ArrowDown", "2026-11-18", "2026-11-25"),   # Wednesday -> a week later
    ("PageUp", "2026-11-19", "2026-11-12"),      # Thursday -> a week earlier
])
def test_week_view_lands_on_the_named_day(wimi_session: WimiTestSession, wimi_page: WimiPage,
                                          key: str, start: str, expected: str) -> None:
    _open(wimi_session, wimi_page, "week")
    _focus(wimi_page, start)
    real_key(wimi_page, key)
    _wait_active(wimi_page, expected)


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("key,start,expected", [
    ("PageDown", "2026-11-18", "2026-12-18"),  # one month later, same date
    ("PageUp", "2026-11-18", "2026-10-18"),    # one month earlier
])
def test_month_view_lands_on_the_named_day(wimi_session: WimiTestSession, wimi_page: WimiPage,
                                           key: str, start: str, expected: str) -> None:
    _open(wimi_session, wimi_page, "month")
    _focus(wimi_page, start)
    real_key(wimi_page, key)
    _wait_active(wimi_page, expected)
