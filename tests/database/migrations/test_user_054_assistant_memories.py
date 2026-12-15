"""m054: what the in-app assistant remembers (#1089).

Run with: pytest tests/database/migrations/test_user_054_assistant_memories.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m054_assistant_memories

pytestmark = pytest.mark.unit


def test_registry_has_v54():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(54) - 1] == 53
    assert {m.version: m.name for m in MIGRATIONS}[54] == "assistant_memories"
    # The max(versions) snapshot and the gap list moved to m055's test
    # (#1095), as the docstring that stood here instructed.


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    conn.commit()
    return conn


def _exam_and_bank(conn):
    conn.execute("INSERT INTO exam_contexts (user_id, exam_name) VALUES (1, 'Step 1')")
    exam = conn.execute("SELECT id FROM exam_contexts").fetchone()[0]
    conn.execute("INSERT INTO question_sources (user_id, source_name, url)"
                 " VALUES (1, 'AMBOSS', 'https://amboss.com')")
    bank = conn.execute("SELECT id FROM question_sources").fetchone()[0]
    return exam, bank


def test_the_table_its_ceiling_and_no_secret_column(tmp_path):
    conn = _at(tmp_path / "f.db", 54)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(assistant_memories)")}
        assert cols == {"id", "scope", "question_source_id", "exam_context_id", "text",
                        "created_at", "updated_at", "last_used_at",
                        "source_conversation_id"}
        assert not any("key" in c or "secret" in c or "token" in c for c in cols)
        for bad in ("", "   ", "x" * 2001):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO assistant_memories (scope, text) VALUES"
                             " ('general', ?)", (bad,))
        conn.execute("INSERT INTO assistant_memories (scope, text) VALUES"
                     " ('general', ?)", ("x" * 2000,))
        # The scope is checked in code, not by a CHECK (a later scope needs
        # no rebuild): the table itself takes any scope word.
        conn.execute("INSERT INTO assistant_memories (scope, text) VALUES ('subject', 'y')")
    finally:
        conn.close()


def test_a_bank_or_exam_deleted_takes_its_memories_and_a_conversation_does_not(tmp_path):
    conn = _at(tmp_path / "c.db", 54)
    try:
        exam, bank = _exam_and_bank(conn)
        conn.execute("INSERT INTO assistant_conversations (title) VALUES ('t')")
        conv = conn.execute("SELECT id FROM assistant_conversations").fetchone()[0]
        conn.execute("INSERT INTO assistant_memories (scope, question_source_id, text,"
                     " source_conversation_id) VALUES ('bank', ?, 'b', ?)", (bank, conv))
        conn.execute("INSERT INTO assistant_memories (scope, exam_context_id, text)"
                     " VALUES ('exam', ?, 'e')", (exam,))
        conn.execute("INSERT INTO assistant_memories (scope, text) VALUES ('general', 'g')")
        conn.execute("DELETE FROM assistant_conversations")
        assert conn.execute("SELECT source_conversation_id FROM assistant_memories"
                            " WHERE scope = 'bank'").fetchone()[0] is None
        conn.execute("DELETE FROM question_sources")
        conn.execute("DELETE FROM exam_contexts")
        assert [r[0] for r in conn.execute("SELECT text FROM assistant_memories")] == ["g"]
    finally:
        conn.close()


def test_an_existing_profile_gains_it_and_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 53)
    try:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name ="
                                " 'assistant_memories'").fetchone()
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m054_assistant_memories.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 54").fetchone()
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 54)
    old = _at(tmp_path / "old.db", 53)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all("assistant_memories" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 54],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
