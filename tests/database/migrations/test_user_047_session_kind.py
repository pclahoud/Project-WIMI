"""m047: a review session records its kind (#998).

Run with: pytest tests/database/migrations/test_user_047_session_kind.py --no-cov -v
"""
from __future__ import annotations

import sqlite3
import tempfile
from datetime import date
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m047_session_kind

pytestmark = pytest.mark.unit


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m047.db", user_id=1,
                                username="m047_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"]: r for r in db.fetchall(f"PRAGMA table_info({table})")}


# The registry snapshot moved to test_user_048_correct_entries.py (#831).


def test_a_fresh_profile_has_a_nullable_kind_on_the_session(db):
    cols = _columns(db, "review_sessions")
    assert "session_kind" in cols
    assert cols["session_kind"]["notnull"] == 0
    assert cols["session_kind"]["dflt_value"] is None


def test_the_check_takes_the_two_kinds_and_null_and_nothing_else(db):
    exam = db.create_exam_context(exam_name="m047", exam_description="")
    s = db.create_review_session(exam_context_id=exam.id, total_questions=1,
                                 total_incorrect=1)
    for ok in ("practice", "practice_exam", None):
        db.execute("UPDATE review_sessions SET session_kind = ? WHERE id = ?", (ok, s.id))
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("UPDATE review_sessions SET session_kind = 'exam' WHERE id = ?",
                        (s.id,))
    db.conn.rollback()


def _pre_m047(tmp_path):
    """A database migrated to m046 only, with one session."""
    path = tmp_path / "pre.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 47],
                    scope="user").apply_pending()
    conn.execute("INSERT INTO exam_contexts (user_id, exam_name) VALUES (1, 'E')")
    conn.execute("INSERT INTO review_sessions (user_id, exam_context_id, session_name,"
                 " date_encountered, total_questions, total_incorrect)"
                 " VALUES (1, 1, 'old', ?, 10, 2)", (date(2026, 11, 1).isoformat(),))
    conn.commit()
    return conn


def test_it_applies_to_a_pre_m047_profile_and_leaves_its_sessions_unspecified(tmp_path):
    """Owner's 3(b): existing sessions are left unspecified, never guessed."""
    conn = _pre_m047(tmp_path)
    try:
        assert "session_kind" not in {r[1] for r in conn.execute(
            "PRAGMA table_info(review_sessions)")}
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        row = conn.execute("SELECT session_name, session_kind FROM review_sessions").fetchone()
        assert row["session_name"] == "old" and row["session_kind"] is None
        # A rerun changes nothing.
        m047_session_kind.upgrade(conn)
        conn.commit()
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 47").fetchone()
    finally:
        conn.close()


def _fresh(path):
    # Built to m047 exactly: later migrations add their own shape (#831's m048).
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= 47],
                    scope="user").apply_pending()
    return conn


def test_the_schema_fingerprint_both_ways(tmp_path):
    """#593's preflight compares an incoming profile with a freshly migrated
    database, so m047 moves the expected shape with it: a pre-m047 profile
    lacks the column until migrated, then matches; a fresh one compared
    with the pre-m047 shape has only an addition, which is allowed."""
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh(tmp_path / "fresh.db")
    old = _pre_m047(tmp_path)
    try:
        before = fingerprint(old)
        assert compare(fingerprint(fresh), before) == [
            'the table "review_sessions" has no column "session_kind"',
            'the table "review_sessions" is missing the rule '
            "CHECK(session_kind in('practice','practice_exam'))"]
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 47],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
        assert compare(before, fingerprint(fresh)) == []
    finally:
        fresh.close()
        old.close()


def test_a_profile_whose_kind_lost_its_check_is_refused(tmp_path):
    """The CHECK is part of the expected shape, so an installed profile that
    declares the column without it does not pass the preflight."""
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh(tmp_path / "fresh.db")
    other = sqlite3.connect(tmp_path / "other.db")
    try:
        MigrationRunner(other, registry=[m for m in MIGRATIONS if m.version < 47],
                        scope="user").apply_pending()
        other.execute("ALTER TABLE review_sessions ADD COLUMN session_kind TEXT")
        other.commit()
        assert compare(fingerprint(fresh), fingerprint(other)) != []
    finally:
        fresh.close()
        other.close()
