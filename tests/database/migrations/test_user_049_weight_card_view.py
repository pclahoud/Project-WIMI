"""m049: the weight card's remembered view (#831 Wave 3).

Run with: pytest tests/database/migrations/test_user_049_weight_card_view.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m049_weight_card_view

pytestmark = pytest.mark.unit


def test_registry_has_v49():
    """v49 is registered after v48. The registry snapshot (``max()`` and the
    gaps) moved to m050's test, as it instructs."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(49) - 1] == 48
    assert {m.version: m.name for m in MIGRATIONS}[49] == "weight_card_view"


def _pre_m049(tmp_path):
    path = tmp_path / "pre.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 49],
                    scope="user").apply_pending()
    conn.execute("INSERT OR IGNORE INTO user_preferences (user_id) VALUES (1)")
    conn.commit()
    return conn


def _fresh(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
    return conn


def test_the_column_is_nullable_text_with_no_default_and_no_check(tmp_path):
    conn = _fresh(tmp_path / "f.db")
    try:
        col = {r[1]: r for r in conn.execute("PRAGMA table_info(user_preferences)")}
        c = col["weight_card_view"]
        assert (c[2], c[3], c[4]) == ("TEXT", 0, None)
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'user_preferences'"
                           ).fetchone()[0]
        assert "weight_card_view IN" not in sql, "m028/m031/m048's rule: no CHECK here"
    finally:
        conn.close()


def test_an_existing_profile_reads_null_and_a_rerun_changes_nothing(tmp_path):
    conn = _pre_m049(tmp_path)
    try:
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        assert conn.execute("SELECT weight_card_view FROM user_preferences"
                            ).fetchone()[0] is None
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m049_weight_card_view.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 49").fetchone()
    finally:
        conn.close()


def _fresh_at_49(path):
    """A fresh profile as of m049, so a later migration's table is not
    counted as part of m049's shape (m048's test does the same)."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= 49],
                    scope="user").apply_pending()
    return conn


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh_at_49(tmp_path / "fresh.db")
    old = _pre_m049(tmp_path)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all("weight_card_view" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 49],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
