"""m042: the assistant's proposal store and write switch (#984 Wave 1).

Run with: pytest tests/database/migrations/test_user_042_assistant_proposals.py --no-cov -v
"""
from __future__ import annotations

import inspect
import sqlite3
import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m042_assistant_proposals

pytestmark = pytest.mark.unit


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m042.db", user_id=1,
                                username="m042_user")
        yield database
        database.close()


def _tables(db):
    return {r["name"] for r in db.fetchall(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(db, table):
    return {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}


# test_registry_has_v42_and_keeps_the_gaps moved to
# test_user_043_assistant_device_settings.py when m043 landed (#984 Wave 6),
# as it instructed: the registry snapshot lives with the newest migration.


def test_nothing_lives_outside_upgrade():
    module = inspect.getsource(m042_assistant_proposals)
    head = module.split("def upgrade(")[0]
    assert "CREATE" not in head.split('"""', 2)[2]


def test_a_fresh_profile_has_the_store_and_the_switch(db):
    assert {"assistant_batches", "assistant_proposals"} <= _tables(db)
    assert {"depends_on_proposal_id", "applied_fingerprint", "before_json",
            "reject_note", "fingerprint"} <= _columns(db, "assistant_proposals")
    assert "mcp_write_enabled" in _columns(db, "device_settings")


def test_the_switch_defaults_to_off(db):
    assert db.get_device_settings().mcp_write_enabled is False
    assert db.is_mcp_write_enabled() is False


def test_no_autoincrement_so_an_insert_writes_nothing_else(db):
    """The MCP server's writer may INSERT into these two tables only; an
    AUTOINCREMENT key would also write sqlite_sequence."""
    for table in ("assistant_batches", "assistant_proposals"):
        sql = db.fetchone("SELECT sql FROM sqlite_master WHERE name = ?",
                          (table,))["sql"]
        assert "AUTOINCREMENT" not in sql.upper()


def test_a_bad_status_is_refused(db):
    db.create_assistant_batch()
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO assistant_proposals (batch_id, op, payload_json,"
            " fingerprint, status) VALUES (1, 'x', '{}', 'f', 'maybe')")


def test_it_applies_to_a_pre_m042_profile_and_a_rerun_changes_nothing(db):
    db.execute("DROP TABLE assistant_proposals")
    db.execute("DROP TABLE assistant_batches")
    db.execute("DELETE FROM schema_migrations WHERE version = 42")
    db.conn.commit()
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()
    assert {"assistant_batches", "assistant_proposals"} <= _tables(db)
    m042_assistant_proposals.upgrade(db.conn)
    db.conn.commit()
    assert db.fetchone("SELECT 1 AS ok FROM schema_migrations"
                       " WHERE version = 42") is not None
