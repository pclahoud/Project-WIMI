"""A plan saved for a day outside the grid moves the view there (#1057 item 4).

Saving a plan three weeks ahead closed the dialog and left the student
looking at this week, so what they had just made was nowhere on screen. The
control is a plan saved inside the visible week, which must not move the
view.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_READY = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)
_OPEN = "!document.getElementById('cal-plan-modal').hidden"
_CLOSED = "document.getElementById('cal-plan-modal').hidden"


def _wait(page: WimiPage, expr: str, *, what: str, tries: int = 300) -> None:
    for _ in range(tries):
        if page.eval_js(expr):
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def _plan_on(page: WimiPage, day: date, title: str) -> None:
    page.locator(css="#cal-plan").click()
    _wait(page, _OPEN, what="the Plan dialog", tries=50)
    page.locator(css="#cal-plan-date").fill(day.isoformat())
    page.locator(css="#cal-plan-title-input").fill(title)
    page.locator(css="#cal-plan-save").click()
    _wait(page, _CLOSED, what="the dialog to close after Save", tries=100)
    _wait(page, "window.CalendarState.isLoading === false", what="the reload", tries=100)


def _grid_has(page: WimiPage, day: date) -> bool:
    return bool(page.eval_js(
        f"!!document.querySelector('#cal-grid td[data-date=\"{day.isoformat()}\"]')"))


@pytest.mark.slow
@pytest.mark.regression
def test_saving_a_plan_in_another_week_shows_that_week(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    today = date.today()
    wimi_page.goto("calendar")
    _wait(wimi_page, _READY, what="the calendar gate to release")
    if not wimi_page.eval_js("document.getElementById('cal-view-week').checked"):
        wimi_page.locator(css="#cal-view-week").click()
        _wait(wimi_page, "document.getElementById('cal-view-week').checked"
              " && window.CalendarState.isLoading === false", what="week view", tries=50)

    # Control: inside this week, the view stays put.
    _plan_on(wimi_page, today, "Here")
    assert _grid_has(wimi_page, today)

    later = today + timedelta(days=21)
    assert not _grid_has(wimi_page, later), "the control week already shows the target day"
    _plan_on(wimi_page, later, "Three weeks out")

    assert _grid_has(wimi_page, later), "the view stayed on this week after the save"
    chip_titles = wimi_page.eval_js(
        f"[...document.querySelectorAll('#cal-grid td[data-date=\"{later.isoformat()}\"] .cal-event')]"
        ".map(c => c.textContent)")
    assert any("Three weeks out" in t for t in chip_titles), chip_titles
