"""m061: the folders an assistant may read images from without asking (#1153).

Run with: pytest tests/database/migrations/test_user_061_assistant_image_folders.py --no-cov -v
"""
from __future__ import annotations

import sqlite3

import pytest

from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m061_assistant_image_folders

pytestmark = pytest.mark.unit

COLUMN = "assistant_image_folders"


def test_registry_has_v61():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(61) - 1] == 60
    assert {m.version: m.name for m in MIGRATIONS}[61] == "assistant_image_folders"
    # The max(versions) snapshot and the gap list moved to m062's test
    # (#1203 Wave 2), as the docstring that stood here instructed.


def _at(path, top):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version <= top],
                    scope="user").apply_pending()
    conn.commit()
    return conn


def test_an_existing_row_trusts_nothing_and_a_rerun_changes_nothing(tmp_path):
    conn = _at(tmp_path / "pre.db", 60)
    try:
        conn.execute("INSERT INTO device_settings (device_id) VALUES ('dev-a')")
        conn.commit()
        MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
        conn.commit()
        assert conn.execute(f"SELECT {COLUMN} FROM device_settings").fetchone()[0] == "[]"
        before = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        m061_assistant_image_folders.upgrade(conn)
        conn.commit()
        after = conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
        assert conn.execute("SELECT 1 FROM schema_migrations WHERE version = 61").fetchone()
    finally:
        conn.close()


def test_the_column_is_never_null(tmp_path):
    conn = _at(tmp_path / "f.db", 61)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"INSERT INTO device_settings (device_id, {COLUMN})"
                         " VALUES ('dev-a', NULL)")
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    """A profile migrated to m061 is structurally a fresh one, so an
    installed .wimi from before m061 is not refused (#593)."""
    from database.schema_fingerprint import compare, fingerprint
    fresh = _at(tmp_path / "fresh.db", 61)
    old = _at(tmp_path / "old.db", 60)
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all(COLUMN in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 61],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
