"""The dashboard reminder reads correctly for an untitled plan, and Open
calendar for a series occurrence opens on that occurrence's day (#1057
items 1 and 2).

#1057, seen on master ``dfd11fe8``:

1. *"label() falls back to plan.exam_name, which plan dicts never carry. So
   an untitled plan reads 'You planned a planned session for today'."*
2. *"Open calendar (:50) for an occurrence without its own row omits
   ?date=, so the page opens on today rather than on the overdue day."*

Items 3 (the question-count error) is covered by
``tests/app/test_bridge_calendar_plan_start.py``; item 4 (the Plan dialog's
view after a save) is not this file's.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

NOTICE_SHOWN = "document.getElementById('session-reminder-notice').hidden === false"
TEXT = "document.getElementById('session-reminder-text').textContent"
BYDAY = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


@pytest.mark.slow
@pytest.mark.regression
def test_an_untitled_plan_is_named_by_its_exam_or_needs_no_name(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Renal Exam")
    today = date.today()
    missed = today - timedelta(days=2)
    db.create_planned_session(today, exam_context_id=exam.id)       # untitled, with an exam
    db.create_planned_session(missed)                                # untitled, no exam

    wimi_page.goto("dashboard")
    assert poll(wimi_page, NOTICE_SHOWN, timeout_ms=30000), "the reminder never appeared"
    text = wimi_page.eval_js(TEXT)
    assert "a planned session" not in text, text
    assert "You planned a Renal Exam session for today." in text, text
    assert f"A session you planned for {missed.isoformat()} has not happened yet." in text, text


@pytest.mark.slow
@pytest.mark.regression
def test_open_calendar_for_a_series_occurrence_opens_on_its_day(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Series Exam")
    missed = date.today() - timedelta(days=3)
    # One occurrence, three days ago: overdue, generated on read, no row.
    db.create_planned_session(missed, exam_context_id=exam.id, title="Weekly cardio",
                              recurrence_rule=f"FREQ=WEEKLY;BYDAY={BYDAY[missed.weekday()]};COUNT=1")

    wimi_page.goto("dashboard")
    assert poll(wimi_page, NOTICE_SHOWN, timeout_ms=30000), "the reminder never appeared"
    assert wimi_page.eval_js(
        "document.getElementById('session-reminder-start').textContent") == "Open calendar"

    real_click(wimi_page, centre_of(wimi_page, '[data-testid="dashboard-session-reminder-start"]'))
    assert poll(wimi_page, "window.location.href.includes('calendar.html')", timeout_ms=10000)
    assert poll(wimi_page, "!!window.CalendarState && window.CalendarState.isLoading === false",
                timeout_ms=30000), "the calendar never loaded"
    assert wimi_page.eval_js("window.CalendarState.selectedDay") == missed.isoformat()
