"""A started plan's session is drawn on the day it is dated (#1053).

``indexByDay`` skipped every session linked to a plan and drew it through
the plan's chip, on the PLANNED day. A session dated another day -- the
setup form's date changed, or a future plan started today -- therefore
showed the study on a day the streak and the heatmap do not count (#286),
and when the two days were in different weeks the session was drawn
nowhere in the view that holds it.

Control: a plan started ON its own day still draws one chip there, not a
plan chip and a session chip for the same study.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.calendar_grid import cell, monday_of, open_calendar


def _session_id(db, planned_id: int) -> int:
    return db.fetchone("SELECT review_session_id FROM planned_sessions WHERE id = ?",
                       (planned_id,))["review_session_id"]


@pytest.mark.slow
@pytest.mark.regression
def test_the_session_is_drawn_on_its_own_day_and_the_plan_stays_started(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Moved Exam")
    monday = monday_of(date.today() - timedelta(days=21))
    wednesday, thursday = monday + timedelta(days=2), monday + timedelta(days=3)
    next_monday = monday + timedelta(days=7)

    moved = db.create_planned_session(monday, exam_context_id=exam.id, title="Moved")
    db.start_planned_session(moved["id"], total_questions=20, total_incorrect=5,
                             date_encountered=wednesday)
    same = db.create_planned_session(thursday, exam_context_id=exam.id, title="Same day")
    db.start_planned_session(same["id"], total_questions=20, total_incorrect=5)
    far = db.create_planned_session(monday + timedelta(days=1), exam_context_id=exam.id, title="Far")
    db.start_planned_session(far["id"], total_questions=20, total_incorrect=5,
                             date_encountered=next_monday)

    open_calendar(wimi_session, wimi_page, day=monday.isoformat())
    mon = cell(wimi_page, monday.isoformat())
    assert mon["kinds"] == ["planned"] and "started" in mon["texts"][0], mon
    wed = cell(wimi_page, wednesday.isoformat())
    assert wed["sessionIds"] == [str(_session_id(db, moved["id"]))], wed
    # Control: a plan studied on its own day is one chip, not two.
    thu = cell(wimi_page, thursday.isoformat())
    assert thu["kinds"] == ["planned"], thu

    # The plan is in the previous week; its session must still be drawn.
    open_calendar(wimi_session, wimi_page, day=next_monday.isoformat())
    nxt = cell(wimi_page, next_monday.isoformat())
    assert nxt["sessionIds"] == [str(_session_id(db, far["id"]))], nxt
