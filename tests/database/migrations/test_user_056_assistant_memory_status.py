"""m056: a memory waiting for the student's answer (#1117 Wave 0).

Run with: pytest tests/database/migrations/test_user_056_assistant_memory_status.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m056_assistant_memory_status

pytestmark = pytest.mark.unit


def test_registry_has_v56():
    """The registry snapshot moved to m057's test (#1117 Wave 1)."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(56) - 1] == 55
    assert {m.version: m.name for m in MIGRATIONS}[56] == "assistant_memory_status"


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    return conn


def test_an_existing_memory_is_active_and_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 55)
    try:
        conn.execute("INSERT INTO assistant_memories (scope, text) VALUES ('general', 'x')")
        conn.commit()
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        row = conn.execute("SELECT status, pending_text FROM assistant_memories").fetchone()
        assert tuple(row) == ("active", None)
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m056_assistant_memory_status.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 56").fetchone()
    finally:
        conn.close()


def test_the_checks_refuse_another_status_and_an_empty_pending_text(tmp_path):
    conn = _at(tmp_path / "f.db", 56)
    try:
        conn.execute("INSERT INTO assistant_memories (scope, text, status)"
                     " VALUES ('general', 'x', 'pending')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO assistant_memories (scope, text, status)"
                         " VALUES ('general', 'y', 'waiting')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO assistant_memories (scope, text, pending_text)"
                         " VALUES ('general', 'z', '   ')")
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 56)
    old = _at(tmp_path / "old.db", 55)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and any("status" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 56],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
