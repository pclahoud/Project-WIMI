"""A ``.wimi`` carries #831's correct entries and new sessions (Wave 0).

The archive copies the database byte for byte, so the new columns travel with
no code; these tests are what says so. A profile from before m048 installs,
migrates and reads every entry as a mistake and every session as typed.
"""
from __future__ import annotations

import sqlite3
import zipfile
from pathlib import Path

import pytest

from app.profile_archive import (
    VERDICT_WILL_UPGRADE, build_profile_archive, install_profile_as_new,
)
from database.master_db import MasterDatabase
from database.migrations.user import MIGRATIONS
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit

LOCAL_MAX = max(m.version for m in MIGRATIONS)


@pytest.fixture
def masters(tmp_path):
    a = MasterDatabase(data_dir=tmp_path / "a", error_logger=None)
    b = MasterDatabase(data_dir=tmp_path / "b", error_logger=None)
    yield a, b
    a.close()
    b.close()


def _seed(master):
    user = master.create_user(username="cora", display_name="Cora")
    db = UserDatabase(db_path=master.ensure_user_database(user.id), user_id=user.id,
                      username=user.username)
    try:
        exam = db.create_exam_context(exam_name="Arc Exam", exam_description="")
        subject = db.create_subject_node(exam_context="Arc Exam", name="Cardio",
                                         level_type="System")
        typed = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                         total_incorrect=1)
        logged = db.create_review_session(exam_context_id=exam.id, total_questions=None,
                                          total_incorrect=None, totals_source="logged")
        db.create_question_entry(review_session_id=typed.id, user_answer="A",
                                 correct_answer="B", primary_subject_ids=[subject.id])
        db.create_question_entry(review_session_id=logged.id, user_answer="",
                                 correct_answer="", primary_subject_ids=[subject.id],
                                 is_correct=True)
        db.set_include_correct_for_view("deep_dive", True)
    finally:
        db.close()
    return user


def _open(master, result):
    user = master.get_user(result["user_id"])
    return UserDatabase(db_path=master.users_dir / user.database_filename,
                        user_id=user.id, username=user.username)


def test_a_correct_entry_and_a_logged_session_travel(masters, tmp_path):
    a, b = masters
    user = _seed(a)
    archive = tmp_path / "cora.wimi"
    build_profile_archive(a, user.id, archive, include_media=False)
    result = install_profile_as_new(b, archive)
    db = _open(b, result)
    try:
        rows = db.fetchall("SELECT is_correct, is_draft FROM question_entries ORDER BY id")
        assert [(r["is_correct"], r["is_draft"]) for r in rows] == [(0, 1), (1, 0)]
        sessions = sorted(db.get_review_sessions(), key=lambda s: s.id)
        assert [s.totals_source for s in sessions] == ["typed", "logged"]
        assert (sessions[1].total_questions, sessions[1].total_incorrect) == (1, 0)
        assert (sessions[0].total_questions, sessions[0].total_incorrect) == (10, 1)
        assert db.get_include_correct_by_view() == {"deep_dive": True}
    finally:
        db.close()


def _downgrade_to_m047(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("ALTER TABLE question_entries DROP COLUMN is_correct")
        conn.execute("ALTER TABLE review_sessions DROP COLUMN totals_source")
        conn.execute("ALTER TABLE user_preferences DROP COLUMN include_correct_by_view")
        conn.execute("DROP TABLE bank_category_subjects")
        conn.execute("DELETE FROM schema_migrations WHERE version = 48")
        conn.commit()
    finally:
        conn.close()


def test_an_archive_from_before_m048_installs_and_reads_as_mistakes(masters, tmp_path):
    a, b = masters
    user = a.create_user(username="dov", display_name="Dov")
    db = UserDatabase(db_path=a.ensure_user_database(user.id), user_id=user.id,
                      username=user.username)
    try:
        exam = db.create_exam_context(exam_name="Old Exam", exam_description="")
        s = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                     total_incorrect=2)
        db.create_question_entry(review_session_id=s.id, user_answer="A",
                                 correct_answer="B")
    finally:
        db.close()
    archive = tmp_path / "dov.wimi"
    build_profile_archive(a, user.id, archive, include_media=False)

    work = tmp_path / "older"
    work.mkdir()
    with zipfile.ZipFile(archive) as zf:
        names = zf.namelist()
        db_name = next(n for n in names if n.endswith(".db"))
        zf.extractall(work)
    _downgrade_to_m047(work / db_name)
    older = tmp_path / "dov_older.wimi"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(older, "w") as out:
        for name in names:
            if name == db_name:
                out.write(work / db_name, arcname=name)
            else:
                out.writestr(src.getinfo(name), src.read(name))

    result = install_profile_as_new(b, older)
    assert result["schema_verdict"] == VERDICT_WILL_UPGRADE
    installed = _open(b, result)
    try:
        assert installed.fetchone("SELECT MAX(version) AS v FROM schema_migrations")[
            "v"] == LOCAL_MAX
        assert installed.fetchone("SELECT is_correct FROM question_entries")[
            "is_correct"] == 0
        session = installed.get_review_sessions()[0]
        assert session.totals_source == "typed"
        assert (session.total_questions, session.total_incorrect) == (5, 2)
        assert installed.get_include_correct_by_view() == {}
    finally:
        installed.close()
