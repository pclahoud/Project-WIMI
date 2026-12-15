"""A missed plan is drawn overdue, in words (#1051).

#778 decision 3 and chapter 34: a plan dated before today that was never
started *"stays on the calendar as overdue"*. The page drew it exactly like
an upcoming one. The marker is a word in the chip, so it is never colour
alone, and the scenario reads it from the ACCESSIBILITY tree, where a
colour-only or CSS-only marker would not appear.

Controls: on the same past day a STARTED plan is not overdue, and a future
plan is not overdue either, so a page marking everything cannot pass.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers.calendar_grid import monday_of, open_calendar, wait


def _chip_name(page: WimiPage, title: str) -> str:
    sel = f'#cal-grid .cal-event[data-kind="planned"]'
    count = page.eval_js(f"document.querySelectorAll('{sel}').length")
    for n in range(count):
        node = a11y.ax_node(page, sel, nth=n)
        if node["name"] and title in node["name"]:
            return node["name"]
    raise AssertionError(f"no planned chip named with {title!r}")


@pytest.mark.slow
@pytest.mark.regression
def test_a_past_planned_plan_is_overdue_and_says_so(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Overdue Exam")
    past = monday_of(date.today() - timedelta(days=14))
    db.create_planned_session(past, exam_context_id=exam.id, title="Missed block")
    started = db.create_planned_session(past, exam_context_id=exam.id, title="Done block")
    db.start_planned_session(started["id"], total_questions=10, total_incorrect=2)

    open_calendar(wimi_session, wimi_page, day=past.isoformat())
    a11y.enable(wimi_page)
    missed = _chip_name(wimi_page, "Missed block")
    done = _chip_name(wimi_page, "Done block")
    assert "overdue" in missed, missed
    assert "overdue" not in done, done
    label = wimi_page.eval_js(
        f"document.querySelector('#cal-grid td[data-date=\"{past.isoformat()}\"]').getAttribute('aria-label')")
    assert "1 overdue" in label, label

    # The day panel says it in a sentence, too.
    wimi_page.locator(css=f'#cal-grid td[data-date="{past.isoformat()}"]').click()
    wait(wimi_page, "!document.getElementById('cal-day-panel').hidden", what="the day panel")
    meta = wimi_page.eval_js("[...document.querySelectorAll('#cal-day-list .cal-day-meta')]"
                             ".map(p => p.textContent).join(' | ')")
    assert "overdue" in meta, meta


@pytest.mark.slow
@pytest.mark.regression
def test_a_future_plan_is_not_overdue(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Future Exam")
    ahead = monday_of(date.today() + timedelta(days=14))
    db.create_planned_session(ahead, exam_context_id=exam.id, title="Coming block")

    open_calendar(wimi_session, wimi_page, day=ahead.isoformat())
    a11y.enable(wimi_page)
    coming = _chip_name(wimi_page, "Coming block")
    assert "overdue" not in coming, coming
    assert wimi_page.eval_js("document.querySelectorAll('[data-overdue]').length") == 0
