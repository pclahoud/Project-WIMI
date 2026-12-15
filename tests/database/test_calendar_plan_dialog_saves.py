"""What the Calendar's Plan dialog saves, in edit and in create: the database
halves of #1043 (edit half), #1044, #1047 and #1048.

- **#1043**: an occurrence with no row of its own is edited by materialising
  its row first (as Skip and Start do) and editing that row; the series and
  every other occurrence are untouched.
- **#1044**: an occurrence's own row cannot move to another day. The range
  read finds that row by series and day, so a moved row was drawn nowhere and
  the generated occurrence came back on the old day.
- **#1047**: a template fills only a field the caller did not name. A field
  named as ``None`` is what the student cleared, and stays cleared.
- **#1048**: a series that ends before it starts, or before its first
  session, falls on no day and is refused with a sentence.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from database.exceptions import PlannedSessionError
from database.user_db import UserDatabase

TUE = date(2026, 11, 17)          # a Tuesday
THU = date(2026, 11, 19)


@pytest.fixture
def db(tmp_path):
    instance = UserDatabase(tmp_path / "dialog.db", user_id=1, username="dialog_user")
    yield instance
    try:
        instance.close()
    except Exception:
        pass


@pytest.fixture
def exam(db):
    return db.create_exam_context(exam_name="Step X")


def _drawn(db, day):
    return [p for p in db.get_calendar_range(day, day)["planned"]]


# ---------------------------------------------------------------- #1043, edit half


@pytest.mark.database
def test_editing_a_generated_occurrence_edits_only_that_date(db):
    series = db.create_planned_session(TUE, title="Weekly", recurrence_rule="FREQ=WEEKLY;BYDAY=TU")
    later = TUE + timedelta(days=14)
    occurrence = _drawn(db, later)[0]
    assert occurrence["id"] is None and occurrence["series_id"] == series["id"]

    row = db.materialise_occurrence(occurrence["series_id"], occurrence["planned_date"])
    db.update_planned_session(row["id"], title="Just this one", planned_start_time="07:30",
                              planned_date=later.isoformat())

    edited = _drawn(db, later)
    assert [(p["id"], p["title"], p["planned_start_time"]) for p in edited] == [
        (row["id"], "Just this one", "07:30")]
    assert [p["title"] for p in _drawn(db, TUE + timedelta(days=7))] == ["Weekly"]
    assert db.get_planned_session(series["id"])["title"] == "Weekly"


# ---------------------------------------------------------------- #1044


@pytest.mark.database
def test_an_occurrence_row_cannot_move_to_another_day(db):
    series = db.create_planned_session(TUE, title="Weekly", recurrence_rule="FREQ=WEEKLY;BYDAY=TH")
    row = db.materialise_occurrence(series["id"], THU)
    with pytest.raises(PlannedSessionError) as exc:
        db.update_planned_session(row["id"], planned_date=(THU + timedelta(days=1)).isoformat())
    assert "stays on its own day" in str(exc.value)
    # Nothing moved: the row is still on its day and still the one drawn there.
    assert db.get_planned_session(row["id"])["planned_date"] == THU.isoformat()
    assert [p["id"] for p in _drawn(db, THU)] == [row["id"]]
    assert _drawn(db, THU + timedelta(days=1)) == []


@pytest.mark.database
def test_moving_onto_a_day_with_its_own_row_is_a_sentence_not_a_unique_error(db):
    series = db.create_planned_session(TUE, recurrence_rule="FREQ=WEEKLY;BYDAY=TH")
    a = db.materialise_occurrence(series["id"], THU)
    db.materialise_occurrence(series["id"], THU + timedelta(days=7))
    with pytest.raises(PlannedSessionError) as exc:
        db.update_planned_session(a["id"], planned_date=(THU + timedelta(days=7)).isoformat())
    assert "UNIQUE" not in str(exc.value) and "own day" in str(exc.value)


@pytest.mark.database
def test_an_occurrence_row_keeps_its_day_when_the_date_is_resent(db):
    """The dialog sends the date it shows; an unchanged date is not a move."""
    series = db.create_planned_session(TUE, recurrence_rule="FREQ=WEEKLY;BYDAY=TH")
    row = db.materialise_occurrence(series["id"], THU)
    out = db.update_planned_session(row["id"], planned_date=THU.isoformat(), notes="kept")
    assert (out["planned_date"], out["notes"]) == (THU.isoformat(), "kept")


@pytest.mark.database
def test_a_plain_plan_still_moves(db):
    p = db.create_planned_session(TUE, title="Once")
    out = db.update_planned_session(p["id"], planned_date=THU.isoformat())
    assert out["planned_date"] == THU.isoformat()


# ---------------------------------------------------------------- #1047


@pytest.fixture
def template(db, exam):
    bank = db.create_question_source(source_name="UW", exam_context=exam.exam_name)
    return db.create_session_template("Morning UW", exam_context_id=exam.id, question_source_id=bank.id,
                                      default_start_time="07:00", default_duration_minutes=60,
                                      default_questions=40)


@pytest.mark.database
def test_a_field_named_as_none_is_not_refilled_from_the_template(db, template):
    p = db.create_planned_session(TUE, template_id=template["id"], exam_context_id=None,
                                  question_source_id=None, planned_start_time=None,
                                  planned_duration_minutes=None, planned_questions=None, title=None)
    assert (p["exam_context_id"], p["question_source_id"], p["planned_start_time"],
            p["planned_duration_minutes"], p["planned_questions"], p["title"]) == (
        None, None, None, None, None, None)
    assert p["template_id"] == template["id"]


@pytest.mark.database
def test_an_omitted_field_is_still_filled_from_the_template(db, template, exam):
    p = db.create_planned_session(TUE, template_id=template["id"])
    assert (p["exam_context_id"], p["planned_start_time"], p["planned_duration_minutes"],
            p["planned_questions"], p["title"]) == (exam.id, "07:00", 60, 40, "Morning UW")


@pytest.mark.database
def test_normalise_keeps_both_rules_for_the_assistant(db, template):
    """``normalise_planned_fields`` is the assistant's check as well; it never
    names a template, so its fields are exactly what it sent."""
    f = db.normalise_planned_fields(TUE, title=None, planned_start_time="09:00")
    assert (f["title"], f["planned_start_time"], f["exam_context_id"]) == (None, "09:00", None)


# ---------------------------------------------------------------- #1048


@pytest.mark.database
@pytest.mark.parametrize("rule, fragment", [
    ("FREQ=WEEKLY;BYDAY=TU;UNTIL=20261110", "before it starts"),
    ("FREQ=WEEKLY;BYDAY=FR;UNTIL=20261118", "before its first session"),
    ("FREQ=WEEKLY;BYDAY=TU;COUNT=0", "COUNT must be between 1 and 520"),
])
def test_a_series_that_falls_on_no_day_is_refused(db, rule, fragment):
    with pytest.raises(PlannedSessionError) as exc:
        db.create_planned_session(TUE, recurrence_rule=rule)
    assert fragment in str(exc.value)
    assert db.fetchall("SELECT id FROM planned_sessions") == []


@pytest.mark.database
def test_a_series_ending_on_its_first_day_is_one_session(db):
    p = db.create_planned_session(TUE, recurrence_rule="FREQ=WEEKLY;BYDAY=TU;UNTIL=20261117")
    assert p["recurrence_rule"].endswith("UNTIL=20261117")
    assert [x["planned_date"] for x in db.get_calendar_range(TUE, TUE + timedelta(days=30))["planned"]] == [
        TUE.isoformat()]


@pytest.mark.database
def test_moving_a_series_start_past_its_end_is_refused(db):
    p = db.create_planned_session(TUE, recurrence_rule="FREQ=WEEKLY;BYDAY=TU;UNTIL=20261201")
    with pytest.raises(PlannedSessionError, match="before it starts"):
        db.update_planned_session(p["id"], planned_date="2026-12-08")
