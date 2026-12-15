"""m060: a memory waiting to be forgotten (#1102, owner: "Queue it too").

Run with: pytest tests/database/migrations/test_user_060_assistant_memory_queued_forget.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m060_assistant_memory_queued_forget

pytestmark = pytest.mark.unit


def test_registry_has_v60():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(60) - 1] == 59
    assert {m.version: m.name for m in MIGRATIONS}[60] == "assistant_memory_queued_forget"
    # The max(versions) snapshot and the gap list moved to m061's test
    # (#1153), as the docstring that stood here instructed.


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    return conn


def test_an_existing_memory_is_not_waiting_and_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 59)
    try:
        conn.execute("INSERT INTO assistant_memories (scope, text) VALUES ('general', 'x')")
        conn.commit()
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        row = conn.execute("SELECT status, pending_forget FROM assistant_memories").fetchone()
        assert tuple(row) == ("active", 0)
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m060_assistant_memory_queued_forget.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 60").fetchone()
    finally:
        conn.close()


def test_the_check_refuses_anything_but_zero_or_one(tmp_path):
    conn = _at(tmp_path / "f.db", 60)
    try:
        conn.execute("INSERT INTO assistant_memories (scope, text, pending_forget)"
                     " VALUES ('general', 'x', 1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO assistant_memories (scope, text, pending_forget)"
                         " VALUES ('general', 'y', 2)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO assistant_memories (scope, text, pending_forget)"
                         " VALUES ('general', 'z', NULL)")
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 60)
    old = _at(tmp_path / "old.db", 59)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and any("pending_forget" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 60],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
