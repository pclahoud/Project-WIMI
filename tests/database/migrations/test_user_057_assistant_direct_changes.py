"""m057: the assistant changes things directly (#1117 Wave 1).

``question_entries.assistant_review`` and ``assistant_marks``.

Run with: pytest tests/database/migrations/test_user_057_assistant_direct_changes.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m057_assistant_direct_changes

pytestmark = pytest.mark.unit


# The registry snapshot moved to test_user_058_error_type_default_keys.py (#1142).


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    return conn


def test_the_column_is_a_0_1_flag_defaulting_to_0(tmp_path):
    conn = _at(tmp_path / "f.db", 57)
    try:
        col = {r[1]: r for r in conn.execute("PRAGMA table_info(question_entries)")}
        c = col["assistant_review"]
        assert (c[2], c[3], c[4]) == ("INTEGER", 1, "0")
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'question_entries'"
                           ).fetchone()[0]
        assert "assistant_review IN (0, 1)" in sql
    finally:
        conn.close()


def test_the_marks_table_cascades_from_its_proposal(tmp_path):
    conn = _at(tmp_path / "f.db", 57)
    try:
        cols = {r[1]: r for r in conn.execute("PRAGMA table_info(assistant_marks)")}
        assert set(cols) == {"id", "proposal_id", "target_kind", "target_id", "field",
                             "created_at", "cleared_at"}
        assert cols["field"][3] == 0 and cols["cleared_at"][3] == 0
        fks = conn.execute("PRAGMA foreign_key_list(assistant_marks)").fetchall()
        assert [(f["table"], f["from"], f["on_delete"]) for f in fks] == [
            ("assistant_proposals", "proposal_id", "CASCADE")]
        index = {r["name"]: r for r in conn.execute("PRAGMA index_list(assistant_marks)")}
        assert [r["name"] for r in conn.execute(
            "PRAGMA index_info(idx_assistant_marks_target)")] == ["target_kind", "target_id"]
        assert "idx_assistant_marks_target" in index
        conn.execute("INSERT INTO assistant_batches (uid, origin_kind) VALUES ('u', 'mcp')")
        conn.execute("INSERT INTO assistant_proposals (batch_id, op, target_kind,"
                     " payload_json, fingerprint) VALUES (1, 'x', 'x', '{}', 'f')")
        conn.execute("INSERT INTO assistant_marks (proposal_id, target_kind, target_id)"
                     " VALUES (1, 'entry', 5)")
        conn.execute("DELETE FROM assistant_proposals WHERE id = 1")
        assert conn.execute("SELECT COUNT(*) FROM assistant_marks").fetchone()[0] == 0
    finally:
        conn.close()


def test_migrating_a_v55_profile_then_rerunning_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 55)
    try:
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m057_assistant_direct_changes.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 57").fetchone()
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 57)
    old = _at(tmp_path / "old.db", 56)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all(
            "assistant_review" in m or "assistant_marks" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 57],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
