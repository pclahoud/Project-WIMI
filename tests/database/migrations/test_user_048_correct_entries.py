"""m048: correct entries, counted session totals, the per-view switch store
and a bank's remembered category mappings (#831 Wave 0).

Run with: pytest tests/database/migrations/test_user_048_correct_entries.py --no-cov -v
"""
from __future__ import annotations

import sqlite3
import tempfile
from datetime import date
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m048_correct_entries

pytestmark = pytest.mark.unit


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m048.db", user_id=1,
                                username="m048_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"]: r for r in db.fetchall(f"PRAGMA table_info({table})")}


def test_registry_has_v48():
    """v48 is registered after v47. The registry snapshot (``max()`` and the
    gaps) moved to m049's test (#831 Wave 3), as it instructs."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(48) - 1] == 47
    assert {m.version: m.name for m in MIGRATIONS}[48] == "correct_entries"


@pytest.mark.parametrize("table,column,ctype,default", [
    ("question_entries", "is_correct", "INTEGER", "0"),
    ("review_sessions", "totals_source", "TEXT", "'typed'"),
    ("user_preferences", "include_correct_by_view", "TEXT", "'{}'"),
])
def test_the_columns_are_not_null_with_their_defaults(db, table, column, ctype, default):
    col = _columns(db, table)[column]
    assert col["type"] == ctype
    assert col["notnull"] == 1
    assert col["dflt_value"] == default


def _session(db):
    exam = db.create_exam_context(exam_name="m048", exam_description="")
    return exam, db.create_review_session(exam_context_id=exam.id, total_questions=1,
                                          total_incorrect=1)


@pytest.mark.parametrize("bad", [2, -1, "yes"])
def test_is_correct_takes_zero_and_one_only(db, bad):
    _exam, s = _session(db)
    with db.transaction():
        db.execute("INSERT INTO question_entries (review_session_id, entry_order, user_answer,"
                   " correct_answer, is_correct)"
                   " VALUES (?, 1, 'A', 'B', 1)", (s.id,))
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("UPDATE question_entries SET is_correct = ?", (bad,))
    db.conn.rollback()


@pytest.mark.parametrize("bad", ["other", "", "Typed"])
def test_totals_source_takes_typed_and_logged_only(db, bad):
    _exam, s = _session(db)
    with db.transaction():
        db.execute("UPDATE review_sessions SET totals_source = 'logged' WHERE id = ?", (s.id,))
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("UPDATE review_sessions SET totals_source = ? WHERE id = ?",
                        (bad, s.id))
    db.conn.rollback()


def _bank_memory(db):
    exam, _ = _session(db)
    bank = db.create_question_source("UWorld", exam_ids=[exam.id])
    node = db.create_subject_node(exam_context="m048", name="Cardio", level_type="System")
    with db.transaction():
        db.execute("INSERT INTO bank_category_subjects (question_source_id, exam_context_id,"
                   " category_key, category_label, subject_node_id) VALUES (?, ?, ?, ?, ?)",
                   (bank.id, exam.id, "cardiovascular", "Cardiovascular", node.id))
    return exam, bank, node


def _memory_rows(db):
    return db.fetchone("SELECT COUNT(*) AS n FROM bank_category_subjects")["n"]


def test_bank_category_subjects_exists_with_its_key(db):
    cols = _columns(db, "bank_category_subjects")
    assert set(cols) == {"id", "question_source_id", "exam_context_id", "category_key",
                         "category_label", "subject_node_id", "created_at", "updated_at"}
    exam, bank, node = _bank_memory(db)
    ins = ("INSERT INTO bank_category_subjects (question_source_id, exam_context_id,"
           " category_key, category_label, subject_node_id) VALUES (?, ?, ?, ?, ?)")
    with pytest.raises(sqlite3.IntegrityError):  # UNIQUE (bank, exam, key)
        db.conn.execute(ins, (bank.id, exam.id, "cardiovascular", "x", node.id))
    db.conn.rollback()
    with pytest.raises(sqlite3.IntegrityError):  # an empty key
        db.conn.execute(ins, (bank.id, exam.id, "", "x", node.id))
    db.conn.rollback()
    assert _memory_rows(db) == 1


def test_deleting_a_bank_keeps_its_memory(db):
    """``delete_question_source`` is a soft delete, so nothing cascades."""
    _exam, bank, _node = _bank_memory(db)
    db.delete_question_source(bank.id)
    assert _memory_rows(db) == 1


def test_a_permanent_exam_delete_takes_its_memory(db):
    exam, _bank, _node = _bank_memory(db)
    with db.transaction():
        db.execute("UPDATE exam_contexts SET is_active = FALSE WHERE id = ?", (exam.id,))
    db.hard_delete_exam_context(exam.id)
    assert _memory_rows(db) == 0
    assert db.fetchall("PRAGMA foreign_key_check") == []


def _pre_m048(tmp_path):
    """A database migrated to m047 only, with one session and one entry."""
    path = tmp_path / "pre.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 48],
                    scope="user").apply_pending()
    conn.execute("INSERT INTO exam_contexts (user_id, exam_name) VALUES (1, 'E')")
    conn.execute("INSERT INTO review_sessions (user_id, exam_context_id, session_name,"
                 " date_encountered, total_questions, total_incorrect)"
                 " VALUES (1, 1, 'old', ?, 10, 2)", (date(2026, 11, 1).isoformat(),))
    conn.execute("INSERT INTO question_entries (review_session_id, entry_order, user_answer, correct_answer)"
                 " VALUES (1, 1, 'A', 'B')")
    conn.execute("INSERT OR IGNORE INTO user_preferences (user_id) VALUES (1)")
    conn.commit()
    return conn


def test_existing_rows_read_the_defaults_and_a_rerun_changes_nothing(tmp_path):
    conn = _pre_m048(tmp_path)
    try:
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        assert conn.execute("SELECT is_correct FROM question_entries").fetchone()[0] == 0
        row = conn.execute("SELECT total_questions, total_incorrect, totals_source"
                           " FROM review_sessions").fetchone()
        assert tuple(row) == (10, 2, "typed")
        assert conn.execute(
            "SELECT include_correct_by_view FROM user_preferences").fetchone()[0] == "{}"
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m048_correct_entries.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 48").fetchone()
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def _fresh(path):
    """A fresh profile as of m048, so a later migration's column is not
    counted as part of m048's shape."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= 48],
                    scope="user").apply_pending()
    return conn


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    """#593: a profile built at m047 and migrated has the fresh shape, and
    the m048 additions are exactly what a pre-m048 profile lacks."""
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh(tmp_path / "fresh.db")
    old = _pre_m048(tmp_path)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing, "a pre-m048 profile must lack the m048 shape"
        assert all(("is_correct" in m or "totals_source" in m
                    or "include_correct_by_view" in m or "bank_category_subjects" in m)
                   for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 48],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()


def test_legacy_missing_checks_is_untouched():
    """The new CHECKs arrive by ALTER on both a fresh and a migrated database,
    so neither needs the legacy tolerance."""
    from database.schema_fingerprint import LEGACY_MISSING_CHECKS
    text = repr(LEGACY_MISSING_CHECKS)
    assert "is_correct" not in text and "totals_source" not in text
    assert "include_correct_by_view" not in text
