"""A proposal arriving from an assistant does not take a keyboard user's
place in the calendar grid (#984 review of PR #1002).

The Calendar reloads on every ``assistantEvent``, which an outside process
fires at any moment. ``renderGrid()`` destroys the focused cell, so the
reload must read where focus was BEFORE it redraws: the #778 Wave 4 trap,
reached by a new caller. The proposal is filed from a second connection
(``wimi_session.user.db``, the way the MCP server reaches the file), focus
is moved with real arrow keys, and the next arrow key after the redraw must
still move the focused day.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from database import proposal_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.a11y import real_key

_READY = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)
_ACTIVE_DATE = ("(() => { const a = document.activeElement;"
                " return a && a.tagName === 'TD' ? a.getAttribute('data-date') : null; })()")


def _wait(page: WimiPage, expr: str, *, what: str, tries: int = 300):
    for _ in range(tries):
        value = page.eval_js(expr)
        if value:
            return value
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture(autouse=True)
def _ops():
    proposal_ops.register_builtin_ops()


@pytest.mark.slow
@pytest.mark.regression
def test_a_proposal_filed_while_a_cell_has_focus_leaves_focus_on_that_day(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Focus Exam")
    wimi_page.goto("calendar")
    _wait(wimi_page, _READY, what="the calendar gate to release")

    wimi_page.eval_js(
        "document.querySelector('#cal-grid td[role=gridcell][tabindex=\"0\"]').focus()")
    start = date.fromisoformat(_wait(wimi_page, _ACTIVE_DATE, what="focus on a cell"))
    # Stay inside the week drawn, so the arrow key itself causes no reload.
    key = "ArrowLeft" if start.weekday() >= 5 else "ArrowRight"
    real_key(wimi_page, key)
    moved = start + timedelta(days=-1 if key == "ArrowLeft" else 1)
    assert _wait(wimi_page, _ACTIVE_DATE, what="the arrow key") == moved.isoformat()

    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": moved.isoformat(), "exam_context_id": exam.id,
        "title": "Assistant block"})
    chip = f'.cal-ghost[data-proposal-id="{filed["proposal_id"]}"]'
    _wait(wimi_page, f"!!document.querySelector('{chip}')",
          what="the ghost that proves the reload ran")
    assert wimi_page.eval_js(_ACTIVE_DATE) == moved.isoformat(), (
        "focus left the grid when the assistant's proposal redrew it")

    back = "ArrowRight" if key == "ArrowLeft" else "ArrowLeft"
    real_key(wimi_page, back)
    assert _wait(wimi_page, _ACTIVE_DATE, what="the next arrow key") == start.isoformat()
