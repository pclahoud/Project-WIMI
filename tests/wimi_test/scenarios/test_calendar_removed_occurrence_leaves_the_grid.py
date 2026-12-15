"""A removed occurrence of a weekly series leaves the grid (#1049).

Remove on one occurrence says it *"removes only this occurrence"*, and it
writes ``status='cancelled'`` -- but the grid kept drawing the occurrence as
a planned chip, with nothing saying it was cancelled, and pressing Remove
again on it cancelled it again and changed nothing.

Driven with real clicks: the chip opens the day, the day panel's Remove
opens the dialog, its Remove confirms. The Wednesday occurrence of the same
series is the positive control -- it must still be drawn, so an empty grid
cannot pass.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.calendar_grid import cell, monday_of, open_calendar, wait


@pytest.mark.slow
@pytest.mark.regression
def test_a_removed_occurrence_is_not_drawn_and_offers_no_second_remove(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Series Exam")
    monday = monday_of(date.today() + timedelta(days=14))
    mon, wed = monday.isoformat(), (monday + timedelta(days=2)).isoformat()
    series = db.create_planned_session(monday, exam_context_id=exam.id, title="Weekly",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO,WE")
    # Remove is offered on an occurrence with its own row (the report's
    # path was Skip first, which materialises it).
    db.materialise_occurrence(series["id"], monday)

    open_calendar(wimi_session, wimi_page, day=mon)
    assert cell(wimi_page, mon)["kinds"] == ["planned"]
    assert cell(wimi_page, wed)["kinds"] == ["planned"]

    wimi_page.locator(css=f'#cal-grid td[data-date="{mon}"] .cal-event[data-kind="planned"]').click()
    remove = '#cal-day-list li[data-planned-id] [data-action="remove"]'
    wait(wimi_page, f"!!document.querySelector('{remove}')", what="the day panel's Remove")
    wimi_page.locator(css=remove).click()
    wait(wimi_page, "!document.getElementById('cal-remove-modal').hidden", what="the Remove dialog")
    wimi_page.locator(css="#cal-remove-confirm").click()

    def cancelled() -> bool:
        row = db.fetchone("SELECT status FROM planned_sessions WHERE recurrence_parent_id = ?"
                          " AND planned_date = ?", (series["id"], mon))
        return bool(row) and row["status"] == "cancelled"

    for _ in range(100):
        if cancelled():
            break
        wimi_page.wait_for_timeout(100)
    assert cancelled(), "the occurrence was never cancelled"

    wait(wimi_page, f"!document.querySelector('#cal-grid td[data-date=\"{mon}\"] .cal-event')",
         what="the cancelled occurrence to leave the grid", tries=50)
    monday_cell = cell(wimi_page, mon)
    assert monday_cell["kinds"] == [], monday_cell
    assert "item" not in monday_cell["label"], monday_cell
    # Positive control: the rest of the series is still on the calendar.
    assert cell(wimi_page, wed)["kinds"] == ["planned"]

    # The day panel still lists it, as cancelled, with no second Remove for
    # the date. Remove series (#1003) stays: the series is still reachable.
    item = wimi_page.eval_js(
        "(() => { const li = document.querySelector('#cal-day-list li[data-planned-id]');"
        " return li ? { text: li.textContent, remove: !!li.querySelector('[data-action=remove]'),"
        "   buttons: [...li.querySelectorAll('button')].map(b => b.textContent.trim()) } : null; })()")
    assert item is not None, "the day panel no longer lists the cancelled occurrence"
    assert "canceled" in item["text"], item  # the page says it in American English (#1070)
    assert item["remove"] is False, item
    assert "Plan again" in item["buttons"], item
    assert "Remove series" in item["buttons"], item
