"""m045: the assistant's reasoning level, device-local (#1020).

Run with: pytest tests/database/migrations/test_user_045_assistant_reasoning.py --no-cov -v
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
from database.domains.device_settings import (
    ANTHROPIC_NO_REASONING_OFF, ASSISTANT_REASONING_LEVELS,
)
from database.exceptions import ValidationError
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m045_assistant_reasoning

pytestmark = pytest.mark.unit

FIELD = "assistant_reasoning_effort"


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m045.db", user_id=1,
                                username="m045_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}


def test_registry_has_v45():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(45) - 1] == 44
    assert {m.version: m.name for m in MIGRATIONS}[45] == "assistant_reasoning"
    # The max(versions) snapshot and the gap list moved to m046's test
    # (#1031), as the docstring that stood here instructed.


def test_a_fresh_profile_sends_the_models_default(db):
    """NULL is "Model's default": nothing is sent, which is what WIMI sent
    before the setting existed."""
    assert FIELD in _columns(db, "device_settings")
    assert db.get_device_settings().assistant_reasoning_effort is None
    assert db.get_all_settings()[FIELD] is None


def test_it_is_device_local_and_belongs_to_one_computer(db):
    assert FIELD in DEVICE_LOCAL_SETTING_FIELDS
    with pytest.raises(ValidationError):
        db.update_preferences(assistant_reasoning_effort="low")
    db.update_device_settings(assistant_reasoning_effort="low")
    assert db.get_device_settings().assistant_reasoning_effort == "low"
    other = UserDatabase(db_path=Path(db.db_path), user_id=1,
                         username="m045_user", device_id="dev-b")
    try:
        assert other.get_device_settings().assistant_reasoning_effort is None
    finally:
        other.close()


@pytest.mark.parametrize("level", ASSISTANT_REASONING_LEVELS)
def test_every_offered_level_is_stored(db, level):
    db.update_device_settings(assistant_provider="openai",
                              assistant_model="m", assistant_reasoning_effort=level)
    assert db.get_device_settings().assistant_reasoning_effort == level
    db.update_device_settings(assistant_reasoning_effort=None)
    assert db.get_device_settings().assistant_reasoning_effort is None


@pytest.mark.parametrize("bad", ["bogus", "max", "xhigh", "Low", ""])
def test_an_unknown_level_is_refused_because_a_server_refuses_it(db, bad):
    """Measured (#1020): the owner's server answers 400 to an unknown
    ``reasoning_effort``, so storing one would break every request."""
    with pytest.raises(ValidationError):
        db.update_device_settings(assistant_reasoning_effort=bad)


def test_off_is_refused_for_anthropic_either_way_round(db):
    db.update_device_settings(assistant_provider="anthropic", assistant_model="m")
    with pytest.raises(ValidationError) as exc:
        db.update_device_settings(assistant_reasoning_effort="none")
    assert str(exc.value) == ANTHROPIC_NO_REASONING_OFF
    db.update_device_settings(assistant_provider="openai",
                              assistant_reasoning_effort="none")
    with pytest.raises(ValidationError):
        db.update_device_settings(assistant_provider="anthropic")
    assert db.get_device_settings().assistant_provider == "openai"


def test_it_applies_to_a_pre_m045_profile_and_a_rerun_changes_nothing(db):
    db.execute(f"ALTER TABLE device_settings DROP COLUMN {FIELD}")
    db.execute("DELETE FROM schema_migrations WHERE version = 45")
    db.conn.commit()
    assert FIELD not in _columns(db, "device_settings")
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()
    assert FIELD in _columns(db, "device_settings")
    m045_assistant_reasoning.upgrade(db.conn)
    db.conn.commit()
    assert db.fetchone("SELECT 1 AS ok FROM schema_migrations"
                       " WHERE version = 45") is not None
