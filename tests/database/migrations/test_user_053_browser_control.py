"""m053: whether the assistant may control the question bank pane, device-local (#1079).

Run with: pytest tests/database/migrations/test_user_053_browser_control.py --no-cov -v
"""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.device_local import DEVICE_LOCAL_SETTING_FIELDS, partition_settings
from database.exceptions import ValidationError
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m053_browser_control

pytestmark = pytest.mark.unit

FIELD = "browser_control_enabled"


def test_registry_has_v53():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(53) - 1] == 52
    assert {m.version: m.name for m in MIGRATIONS}[53] == "browser_control"
    # The max(versions) snapshot and the gap list moved to m054's test
    # (#1089), as the docstring that stood here instructed.


def test_it_is_a_separate_switch_from_reading(db):
    """Owner, #1079: its own switch, separate from #1078's reading switch."""
    db.update_device_settings(bank_page_read_enabled=1)
    assert db.is_browser_control_enabled() is False
    db.update_device_settings(bank_page_read_enabled=0, browser_control_enabled=1)
    assert db.is_browser_control_enabled() is True
    assert db.is_bank_page_read_enabled() is False


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m053.db", user_id=1,
                                username="m053_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}


def test_a_fresh_profile_has_control_off(db):
    """Owner, 2026-11-21: off until the student turns it on."""
    assert FIELD in _columns(db, "device_settings")
    assert db.get_device_settings().browser_control_enabled is False
    assert not db.get_all_settings()[FIELD]
    assert db.is_browser_control_enabled() is False


def test_the_check_never_creates_the_row(db):
    """The MCP server asks on a read-only connection, so the check must not
    write: no row means off."""
    assert db.fetchone("SELECT COUNT(*) AS n FROM device_settings"
                       " WHERE device_id = 'dev-a'")["n"] in (0, 1)
    db.execute("DELETE FROM device_settings")
    db.conn.commit()
    assert db.is_browser_control_enabled() is False
    assert db.fetchone("SELECT COUNT(*) AS n FROM device_settings")["n"] == 0


def test_it_is_device_local_and_belongs_to_one_computer(db):
    assert FIELD in DEVICE_LOCAL_SETTING_FIELDS
    assert partition_settings({FIELD: 1}) == ({}, {FIELD: 1})
    with pytest.raises(ValidationError):
        db.update_preferences(browser_control_enabled=1)
    db.update_device_settings(browser_control_enabled=1)
    assert db.is_browser_control_enabled() is True
    # The same profile opened on another computer arrives with control off.
    other = UserDatabase(db_path=Path(db.db_path), user_id=1,
                         username="m053_user", device_id="dev-b")
    try:
        assert other.is_browser_control_enabled() is False
        assert other.get_device_settings().browser_control_enabled is False
    finally:
        other.close()


def test_no_assistant_can_propose_it(db):
    from database.domains.preferences import PREFERENCE_REFUSALS
    assert FIELD in PREFERENCE_REFUSALS
    with pytest.raises(ValidationError, match="no assistant can propose it"):
        db.validate_preference_changes({FIELD: True})


def test_upgrade_adds_the_column_and_a_rerun_changes_nothing(tmp_path):
    conn = sqlite3.connect(tmp_path / "pre.db")
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 53],
                    scope="user").apply_pending()
    conn.commit()
    conn.execute("INSERT INTO device_settings (device_id) VALUES ('dev-a')")
    conn.commit()
    try:
        m053_browser_control.upgrade(conn)
        conn.commit()
        assert conn.execute("SELECT browser_control_enabled FROM device_settings"
                            ).fetchone()[0] == 0
        m053_browser_control.upgrade(conn)
        conn.commit()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(device_settings)")]
        assert cols.count("browser_control_enabled") == 1
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    """A profile migrated to m053 is structurally a fresh one, so an
    installed .wimi from before m053 is not refused (#593)."""
    from database.schema_fingerprint import compare, fingerprint
    fresh = sqlite3.connect(tmp_path / "fresh.db")
    fresh.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(fresh, registry=[m for m in MIGRATIONS if m.version <= 53],
                    scope="user").apply_pending()
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version < 53],
                    scope="user").apply_pending()
    old.commit()
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all("browser_control_enabled" in m for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 53],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
