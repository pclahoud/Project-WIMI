"""m044: Find related topics' one-time disclosure, device-local (#1007 Wave 2).

Run with: pytest tests/database/migrations/test_user_044_relations_disclosure.py --no-cov -v
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
from database.exceptions import ValidationError
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m044_relations_disclosure

pytestmark = pytest.mark.unit

FIELD = "relations_disclosure_seen"


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m044.db", user_id=1,
                                username="m044_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}


def test_registry_has_v44():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(44) - 1] == 43
    assert {m.version: m.name for m in MIGRATIONS}[44] == "relations_disclosure"
    # The max(versions) snapshot moved to m045's test, as instructed above.


def test_a_fresh_profile_has_not_seen_it(db):
    assert FIELD in _columns(db, "device_settings")
    assert db.get_device_settings().relations_disclosure_seen is False
    assert not db.get_all_settings()[FIELD]


def test_it_is_device_local_and_belongs_to_one_computer(db):
    assert FIELD in DEVICE_LOCAL_SETTING_FIELDS
    with pytest.raises(ValidationError):
        db.update_preferences(relations_disclosure_seen=1)
    db.update_device_settings(relations_disclosure_seen=1)
    assert db.get_device_settings().relations_disclosure_seen is True
    # Another computer opening the same profile has not been told.
    other = UserDatabase(db_path=Path(db.db_path), user_id=1,
                         username="m044_user", device_id="dev-b")
    try:
        assert other.get_device_settings().relations_disclosure_seen is False
    finally:
        other.close()


def test_it_applies_to_a_pre_m044_profile_and_a_rerun_changes_nothing(db):
    db.execute(f"ALTER TABLE device_settings DROP COLUMN {FIELD}")
    db.execute("DELETE FROM schema_migrations WHERE version = 44")
    db.conn.commit()
    assert FIELD not in _columns(db, "device_settings")
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()
    assert FIELD in _columns(db, "device_settings")
    m044_relations_disclosure.upgrade(db.conn)
    db.conn.commit()
    assert db.fetchone("SELECT 1 AS ok FROM schema_migrations"
                       " WHERE version = 44") is not None
