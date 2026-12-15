"""Regression: the calendar's plan dialog offers banks from other exams (#989).

Owner decision 4: the plan dialog is one of the places a bank is linked to
more exams. The bank select lists the banks on the chosen exam, then a
*From your other exams* group. Saving a plan with one of those lists the bank
on the plan's exam (``addQuestionSourceToExam``) before the plan is written,
so the plan passes the junction-table fit check; nothing is copied.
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


def _wait(page: WimiPage, expr: str, *, what: str, tries: int = 300) -> None:
    for _ in range(tries):
        if page.eval_js(expr):
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.mark.slow
@pytest.mark.regression
def test_a_bank_from_another_exam_is_listed_on_the_plans_exam(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    here = db.create_exam_context(exam_name="Plan Exam")
    there = db.create_exam_context(exam_name="Other Exam")
    mine = db.create_question_source("UWorld", exam_ids=[here.id])
    theirs = db.create_question_source("Amboss", exam_ids=[there.id])
    rows_before = db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"]
    day = date.today() + timedelta(days=2)

    wimi_page.goto("calendar")
    _wait(wimi_page, _READY, what="the calendar gate to release")
    wimi_page.locator(css="#cal-plan").click()
    _wait(wimi_page, "!document.getElementById('cal-plan-modal').hidden", what="the Plan dialog", tries=50)
    wimi_page.eval_js(f"""
        (() => {{
            const ex = document.getElementById('cal-plan-exam');
            ex.value = '{here.id}';
            ex.dispatchEvent(new Event('change', {{bubbles: true}}));
        }})()
    """)
    _wait(wimi_page, "!!document.querySelector('#cal-plan-bank optgroup')",
          what="the bank select to fill", tries=100)

    groups = wimi_page.eval_js("""
        (() => {
            const sel = document.getElementById('cal-plan-bank');
            const top = [...sel.children].filter(n => n.tagName === 'OPTION' && n.value).map(o => +o.value);
            const g = sel.querySelector('optgroup');
            return {top, label: g.label, other: [...g.querySelectorAll('option')].map(o => +o.value)};
        })()
    """)
    assert groups == {"top": [mine.id], "label": "From your other exams", "other": [theirs.id]}, groups

    wimi_page.eval_js(f"""
        (() => {{
            document.getElementById('cal-plan-bank').value = '{theirs.id}';
            document.getElementById('cal-plan-date').value = '{day.isoformat()}';
        }})()
    """)
    wimi_page.locator(css="#cal-plan-save").click()
    _wait(wimi_page, "document.getElementById('cal-plan-modal').hidden", what="the dialog to close", tries=100)

    plan = db.fetchone("SELECT exam_context_id, question_source_id FROM planned_sessions")
    assert (plan["exam_context_id"], plan["question_source_id"]) == (here.id, theirs.id)
    assert db.get_question_source(theirs.id).exam_ids == sorted([here.id, there.id])
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"] == rows_before
