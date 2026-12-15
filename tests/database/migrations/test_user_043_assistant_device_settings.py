"""m043: the assistant panel's model settings, device-local (#984 Wave 6).

Run with: pytest tests/database/migrations/test_user_043_assistant_device_settings.py --no-cov -v
"""
from __future__ import annotations

import inspect
import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
from database.exceptions import ValidationError
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m043_assistant_device_settings

pytestmark = pytest.mark.unit

FIELDS = ("assistant_provider", "assistant_model", "assistant_endpoint")


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m043.db", user_id=1,
                                username="m043_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}


# test_registry_has_v43_and_keeps_the_gaps moved to
# test_user_044_relations_disclosure.py (#1007 Wave 2), as it instructs.


def test_nothing_lives_outside_upgrade():
    module = inspect.getsource(m043_assistant_device_settings)
    head = module.split("def upgrade(")[0]
    assert "ALTER" not in head.split('"""', 2)[2]


def test_a_fresh_profile_has_the_three_columns_unset(db):
    assert set(FIELDS) <= _columns(db, "device_settings")
    device = db.get_device_settings()
    assert (device.assistant_provider, device.assistant_model,
            device.assistant_endpoint) == (None, None, None)


def test_all_three_are_device_local(db):
    assert set(FIELDS) <= set(DEVICE_LOCAL_SETTING_FIELDS)
    with pytest.raises(ValidationError):
        db.update_preferences(assistant_provider="local")


def test_no_column_could_hold_a_key():
    """The key is in the credential store; nothing in the schema is named
    for one."""
    source = inspect.getsource(m043_assistant_device_settings)
    for word in ("api_key", "secret", "token", "password"):
        assert word not in source.split("def upgrade(")[1].lower()


def test_the_values_are_checked(db):
    db.update_settings(assistant_provider="local",
                       assistant_model="  llama3.1  ",
                       assistant_endpoint="http://127.0.0.1:11434/v1")
    s = db.get_all_settings()
    assert s["assistant_provider"] == "local"
    assert s["assistant_model"] == "llama3.1"
    for bad in ({"assistant_provider": "chatbot"},
                {"assistant_endpoint": "ftp://127.0.0.1"},
                {"assistant_model": "x" * 301}):
        with pytest.raises(ValidationError):
            db.update_device_settings(**bad)


def test_it_applies_to_a_pre_m043_profile_and_a_rerun_changes_nothing(db):
    for name in FIELDS:
        db.execute(f"ALTER TABLE device_settings DROP COLUMN {name}")
    db.execute("DELETE FROM schema_migrations WHERE version = 43")
    db.conn.commit()
    assert not set(FIELDS) & _columns(db, "device_settings")
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()
    assert set(FIELDS) <= _columns(db, "device_settings")
    m043_assistant_device_settings.upgrade(db.conn)
    db.conn.commit()
    assert db.fetchone("SELECT 1 AS ok FROM schema_migrations"
                       " WHERE version = 43") is not None


def test_a_model_on_this_computer_must_be_on_this_computer(db):
    """Settings promises a local model sends nothing off the computer, so the
    'local' kind takes only a loopback host; a server elsewhere is an
    OpenAI-compatible service, which shows the disclosure."""
    from database.domains.device_settings import LOCAL_ENDPOINT_MESSAGE
    for good in ("http://127.0.0.1:11434/v1", "http://localhost:1234/v1",
                 "http://[::1]:8080/v1", "http://127.0.0.2/v1"):
        db.update_device_settings(assistant_provider="local", assistant_endpoint=good)
    for bad in ("http://203.0.113.20:11434/v1", "https://api.example.com/v1",
                "http://localhost.example.com/v1", "http:///v1"):
        with pytest.raises(ValidationError) as exc:
            db.update_device_settings(assistant_provider="local", assistant_endpoint=bad)
        assert str(exc.value) == LOCAL_ENDPOINT_MESSAGE, bad
    # Switching an existing remote endpoint to 'local' is refused too, and the
    # same address is fine as an OpenAI-compatible service.
    db.update_device_settings(assistant_provider="openai",
                              assistant_endpoint="http://203.0.113.20:11434/v1")
    with pytest.raises(ValidationError):
        db.update_device_settings(assistant_provider="local")
    assert db.get_device_settings().assistant_provider == "openai"
