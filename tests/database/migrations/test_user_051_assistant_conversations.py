"""m051: the assistant panel's past conversations (#1077).

Run with: pytest tests/database/migrations/test_user_051_assistant_conversations.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m051_assistant_conversations

pytestmark = pytest.mark.unit


def test_registry_has_v51():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(51) - 1] == 50
    assert {m.version: m.name for m in MIGRATIONS}[51] == "assistant_conversations"
    # The max(versions) snapshot and the gap list moved to m052's test
    # (#1078), as the docstring that stood here instructed.


def _pre_m051(tmp_path):
    path = tmp_path / "pre.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 51],
                    scope="user").apply_pending()
    conn.commit()
    return conn


def _fresh(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
    return conn


def test_the_table_and_its_checks(tmp_path):
    conn = _fresh(tmp_path / "f.db")
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(assistant_conversations)")}
        assert cols == {"id", "title", "provider", "model", "created_at",
                        "updated_at", "messages_json"}
        # No column could hold a key, by name.
        assert not any("key" in c or "secret" in c or "token" in c for c in cols)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO assistant_conversations (title) VALUES ('')")
        conn.execute("INSERT INTO assistant_conversations (title) VALUES ('What is preload?')")
        row = conn.execute("SELECT messages_json, created_at, updated_at"
                           " FROM assistant_conversations").fetchone()
        assert row[0] == "[]" and row[1] and row[2]
    finally:
        conn.close()


def test_an_existing_profile_gains_it_and_a_rerun_changes_nothing(tmp_path):
    conn = _pre_m051(tmp_path)
    try:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name ="
                                " 'assistant_conversations'").fetchone()
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m051_assistant_conversations.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 51").fetchone()
    finally:
        conn.close()


def _fresh_at_51(path):
    """A fresh database at v51 exactly, so a later migration's table is
    not counted as part of m051's shape (m049's and m050's tests do the
    same)."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= 51],
                    scope="user").apply_pending()
    return conn


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh_at_51(tmp_path / "fresh.db")
    old = _pre_m051(tmp_path)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all("assistant_conversations" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 51],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
