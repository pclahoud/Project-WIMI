"""Correct entries and new (logged) sessions in the domain (#831 Wave 0).

The owner's decisions (2026-11-17, #831): an entry is correct or incorrect;
a correct entry has the same fields as a mistake and is **never a draft**
once it has a subject; a new session's totals are **counted when read** from
its entries; an older (typed) session stays **mistake-only**; a new session
is completed only by *Finish session*; one rule decides whether an entry
counts toward completion (``not is_draft and not is_correct``).
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from database.exceptions import ReviewSessionError, ValidationError
from database.models import QuestionEntry, ReviewSession, missing_required_fields
from database.user_db import UserDatabase

pytestmark = pytest.mark.database


@pytest.fixture
def ctx(tmp_path):
    db = UserDatabase(tmp_path / "correct.db", user_id=1, username="ce_user")
    exam = db.create_exam_context(exam_name="CE Exam", exam_description="")
    subject = db.create_subject_node(exam_context="CE Exam", name="Cardio",
                                     level_type="System")
    typed = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                     total_incorrect=2, date_encountered=date.today())
    logged = db.create_review_session(exam_context_id=exam.id, total_questions=99,
                                      total_incorrect=99, totals_source="logged")
    yield {"db": db, "exam": exam, "subject": subject.id, "typed": typed.id,
           "logged": logged.id}
    db.close()


def _correct(c, session=None, subjects=True, **kw):
    return c["db"].create_question_entry(
        review_session_id=session or c["logged"], user_answer="", correct_answer="",
        primary_subject_ids=[c["subject"]] if subjects else [], is_correct=True, **kw)


def _mistake(c, session=None, finished=True):
    return c["db"].create_question_entry(
        review_session_id=session or c["logged"], user_answer="A", correct_answer="B",
        reflection="r" if finished else None, explanation="e",
        primary_subject_ids=[c["subject"]])


# ------------------------------------------------------------ the draft rule


def test_the_one_definition_knows_a_correct_entry():
    assert missing_required_fields(None, None, None, None, has_primary_subject=True,
                                   is_correct=True) == []
    assert missing_required_fields(None, None, None, None, has_primary_subject=False,
                                   is_correct=True) == ["primary_subjects"]
    assert missing_required_fields(None, None, None, None, is_correct=True) == []
    # Unchanged for a mistake (#462).
    assert missing_required_fields(None, "B", "r", "e", has_primary_subject=True) == [
        "user_answer"]


def test_a_correct_entry_with_only_a_subject_is_not_a_draft(ctx):
    e = _correct(ctx)
    assert e.is_correct is True and e.is_draft is False
    assert e.draft_missing_fields is None
    assert e.completed_at is not None


def test_a_correct_entry_with_no_subject_misses_only_its_subject(ctx):
    e = _correct(ctx, subjects=False)
    assert e.is_draft is True
    assert e.draft_missing_fields == ["primary_subjects"]


def test_the_update_path_uses_the_same_rule(ctx):
    db = ctx["db"]
    e = _correct(ctx, subjects=False)
    e = db.update_question_entry(e.id, primary_subject_ids=[ctx["subject"]])
    assert e.is_draft is False and e.draft_missing_fields is None
    stored = db.fetchone("SELECT is_draft, draft_missing_fields FROM question_entries"
                         " WHERE id = ?", (e.id,))
    assert stored["is_draft"] == 0 and stored["draft_missing_fields"] is None


def test_turning_a_correct_entry_into_a_mistake_makes_it_a_draft(ctx):
    db = ctx["db"]
    e = _correct(ctx)
    e = db.update_question_entry(e.id, is_correct=False)
    assert e.is_correct is False and e.is_draft is True
    assert set(e.draft_missing_fields) == {"user_answer", "correct_answer",
                                           "reflection", "explanation"}
    stored = json.loads(db.fetchone("SELECT draft_missing_fields FROM question_entries"
                                    " WHERE id = ?", (e.id,))["draft_missing_fields"])
    assert stored == e.draft_missing_fields


def test_the_model_reads_is_correct():
    row = {"id": 1, "review_session_id": 1, "entry_order": 1, "user_answer": "",
           "correct_answer": "", "is_correct": 1}
    assert QuestionEntry.from_db_row(row).is_correct is True
    row["is_correct"] = 0
    assert QuestionEntry.from_db_row(row).is_correct is False
    del row["is_correct"]
    assert QuestionEntry.from_db_row(row).is_correct is False


@pytest.mark.parametrize("bad", ["yes", 2, None, 1.0])
def test_is_correct_is_a_boolean(ctx, bad):
    with pytest.raises(ValidationError):
        ctx["db"].create_question_entry(review_session_id=ctx["logged"], user_answer="",
                                        correct_answer="", is_correct=bad)


# ------------------------------------------------- older sessions: mistakes only


def test_a_typed_session_refuses_a_correct_entry(ctx):
    with pytest.raises(ValidationError, match="only the questions you got wrong"):
        _correct(ctx, session=ctx["typed"])
    assert ctx["db"].fetchone("SELECT COUNT(*) AS n FROM question_entries")["n"] == 0


def test_a_typed_session_refuses_turning_an_entry_correct(ctx):
    db = ctx["db"]
    e = _mistake(ctx, session=ctx["typed"])
    with pytest.raises(ValidationError, match="only the questions you got wrong"):
        db.update_question_entry(e.id, is_correct=True)
    assert db.get_question_entry(e.id).is_correct is False


def test_a_typed_session_still_takes_mistakes(ctx):
    e = _mistake(ctx, session=ctx["typed"])
    assert e.is_correct is False and e.is_draft is False


# -------------------------------------------- counted-when-read totals


def _totals(db, sid):
    s = db.get_review_session(sid)
    return s.total_questions, s.total_incorrect


def test_a_logged_session_stores_the_placeholder_and_reads_its_entries(ctx):
    db = ctx["db"]
    stored = db.fetchone("SELECT total_questions, total_incorrect, totals_source FROM"
                         " review_sessions WHERE id = ?", (ctx["logged"],))
    assert (stored["total_questions"], stored["total_incorrect"],
            stored["totals_source"]) == (1, 0, "logged")
    assert _totals(db, ctx["logged"]) == (0, 0)
    _correct(ctx)
    _mistake(ctx)
    _mistake(ctx, finished=False)
    assert _totals(db, ctx["logged"]) == (3, 2)
    s = db.get_review_session(ctx["logged"])
    assert s.totals_source == "logged"
    by_id = {x.id: x for x in db.get_review_sessions(exam_context_id=ctx["exam"].id)}
    assert (by_id[ctx["logged"]].total_questions,
            by_id[ctx["logged"]].total_incorrect) == (3, 2)
    assert (by_id[ctx["typed"]].total_questions,
            by_id[ctx["typed"]].total_incorrect) == (10, 2)


def test_a_typed_session_keeps_its_typed_totals(ctx):
    _mistake(ctx, session=ctx["typed"])
    assert _totals(ctx["db"], ctx["typed"]) == (10, 2)


def test_a_logged_row_without_the_counted_columns_refuses_to_read():
    row = {"id": 1, "user_id": 1, "exam_context_id": 1, "total_questions": 1,
           "total_incorrect": 0, "totals_source": "logged"}
    with pytest.raises(ValueError, match="session_totals_select"):
        ReviewSession.from_db_row(row)


def test_typing_totals_on_a_logged_session_is_refused(ctx):
    for field in ("total_questions", "total_incorrect"):
        with pytest.raises(ReviewSessionError, match="delete an entry instead"):
            ctx["db"].update_review_session(ctx["logged"], **{field: 5})
    # A typed session's are still typed.
    ctx["db"].update_review_session(ctx["typed"], total_questions=12)
    assert _totals(ctx["db"], ctx["typed"]) == (12, 2)


def test_a_logged_session_needs_no_totals_and_an_unknown_source_is_refused(ctx):
    db = ctx["db"]
    s = db.create_review_session(exam_context_id=ctx["exam"].id, total_questions=None,
                                 total_incorrect=None, totals_source="logged")
    assert _totals(db, s.id) == (0, 0)
    with pytest.raises(ReviewSessionError):
        db.create_review_session(exam_context_id=ctx["exam"].id, total_questions=1,
                                 total_incorrect=0, totals_source="counted")


def test_the_entry_context_reads_counted_totals(ctx):
    db = ctx["db"]
    e = _correct(ctx)
    _mistake(ctx)
    session = db.get_entry_with_context(e.id)["session"]
    assert (session["total_questions"], session["total_incorrect"]) == (2, 1)


def test_the_calendar_reads_counted_totals(ctx):
    db = ctx["db"]
    _correct(ctx)
    today = date.today()
    sessions = {s["id"]: s for s in db.get_calendar_range(today, today)["sessions"]}
    assert (sessions[ctx["logged"]]["total_questions"],
            sessions[ctx["logged"]]["total_incorrect"]) == (1, 0)
    assert "counted_total_questions" not in sessions[ctx["logged"]]


# ---------------------------------------------------------- completion


def _completed(db, sid):
    return db.fetchone("SELECT entries_completed FROM review_sessions WHERE id = ?",
                       (sid,))["entries_completed"]


def test_a_correct_entry_never_counts_toward_completion(ctx):
    db = ctx["db"]
    e = _correct(ctx)
    assert _completed(db, ctx["logged"]) == 0
    _mistake(ctx)
    assert _completed(db, ctx["logged"]) == 1
    db.delete_question_entry(e.id)
    assert _completed(db, ctx["logged"]) == 1


def test_flipping_an_entry_moves_the_count_both_ways(ctx):
    db = ctx["db"]
    e = _mistake(ctx)
    assert _completed(db, ctx["logged"]) == 1
    db.update_question_entry(e.id, is_correct=True)
    assert _completed(db, ctx["logged"]) == 0
    db.update_question_entry(e.id, is_correct=False)  # a draft mistake now? no:
    # its answers and words are still there, so it is a finished mistake again.
    assert db.get_question_entry(e.id).is_draft is False
    assert _completed(db, ctx["logged"]) == 1


def test_a_logged_session_never_completes_itself(ctx):
    db = ctx["db"]
    for _ in range(3):
        _mistake(ctx)
    s = db.get_review_session(ctx["logged"])
    assert s.session_status == "in_progress"
    assert s.is_complete is False
    db.update_review_session(ctx["logged"], session_status="completed")
    assert db.get_review_session(ctx["logged"]).is_complete is True


def test_a_typed_session_still_completes_itself(ctx):
    db = ctx["db"]
    _mistake(ctx, session=ctx["typed"])
    _mistake(ctx, session=ctx["typed"])
    s = db.get_review_session(ctx["typed"])
    assert s.session_status == "completed" and s.is_complete


def test_deleting_a_logged_session_takes_its_entries(ctx):
    db = ctx["db"]
    _correct(ctx)
    _mistake(ctx)
    db.delete_review_session(ctx["logged"])
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_entries")["n"] == 0
