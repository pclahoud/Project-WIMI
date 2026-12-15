"""m050: a question bank's remembered results format (#831 Wave 4).

Run with: pytest tests/database/migrations/test_user_050_bank_result_formats.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m050_bank_result_formats

pytestmark = pytest.mark.unit


def test_registry_has_v50():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(50) - 1] == 49
    assert {m.version: m.name for m in MIGRATIONS}[50] == "bank_result_formats"
    # The max(versions) snapshot and the gap list moved to m052's test
    # (#1078), as the docstring that stood here instructed.


def _pre_m050(tmp_path):
    path = tmp_path / "pre.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 50],
                    scope="user").apply_pending()
    conn.commit()
    return conn


def _fresh(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
    return conn


def test_the_table_and_its_checks(tmp_path):
    """One row per (bank, exam), owner #831 comment 14474; either delete
    cascades."""
    conn = _fresh(tmp_path / "f.db")
    try:
        cols = {r[1]: r for r in conn.execute("PRAGMA table_info(bank_result_formats)")}
        assert set(cols) == {"id", "question_source_id", "exam_context_id", "result_column",
                             "category_columns", "question_id_column", "created_at",
                             "updated_at"}
        conn.execute("INSERT INTO question_sources (id, user_id, source_name)"
                     " VALUES (1, 1, 'UWorld')")
        for exam in (1, 2):
            conn.execute("INSERT INTO exam_contexts (id, user_id, exam_name)"
                         " VALUES (?, 1, ?)", (exam, f"Exam {exam}"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO bank_result_formats (question_source_id,"
                         " exam_context_id, result_column) VALUES (1, 1, '')")
        for exam in (1, 2):
            conn.execute("INSERT INTO bank_result_formats (question_source_id,"
                         " exam_context_id, result_column) VALUES (1, ?, 'Result')", (exam,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO bank_result_formats (question_source_id,"
                         " exam_context_id, result_column) VALUES (1, 1, 'Again')")
        assert conn.execute("SELECT category_columns FROM bank_result_formats"
                            ).fetchone()[0] == "[]"
        conn.execute("DELETE FROM exam_contexts WHERE id = 2")
        assert conn.execute("SELECT COUNT(*) FROM bank_result_formats").fetchone()[0] == 1
        conn.execute("DELETE FROM question_sources WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM bank_result_formats").fetchone()[0] == 0
    finally:
        conn.close()


def test_an_existing_profile_gains_it_and_a_rerun_changes_nothing(tmp_path):
    conn = _pre_m050(tmp_path)
    try:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name ="
                                " 'bank_result_formats'").fetchone()
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m050_bank_result_formats.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 50").fetchone()
    finally:
        conn.close()


def _fresh_at_50(path):
    """A fresh database at v50 exactly: later migrations add their own
    tables, which this comparison is not about (m049's shape)."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= 50],
                    scope="user").apply_pending()
    return conn


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh_at_50(tmp_path / "fresh.db")
    old = _pre_m050(tmp_path)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all("bank_result_formats" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 50],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
