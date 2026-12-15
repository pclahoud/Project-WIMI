"""m055: how many steps WIMI may take in one turn, and when it stops for
repeated steps (#1095).

Run with: pytest tests/database/migrations/test_user_055_assistant_step_limit.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m055_assistant_step_limit

pytestmark = pytest.mark.unit

FIELD = "assistant_step_limit"
REPEAT = "assistant_repeat_stop"
FIELDS = (FIELD, REPEAT)


def test_registry_has_v55():
    """The registry snapshot moved to m056's test (#1117 Wave 0)."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(55) - 1] == 54
    assert {m.version: m.name for m in MIGRATIONS}[55] == "assistant_step_limit"


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    conn.execute("INSERT OR IGNORE INTO user_preferences (user_id) VALUES (1)")
    conn.commit()
    return conn


@pytest.mark.parametrize("field", FIELDS)
def test_the_column_is_nullable_integer_with_no_default_and_no_check(tmp_path, field):
    conn = _at(tmp_path / "f.db", 55)
    try:
        col = {r[1]: r for r in conn.execute("PRAGMA table_info(user_preferences)")}
        c = col[field]
        assert (c[2], c[3], c[4]) == ("INTEGER", 0, None)
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'user_preferences'"
                           ).fetchone()[0]
        assert field + " BETWEEN" not in sql and field + " >" not in sql, (
            "m049's rule: no CHECK on user_preferences; the range is in code")
    finally:
        conn.close()


def test_an_existing_profile_reads_null_and_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 54)
    try:
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        assert tuple(conn.execute(f"SELECT {FIELD}, {REPEAT} FROM user_preferences"
                                  ).fetchone()) == (None, None)
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m055_assistant_step_limit.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 55").fetchone()
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 55)
    old = _at(tmp_path / "old.db", 54)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all(any(f in m for f in FIELDS) for m in missing), missing
        assert all(any(f in m for m in missing) for f in FIELDS), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 55],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
