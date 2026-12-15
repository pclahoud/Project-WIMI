"""m062: whether an assistant may read and change Anki, device-local (#1203 Wave 2).

Run with: pytest tests/database/migrations/test_user_062_assistant_anki_switches.py --no-cov -v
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
from database.migrations.user import MIGRATIONS, m062_assistant_anki_switches

pytestmark = pytest.mark.unit

READ = "assistant_anki_read_enabled"
CHANGE = "assistant_anki_change_enabled"
FIELDS = (READ, CHANGE)


def test_registry_has_v62_and_keeps_the_gaps():
    """The registry snapshot, moved here from m061's test as it instructs.

    **A new migration will make this fail, and the fix is to MOVE these lines
    into its test, not to loosen them.** Carried m023 -> ... -> m061 -> here.
    """
    versions = [m.version for m in MIGRATIONS]
    assert versions == sorted(versions)
    assert versions[versions.index(62) - 1] == 61
    for skipped in (8, 11, 12, 13, 14, 29):
        assert skipped not in versions
    assert {m.version: m.name for m in MIGRATIONS}[62] == "assistant_anki_switches"
    assert max(versions) == 62


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m062.db", user_id=1,
                                username="m062_user", device_id="dev-a")
        yield database
        database.close()


def test_a_fresh_profile_has_both_off(db):
    """Owner, Q8 on #1203: off until the student turns them on."""
    columns = {r["name"] for r in db.fetchall("PRAGMA table_info(device_settings)")}
    assert set(FIELDS) <= columns
    settings = db.get_device_settings()
    assert settings.assistant_anki_read_enabled is False
    assert settings.assistant_anki_change_enabled is False
    assert db.is_assistant_anki_read_enabled() is False
    assert db.is_assistant_anki_change_enabled() is False


def test_the_two_are_separate_switches_and_no_existing_switch_is_one(db):
    """"No existing switch" (Q8): the Anki panel's switch and the WIMI write
    switch turn neither on, and each Anki switch is its own column."""
    db.update_device_settings(anki_integration_enabled=1, mcp_write_enabled=1,
                              bank_page_read_enabled=1, browser_control_enabled=1)
    assert db.is_assistant_anki_read_enabled() is False
    assert db.is_assistant_anki_change_enabled() is False
    db.update_device_settings(assistant_anki_read_enabled=1)
    assert db.is_assistant_anki_read_enabled() is True
    assert db.is_assistant_anki_change_enabled() is False
    db.update_device_settings(assistant_anki_read_enabled=0,
                              assistant_anki_change_enabled=1)
    assert db.is_assistant_anki_read_enabled() is False
    assert db.is_assistant_anki_change_enabled() is True


def test_the_checks_never_create_the_row(db):
    db.execute("DELETE FROM device_settings")
    db.conn.commit()
    assert db.is_assistant_anki_read_enabled() is False
    assert db.is_assistant_anki_change_enabled() is False
    assert db.fetchone("SELECT COUNT(*) AS n FROM device_settings")["n"] == 0


@pytest.mark.parametrize("field", FIELDS)
def test_each_is_device_local_and_belongs_to_one_computer(db, field):
    assert field in DEVICE_LOCAL_SETTING_FIELDS
    assert partition_settings({field: 1}) == ({}, {field: 1})
    with pytest.raises(ValidationError):
        db.update_preferences(**{field: 1})
    db.update_device_settings(**{field: 1})
    assert getattr(db.get_device_settings(), field) is True
    other = UserDatabase(db_path=Path(db.db_path), user_id=1,
                         username="m062_user", device_id="dev-b")
    try:
        assert getattr(other.get_device_settings(), field) is False
        assert other.is_assistant_anki_read_enabled() is False
        assert other.is_assistant_anki_change_enabled() is False
    finally:
        other.close()


@pytest.mark.parametrize("field", FIELDS)
def test_no_assistant_can_propose_it(db, field):
    from database.domains.preferences import PREFERENCE_REFUSALS
    assert field in PREFERENCE_REFUSALS
    with pytest.raises(ValidationError, match="no assistant can propose it"):
        db.validate_preference_changes({field: True})


def test_upgrade_adds_both_columns_and_a_rerun_changes_nothing(tmp_path):
    conn = sqlite3.connect(tmp_path / "pre.db")
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=[m for m in MIGRATIONS if m.version < 62],
                    scope="user").apply_pending()
    conn.commit()
    conn.execute("INSERT INTO device_settings (device_id) VALUES ('dev-a')")
    conn.commit()
    try:
        m062_assistant_anki_switches.upgrade(conn)
        conn.commit()
        row = conn.execute(f"SELECT {READ}, {CHANGE} FROM device_settings").fetchone()
        assert tuple(row) == (0, 0)
        m062_assistant_anki_switches.upgrade(conn)
        conn.commit()
        cols = [r[1] for r in conn.execute("PRAGMA table_info(device_settings)")]
        assert cols.count(READ) == 1 and cols.count(CHANGE) == 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"INSERT INTO device_settings (device_id, {READ})"
                         " VALUES ('dev-b', NULL)")
    finally:
        conn.close()


def test_the_schema_fingerprint_matches_after_migrating(tmp_path):
    """A profile migrated to m062 is structurally a fresh one, so an
    installed .wimi from before m062 is not refused (#593)."""
    from database.schema_fingerprint import compare, fingerprint
    fresh = sqlite3.connect(tmp_path / "fresh.db")
    fresh.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(fresh, registry=[m for m in MIGRATIONS if m.version <= 62],
                    scope="user").apply_pending()
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version < 62],
                    scope="user").apply_pending()
    old.commit()
    try:
        missing = compare(fingerprint(fresh), fingerprint(old))
        assert missing and all(any(f in m for f in FIELDS) for m in missing), missing
        MigrationRunner(old, registry=[m for m in MIGRATIONS if m.version <= 62],
                        scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(old)) == []
    finally:
        fresh.close()
        old.close()
