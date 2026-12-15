"""m059: the record of an assistant loop run (#1102 Wave 0).

``assistant_loop_runs``, ``assistant_loop_items`` and
``user_preferences.loop_question_cap`` / ``loop_pause_seconds``.

Run with: pytest tests/database/migrations/test_user_059_assistant_loop_runs.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m059_assistant_loop_runs

pytestmark = pytest.mark.unit

PREFS = ("loop_question_cap", "loop_pause_seconds")


def test_registry_has_v59():
    """The registry snapshot moved to m060's test (#1102)."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(59) - 1] == 58
    assert {m.version: m.name for m in MIGRATIONS}[59] == "assistant_loop_runs"


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    conn.execute("INSERT OR IGNORE INTO user_preferences (user_id) VALUES (1)")
    conn.commit()
    return conn


def _session(conn):
    exam = conn.execute(
        "INSERT INTO exam_contexts (user_id, exam_name) VALUES (1, 'Step 1')").lastrowid
    return conn.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id, date_encountered,"
        " total_questions, total_incorrect) VALUES (1, ?, '2026-12-01', 40, 10)",
        (exam,)).lastrowid


def test_the_runs_table_and_its_cascades(tmp_path):
    conn = _at(tmp_path / "f.db", 59)
    try:
        cols = {r[1]: r for r in conn.execute("PRAGMA table_info(assistant_loop_runs)")}
        assert set(cols) == {"id", "instruction", "collect_mode", "question_cap",
                             "pause_seconds", "session_id", "batch_id", "started_by",
                             "status", "pause_reason", "created_at", "updated_at"}
        assert cols["batch_id"][3] == 0, "a waiting run has no batch yet"
        assert cols["pause_reason"][3] == 0
        fks = {(f["table"], f["from"], f["on_delete"]) for f in
               conn.execute("PRAGMA foreign_key_list(assistant_loop_runs)")}
        assert fks == {("review_sessions", "session_id", "CASCADE"),
                       ("assistant_batches", "batch_id", "SET NULL")}

        sid = _session(conn)
        conn.execute("INSERT INTO assistant_batches (uid, origin_kind) VALUES ('u', 'panel')")
        conn.execute(
            "INSERT INTO assistant_loop_runs (instruction, question_cap, pause_seconds,"
            " session_id, batch_id, started_by) VALUES ('log it', 40, 3, ?, 1, 'panel')",
            (sid,))
        row = conn.execute("SELECT collect_mode, status FROM assistant_loop_runs").fetchone()
        assert tuple(row) == ("metadata", "waiting")
        for bad in ("UPDATE assistant_loop_runs SET status = 'gone'",
                    "UPDATE assistant_loop_runs SET collect_mode = 'everything'"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(bad)
        conn.execute("INSERT INTO assistant_loop_items (run_id, ordinal) VALUES (1, 1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO assistant_loop_items (run_id, ordinal) VALUES (1, 1)")
        conn.execute("DELETE FROM review_sessions WHERE id = ?", (sid,))
        assert conn.execute("SELECT COUNT(*) FROM assistant_loop_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM assistant_loop_items").fetchone()[0] == 0
    finally:
        conn.close()


def test_deleting_the_batch_keeps_the_run_unlinked(tmp_path):
    """Owner 2026-12-02 (#1102): a hard-deleted batch must not take the
    run's history with it; the run stays, with no batch."""
    conn = _at(tmp_path / "f.db", 59)
    try:
        sid = _session(conn)
        conn.execute("INSERT INTO assistant_batches (uid, origin_kind) VALUES ('u', 'panel')")
        conn.execute(
            "INSERT INTO assistant_loop_runs (instruction, question_cap, pause_seconds,"
            " session_id, batch_id, started_by) VALUES ('x', 40, 3, ?, 1, 'panel')", (sid,))
        conn.execute("INSERT INTO assistant_loop_items (run_id, ordinal) VALUES (1, 1)")
        conn.execute("DELETE FROM assistant_batches WHERE id = 1")
        assert [tuple(r) for r in conn.execute("SELECT batch_id FROM assistant_loop_runs")] == [(None,)]
        assert conn.execute("SELECT COUNT(*) FROM assistant_loop_items").fetchone()[0] == 1
    finally:
        conn.close()


def test_the_items_table(tmp_path):
    conn = _at(tmp_path / "f.db", 59)
    try:
        cols = {r[1]: r for r in conn.execute("PRAGMA table_info(assistant_loop_items)")}
        assert set(cols) == {"id", "run_id", "ordinal", "status", "reason",
                             "started_at", "finished_at", "note"}
        assert cols["status"][4] == "'pending'"
        fks = [(f["table"], f["from"], f["on_delete"]) for f in
               conn.execute("PRAGMA foreign_key_list(assistant_loop_items)")]
        assert fks == [("assistant_loop_runs", "run_id", "CASCADE")]
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'assistant_loop_items'"
                           ).fetchone()[0]
        assert "'pending', 'done', 'failed', 'skipped'" in sql
    finally:
        conn.close()


@pytest.mark.parametrize("field", PREFS)
def test_the_preferences_are_nullable_integers_with_no_check(tmp_path, field):
    conn = _at(tmp_path / "f.db", 59)
    try:
        col = {r[1]: r for r in conn.execute("PRAGMA table_info(user_preferences)")}
        assert (col[field][2], col[field][3], col[field][4]) == ("INTEGER", 0, None)
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'user_preferences'"
                           ).fetchone()[0]
        assert field + " BETWEEN" not in sql and field + " >" not in sql, (
            "m049's rule: no CHECK on user_preferences; the range is in code")
    finally:
        conn.close()


def test_an_existing_profile_reads_null_and_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 58)
    try:
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        assert tuple(conn.execute(
            "SELECT loop_question_cap, loop_pause_seconds FROM user_preferences"
        ).fetchone()) == (None, None)
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m059_assistant_loop_runs.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 59").fetchone()
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 59)
    old = _at(tmp_path / "old.db", 58)
    try:
        assert compare(fingerprint(fresh), fingerprint(old)), (
            "a v58 database is missing what m059 adds")
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 59],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
