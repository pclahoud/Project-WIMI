"""#1117 Wave 4: a plan an assistant made or changed carries "Entered by the
AI assistant" in the Calendar's day panel (a bubble with Undo) and in words
on its chip, with real presses and real typing.

* **An edit clears it:** the assistant made a plan
  (``plans.create_planned_session``); the student opens Edit, types a title
  of their own and saves. The bubble and the chip's words go, and the
  store's mark is cleared.
* **Undo works:** the assistant changed the title of the student's own plan
  (``plans.change_planned_session``); that bubble's Undo puts the student's
  title back in the database and on the page.
"""
from __future__ import annotations

from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.screen_driving import press
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type

MINE = "My own block"


def _bubble(plan_id: int) -> str:
    return f'.assistant-mark[data-mark-key="cal-plan-mark-{plan_id}"]'


def _title(db, plan_id: int):
    return db.fetchone("SELECT title FROM planned_sessions WHERE id = ?", (plan_id,))["title"]


def _chip_says(plan_id: int) -> str:
    return (f"Array.from(document.querySelectorAll('#cal-day-list li[data-planned-id=\"{plan_id}\"]"
            f" .cal-event-assistant')).length > 0")


@pytest.mark.slow
@pytest.mark.regression
def test_a_plan_bubble_clears_on_edit_and_undoes(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    today = date.today().isoformat()
    exam = db.create_exam_context(exam_name="W1117 calendar", exam_description="")
    made = apply_now(db, "plans.create_planned_session", {
        "planned_date": today, "exam_context_id": exam.id,
        "title": "Assistant block"})["result"]["planned_id"]
    own = db.create_planned_session(today, exam_context_id=exam.id, title="Student block")
    own_id = own["id"] if isinstance(own, dict) else own.id
    apply_now(db, "plans.change_planned_session", {"planned_id": own_id,
                                                   "title": "Renamed by the assistant"})

    wimi_page.goto("calendar", query={"date": today})
    assert poll(wimi_page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                           f" && !!document.querySelector('{_bubble(made)}')"
                           f" && !!document.querySelector('{_bubble(own_id)}')"), \
        wimi_page.eval_js("Array.from(document.querySelectorAll('.assistant-mark'))"
                          ".map(b => b.dataset.markKey)")
    assert wimi_page.eval_js(_chip_says(made)), "the plan's chip does not say who made it"

    # The student edits the assistant's plan: Edit, a title of their own, Save.
    press(wimi_page, f"#cal-day-list li[data-planned-id=\"{made}\"] .cal-day-actions button:nth-child(2)")
    assert poll(wimi_page, "!document.getElementById('cal-plan-modal')"
                           " || !document.getElementById('cal-plan-modal').hidden")
    real_click(wimi_page, centre_of(wimi_page, "#cal-plan-title-input"))
    wimi_page.eval_js("document.getElementById('cal-plan-title-input').select(); true")
    real_type(wimi_page, MINE)
    press(wimi_page, "#cal-plan-save")
    waited = 0
    while _title(db, made) != MINE and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _title(db, made) == MINE
    assert poll(wimi_page, f"!document.querySelector('{_bubble(made)}') && !({_chip_says(made)})"
                           f" && !!document.querySelector('{_bubble(own_id)}')"), \
        "the student's edit left the assistant's bubble up, or took the other plan's"
    assert db.get_assistant_marks("planned_session", [made]) == []

    # Undo the assistant's change to the student's own plan.
    press(wimi_page, f"{_bubble(own_id)} [data-testid=assistant-mark-undo]")
    waited = 0
    while _title(db, own_id) != "Student block" and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _title(db, own_id) == "Student block"
    assert poll(wimi_page, f"!document.querySelector('{_bubble(own_id)}')"
                           f" && document.querySelector('#cal-day-list li[data-planned-id=\"{own_id}\"]')"
                           ".textContent.includes('Student block')")
