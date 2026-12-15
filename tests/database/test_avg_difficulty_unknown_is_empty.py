"""Issue #659 - an average difficulty over no rated entries is unknown, not 0.0.

``perceived_difficulty`` is CHECK-constrained to 1..5, so ``AVG`` over the
rated rows is either a real mean in that range or SQL NULL when nothing is
rated. ``get_analytics_overview`` and ``get_subject_analytics`` both turned
that NULL into ``0.0`` (``... or 0.0``), and the dashboard's Avg Difficulty
card then read "0.0 out of 5" -- a rating no student can give. #289's rule is
that an unknown value renders empty, so the payload carries ``None`` and the
page decides how to say nothing.

Each unknown case has a positive control beside it: rated entries give the
real mean, so a version returning ``None`` unconditionally fails too.
"""
from __future__ import annotations

import json
import tempfile
from datetime import date
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase


@pytest.fixture
def user_db():
    with tempfile.TemporaryDirectory() as tmp:
        master = MasterDatabase(data_dir=Path(tmp))
        user = master.create_user(
            username="d659", display_name="Difficulty 659", user_types=["student"],
        )
        db = UserDatabase(
            db_path=master.ensure_user_database(user.id),
            user_id=user.id, username=user.username,
        )
        yield db
        db.close()
        master.close()


def _exam_with_subject(db):
    exam = db.create_exam_context(exam_name="D659", exam_description="")
    subject = db.create_subject_node(
        exam_context="D659", name="Cardiology", level_type="System",
    )
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=2, total_incorrect=2,
        session_name="d659", date_encountered=date.today(),
    )
    return exam, subject, session


def _entry(db, session, subject, difficulty=None):
    db.create_question_entry(
        review_session_id=session.id, user_answer="A", correct_answer="B",
        perceived_difficulty=difficulty, primary_subject_ids=[subject.id],
    )
    db.conn.commit()


@pytest.mark.database
def test_no_entries_overview_difficulty_is_none(user_db):
    exam = user_db.create_exam_context(exam_name="Empty659", exam_description="")
    overview = user_db.get_analytics_overview(exam_context_id=exam.id)
    assert 'avg_difficulty' in overview, "the key stays in the payload"
    assert overview['avg_difficulty'] is None


@pytest.mark.database
def test_unrated_entry_overview_difficulty_is_none(user_db):
    exam, subject, session = _exam_with_subject(user_db)
    _entry(user_db, session, subject)
    overview = user_db.get_analytics_overview(exam_context_id=exam.id)
    assert overview['total_entries'] == 1
    assert overview['avg_difficulty'] is None
    # The MCP tool and the plugin API hand the dict on as-is; it must still
    # serialise, as null.
    assert json.loads(json.dumps(overview))['avg_difficulty'] is None


@pytest.mark.database
def test_rated_entry_overview_difficulty_is_the_mean(user_db):
    exam, subject, session = _exam_with_subject(user_db)
    _entry(user_db, session, subject)            # unrated, excluded from the mean
    _entry(user_db, session, subject, difficulty=4)
    overview = user_db.get_analytics_overview(exam_context_id=exam.id)
    assert overview['avg_difficulty'] == 4.0


@pytest.mark.database
def test_unrated_subject_difficulty_is_none(user_db):
    exam, subject, session = _exam_with_subject(user_db)
    _entry(user_db, session, subject)
    rows = user_db.get_subject_analytics(exam_context_id=exam.id)
    row = next(r for r in rows if r['subject_id'] == subject.id)
    assert row['avg_difficulty'] is None


@pytest.mark.database
def test_rated_subject_difficulty_is_the_mean(user_db):
    exam, subject, session = _exam_with_subject(user_db)
    _entry(user_db, session, subject, difficulty=2)
    _entry(user_db, session, subject, difficulty=3)
    rows = user_db.get_subject_analytics(exam_context_id=exam.id)
    row = next(r for r in rows if r['subject_id'] == subject.id)
    assert row['avg_difficulty'] == 2.5
