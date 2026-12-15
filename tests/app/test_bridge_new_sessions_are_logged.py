"""#831 Wave 2: the ways in to a session make a NEW (logged) one.

Session setup sends no totals, and neither does a planned start, so the
bridge reads "no totals" as a new session counted from its entries. A caller
that still sends both (a plugin, every older test seed) makes the older,
typed kind. *Finish session* is the one way a new session completes, refused
while a draft remains (#714). The entry browser's Result filter and the
header's correct count reach the page through the browsing slots.
"""
import json
from datetime import date

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase


@pytest.fixture
def env(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "m", error_logger=None)
    master.bootstrap_first_user(username="admin", display_name="Admin")
    db = UserDatabase(db_path=tmp_path / "u.db", user_id=1, username="t")
    exam = db.create_exam_context(exam_name="Wave 2", exam_description="")
    subject = db.create_subject_node(exam_context="Wave 2", name="Cardio",
                                     level_type="System")
    db.conn.commit()
    bridge = DatabaseBridge(master_db=master, user_db=db)
    yield bridge, db, exam.id, subject.id
    db.close()
    master.close()


def _ok(raw):
    payload = json.loads(raw)
    assert payload["success"], payload
    return payload.get("data")


def _create(bridge, exam_id, **extra):
    return _ok(bridge.createReviewSession(json.dumps({
        "exam_context_id": exam_id, "date_encountered": date.today().isoformat(),
        "session_kind": "practice", **extra})))


def test_no_totals_makes_a_logged_session_at_zero(env):
    bridge, db, exam_id, _ = env
    made = _create(bridge, exam_id)
    assert made["totals_source"] == "logged"
    assert (made["total_questions"], made["total_incorrect"]) == (0, 0)


def test_totals_still_make_a_typed_session(env):
    """The negative arm: a caller sending both keeps the older kind."""
    bridge, db, exam_id, _ = env
    made = _create(bridge, exam_id, total_questions=20, total_incorrect=4)
    assert made["totals_source"] == "typed"
    assert (made["total_questions"], made["total_incorrect"]) == (20, 4)


def test_a_planned_start_without_totals_is_logged(env):
    bridge, db, exam_id, _ = env
    plan = db.create_planned_session(date.today(), exam_context_id=exam_id, title="Plan")
    db.conn.commit()
    out = _ok(bridge.startPlannedSession(plan["id"], json.dumps(
        {"session_kind": "practice"})))
    assert out["review_session"]["totals_source"] == "logged"
    typed_plan = db.create_planned_session(date.today(), exam_context_id=exam_id, title="P2")
    db.conn.commit()
    out = _ok(bridge.startPlannedSession(typed_plan["id"], json.dumps(
        {"total_questions": 10, "total_incorrect": 2})))
    assert out["review_session"]["totals_source"] == "typed"


def test_a_planned_start_still_refuses_a_non_number(env):
    bridge, db, exam_id, _ = env
    plan = db.create_planned_session(date.today(), exam_context_id=exam_id, title="Plan")
    db.conn.commit()
    payload = json.loads(bridge.startPlannedSession(plan["id"], json.dumps(
        {"total_questions": "ten", "total_incorrect": 1})))
    assert not payload["success"] and "whole number" in payload["error"]


def test_finish_is_refused_while_a_draft_remains_then_completes(env):
    bridge, db, exam_id, subject_id = env
    sid = _create(bridge, exam_id)["id"]
    db.create_question_entry(review_session_id=sid, user_answer="", correct_answer="", is_correct=True,
                             primary_subject_ids=[subject_id])
    draft = db.create_question_entry(review_session_id=sid, user_answer="A", correct_answer="",
                                     primary_subject_ids=[subject_id])
    assert draft.is_draft
    refused = json.loads(bridge.finishReviewSession(sid))
    assert not refused["success"] and "1 entry is still a draft" in refused["error"]
    assert db.get_review_session(sid).session_status != "completed"
    db.delete_question_entry(draft.id)
    done = _ok(bridge.finishReviewSession(sid))
    assert done["session_status"] == "completed"
    assert db.get_review_session(sid).session_status == "completed"


def test_finish_is_refused_on_a_typed_session(env):
    bridge, db, exam_id, _ = env
    sid = _create(bridge, exam_id, total_questions=10, total_incorrect=2)["id"]
    refused = json.loads(bridge.finishReviewSession(sid))
    assert not refused["success"] and "completes itself" in refused["error"]


def test_the_result_filter_and_the_correct_count(env):
    bridge, db, exam_id, subject_id = env
    sid = _create(bridge, exam_id)["id"]
    right = db.create_question_entry(review_session_id=sid, user_answer="", correct_answer="", is_correct=True,
                                     primary_subject_ids=[subject_id])
    wrong = db.create_question_entry(review_session_id=sid, user_answer="A", correct_answer="",
                                     primary_subject_ids=[subject_id])

    def ids(**params):
        data = _ok(bridge.getEntriesPaginated(json.dumps(
            {"exam_context_id": exam_id, **params})))
        return sorted(e["id"] for e in data["entries"])

    assert ids() == sorted([right.id, wrong.id])
    assert ids(is_correct=False) == [wrong.id]
    assert ids(is_correct=True) == [right.id]
    stats = _ok(bridge.getEntryStatistics(str(exam_id)))
    assert (stats["correct"], stats["incorrect"], stats["total"]) == (1, 1, 2)


def test_the_session_filter_list_says_which_kind_a_session_is(env):
    bridge, db, exam_id, _ = env
    _create(bridge, exam_id)
    rows = _ok(bridge.getSessionsForFilter(exam_id))
    assert rows[0]["totals_source"] == "logged"


def test_finish_with_nothing_logged_is_refused_then_one_entry_finishes(env):
    """Owner, on #1069: an empty new session is not a sitting of 0 questions."""
    bridge, db, exam_id, subject_id = env
    sid = _create(bridge, exam_id)["id"]
    refused = json.loads(bridge.finishReviewSession(sid))
    assert not refused["success"] and "Nothing is logged" in refused["error"], refused
    assert db.get_review_session(sid).session_status != "completed"
    # Positive control: one entry logged, and Finish works.
    db.create_question_entry(review_session_id=sid, user_answer="", correct_answer="",
                             is_correct=True, primary_subject_ids=[subject_id])
    assert _ok(bridge.finishReviewSession(sid))["session_status"] == "completed"


def test_the_calendar_range_says_which_kind_a_session_is(env):
    bridge, db, exam_id, _ = env
    logged = _create(bridge, exam_id)["id"]
    typed = _create(bridge, exam_id, total_questions=10, total_incorrect=2)["id"]
    today = date.today()
    sessions = {s["id"]: s for s in db.get_calendar_range(today, today)["sessions"]}
    assert sessions[logged]["totals_source"] == "logged"
    assert sessions[logged]["total_questions"] == 0
    assert sessions[typed]["totals_source"] == "typed"


def test_editing_a_new_session_never_writes_its_totals(env):
    """#1069's manual check: whatever Edit Session's hidden inputs hold, a
    new session's stored placeholder (1, 0) is never written."""
    bridge, db, exam_id, _ = env
    sid = _create(bridge, exam_id)["id"]
    refused = json.loads(bridge.updateReviewSession(sid, json.dumps(
        {"session_name": "Renamed", "total_questions": 99, "total_incorrect": 50})))
    assert not refused["success"] and "counts its questions" in refused["error"], refused
    assert _ok(bridge.updateReviewSession(sid, json.dumps({"session_name": "Renamed"})))
    row = db.conn.execute("SELECT session_name, total_questions, total_incorrect"
                          " FROM review_sessions WHERE id = ?", (sid,)).fetchone()
    assert tuple(row) == ("Renamed", 1, 0)
