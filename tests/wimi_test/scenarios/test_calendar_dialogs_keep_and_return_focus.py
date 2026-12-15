"""The calendar's dialogs keep focus, close on Escape and give focus back
(#1056 items 2, 3 and 4).

2. A click on the backdrop left the plan dialog open with focus on
   ``<body>``, and Escape (heard on the backdrop only) then did nothing.
3. Cancel or Escape on the EDIT dialog sent focus to *Plan a session*
   rather than the Edit button that opened it; Accept or Reject on a
   proposal card left focus on ``<body>``.
4. The Remove dialog focused its destructive Remove button.

Everything is driven with real mouse and keys through CDP. The toolbar's
*Plan a session* returning focus to itself is the control for item 3: the
Edit case asserts a DIFFERENT invoker, so a page that always focuses the
toolbar button fails it.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from database import proposal_ops
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.a11y import real_key
from _helpers.calendar_grid import active, click_at, monday_of, open_calendar, wait, wait_active

_PLAN_OPEN = "!document.getElementById('cal-plan-modal').hidden"
_PLAN_SHUT = "document.getElementById('cal-plan-modal').hidden"


def _seed(session: WimiTestSession):
    db = session.user.db
    exam = db.create_exam_context(exam_name="Focus Exam")
    day = monday_of(date.today() + timedelta(days=14)) + timedelta(days=1)
    plan = db.create_planned_session(day, exam_context_id=exam.id, title="Focus plan")
    return db, exam, day.isoformat(), plan


def _open_day(page: WimiPage, day: str) -> None:
    page.locator(css=f'#cal-grid td[data-date="{day}"] .cal-event[data-kind="planned"]').click()
    wait(page, "!document.getElementById('cal-day-panel').hidden", what="the day panel")


@pytest.mark.slow
@pytest.mark.regression
def test_a_backdrop_click_keeps_focus_and_escape_still_closes(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    _seed(wimi_session)
    open_calendar(wimi_session, wimi_page)
    wimi_page.locator(css="#cal-plan").click()
    wait(wimi_page, _PLAN_OPEN, what="the plan dialog")
    wait_active(wimi_page, lambda a: a.get("inPlan"), what="focus inside the dialog")
    # Inside the backdrop, outside the dialog's box: the top-left corner.
    click_at(wimi_page, 4, 4)
    after = active(wimi_page)
    assert wimi_page.eval_js(_PLAN_OPEN), "a stray click should not close a dialog holding typed fields"
    assert after.get("inPlan"), f"focus left the dialog: {after!r}"
    real_key(wimi_page, "Escape")
    wait(wimi_page, _PLAN_SHUT, what="Escape to close the dialog", tries=30)
    wait_active(wimi_page, lambda a: a.get("id") == "cal-plan", what="the Plan a session button")


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("how", ["escape", "cancel"])
def test_closing_the_edit_dialog_returns_to_the_edit_button(
        wimi_session: WimiTestSession, wimi_page: WimiPage, how: str) -> None:
    _db, _exam, day, plan = _seed(wimi_session)
    open_calendar(wimi_session, wimi_page, day=day)
    _open_day(wimi_page, day)
    edit = f'#cal-day-list li[data-planned-id="{plan["id"]}"] .cal-day-actions button:nth-child(2)'
    assert wimi_page.eval_js(f"document.querySelector('{edit}').textContent") == "Edit"
    wimi_page.locator(css=edit).click()
    wait(wimi_page, _PLAN_OPEN, what="the edit dialog")
    wait_active(wimi_page, lambda a: a.get("inPlan"), what="focus inside the dialog")
    if how == "escape":
        real_key(wimi_page, "Escape")
    else:
        wimi_page.locator(css="#cal-plan-cancel").click()
    wait(wimi_page, _PLAN_SHUT, what="the edit dialog to close", tries=30)
    got = wait_active(wimi_page, lambda a: a.get("text") == "Edit",
                      what="the Edit button that opened the dialog")
    assert got.get("plannedId") == str(plan["id"]), got


@pytest.mark.slow
@pytest.mark.regression
def test_the_remove_dialog_focuses_cancel_and_returns_to_remove(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db, _exam, day, plan = _seed(wimi_session)
    open_calendar(wimi_session, wimi_page, day=day)
    _open_day(wimi_page, day)
    wimi_page.locator(css=f'#cal-day-list li[data-planned-id="{plan["id"]}"] .btn-danger-text').click()
    wait(wimi_page, "!document.getElementById('cal-remove-modal').hidden", what="the Remove dialog")
    wait_active(wimi_page, lambda a: a.get("id") == "cal-remove-cancel",
                what="the non-destructive Cancel")
    # Enter on the default button must not remove anything.
    real_key(wimi_page, "Enter")
    wait(wimi_page, "document.getElementById('cal-remove-modal').hidden", what="Cancel to close", tries=30)
    assert db.fetchone("SELECT COUNT(*) AS n FROM planned_sessions WHERE id = ?", (plan["id"],))["n"] == 1
    wait_active(wimi_page, lambda a: a.get("text") == "Remove", what="the Remove button")


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("action", ["accept", "reject"])
def test_deciding_a_proposal_leaves_focus_in_the_day_panel(
        wimi_session: WimiTestSession, wimi_page: WimiPage, action: str) -> None:
    proposal_ops.register_builtin_ops()
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Proposal Focus Exam")
    day = (monday_of(date.today() + timedelta(days=14)) + timedelta(days=2)).isoformat()
    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": day, "exam_context_id": exam.id, "title": "Assistant plan"})
    pid = filed["proposal_id"]
    open_calendar(wimi_session, wimi_page, day=day)
    card = f'li.cal-day-proposal[data-proposal-id="{pid}"]'
    wait(wimi_page, f"!!document.querySelector('{card} [data-action={action}]')", what="the card")
    wimi_page.locator(css=f'{card} [data-action="{action}"]').click()
    if action == "reject":
        # Reject may ask for an optional note first; confirm it if so.
        confirm = f'{card} [data-action="confirm-reject"]'
        for _ in range(20):
            if not wimi_page.eval_js(f"!!document.querySelector('{card}')"):
                break
            if wimi_page.eval_js(f"!!document.querySelector('{confirm}')"):
                wimi_page.locator(css=confirm).click()
                break
            wimi_page.wait_for_timeout(100)
    wait(wimi_page, f"!document.querySelector('{card}')", what="the card to go", tries=100)
    wait_active(wimi_page, lambda a: a.get("id") == "cal-day-heading", what="the day heading")
