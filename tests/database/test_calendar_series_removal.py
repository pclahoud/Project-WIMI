"""Removing a weekly series from the Calendar asks each time (#1003, owner
2026-11-17), and the end-here choice is plan_series_removal's rule applied by
ONE method that the assistant's removal uses too.

- *End the series here* (``end_planned_series``): the series ends the day
  before its next unstarted date, and every started occurrence keeps its row
  and its link to its review session (owner's answer 4(b) on #984).
- *Delete it entirely* is ``delete_planned_session``'s cascade, unchanged.
- With nothing started there is nothing to keep: end-here deletes it.
- Logged review sessions survive both.

``test_the_proposal_apply_goes_through_the_same_method`` is the guard that
the Calendar and the assistant cannot drift apart again.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from database import proposal_ops
from database.exceptions import PlannedSessionError
from database.user_db import UserDatabase

MON = date(2026, 10, 12)   # a Monday


@pytest.fixture
def db(tmp_path):
    instance = UserDatabase(tmp_path / "series.db", user_id=1, username="series_user")
    yield instance
    try:
        instance.close()
    except Exception:
        pass


@pytest.fixture
def exam(db):
    return db.create_exam_context(exam_name="Step X")


def _count(db, table, where="1=1", params=()):
    return db.fetchone(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", params)["n"]


def _series(db, exam, rule="FREQ=WEEKLY;BYDAY=MO"):
    return db.create_planned_session(MON, exam_context_id=exam.id, title="Weekly",
                                     recurrence_rule=rule)


def _start(db, series, day):
    return db.start_planned_session(series["id"], total_questions=10, total_incorrect=2,
                                    occurrence_date=day)


@pytest.mark.database
def test_end_here_keeps_every_started_occurrence_and_its_session(db, exam):
    series = _series(db, exam)
    _start(db, series, MON)
    _start(db, series, MON + timedelta(days=7))
    out = db.end_planned_series(series["id"])
    assert out["applied"] == "end"
    assert out["until"] == (MON + timedelta(days=13)).isoformat()
    assert out["first_removed"] == (MON + timedelta(days=14)).isoformat()
    row = db.get_planned_session(series["id"])
    assert row is not None and "UNTIL=20261025" in row["recurrence_rule"]
    assert _count(db, "planned_sessions", "status = 'started' AND recurrence_parent_id = ?",
                  (series["id"],)) == 2
    assert _count(db, "review_sessions") == 2
    assert _count(db, "planned_sessions", "review_session_id IS NOT NULL") == 2
    # Nothing is drawn after the end; both started days still are.
    drawn = [p["planned_date"] for p in
             db.get_calendar_range(MON, MON + timedelta(days=60))["planned"]]
    assert drawn == [MON.isoformat(), (MON + timedelta(days=7)).isoformat()]


@pytest.mark.database
def test_delete_entirely_takes_the_started_rows_and_leaves_the_sessions(db, exam):
    series = _series(db, exam)
    _start(db, series, MON)
    assert db.delete_planned_session(series["id"]) is True
    assert _count(db, "planned_sessions") == 0
    assert _count(db, "review_sessions") == 1


@pytest.mark.database
def test_end_here_with_nothing_started_deletes_the_series(db, exam):
    series = _series(db, exam)
    skipped = db.materialise_occurrence(series["id"], MON + timedelta(days=7))
    db.set_planned_session_status(skipped["id"], "skipped")
    plan = db.plan_series_removal(series["id"])
    assert plan["action"] == "delete" and plan["started"] == []
    out = db.end_planned_series(series["id"])
    assert out["applied"] == "delete"
    assert _count(db, "planned_sessions") == 0


@pytest.mark.database
def test_end_here_refuses_a_series_with_nothing_left(db, exam):
    series = _series(db, exam, rule="FREQ=WEEKLY;BYDAY=MO;COUNT=1")
    _start(db, series, MON)
    with pytest.raises(PlannedSessionError, match="already been started"):
        db.end_planned_series(series["id"])
    # Delete entirely is still the way out, and keeps the session.
    db.delete_planned_session(series["id"])
    assert _count(db, "planned_sessions") == 0 and _count(db, "review_sessions") == 1


@pytest.mark.database
def test_end_here_refuses_a_plan_that_is_not_a_series(db, exam):
    plan = db.create_planned_session(MON, exam_context_id=exam.id)
    with pytest.raises(PlannedSessionError, match="not a series"):
        db.end_planned_series(plan["id"])
    assert db.get_planned_session(plan["id"]) is not None


@pytest.mark.database
def test_the_proposal_apply_goes_through_the_same_method(db, exam, monkeypatch):
    """The assistant's accepted removal applies through end_planned_series,
    so the two paths share one apply as well as one planner."""
    proposal_ops.register_builtin_ops()
    series = _series(db, exam)
    _start(db, series, MON)
    calls = []
    real = db.end_planned_series

    def spy(series_id, **kwargs):
        calls.append(series_id)
        return real(series_id, **kwargs)

    monkeypatch.setattr(db, "end_planned_series", spy)
    filed = db.create_proposal("plans.remove_planned_session", {"planned_id": series["id"]})
    db.apply_proposals([filed["proposal_id"]], surface="calendar")
    assert calls == [series["id"]]
    assert "UNTIL=" in db.get_planned_session(series["id"])["recurrence_rule"]
