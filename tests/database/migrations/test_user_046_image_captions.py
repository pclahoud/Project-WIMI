"""m046: one caption per image (#1031).

Run with: pytest tests/database/migrations/test_user_046_image_captions.py --no-cov -v
"""
from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m046_image_captions

pytestmark = pytest.mark.unit


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m046.db", user_id=1,
                                username="m046_user", device_id="dev-a")
        yield database
        database.close()


def _columns(db, table):
    return {r["name"]: r for r in db.fetchall(f"PRAGMA table_info({table})")}


def test_registry_has_v46():
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(46) - 1] == 45
    assert {m.version: m.name for m in MIGRATIONS}[46] == "image_captions"
    # The max(versions) snapshot and the gap list moved to m047's test
    # (#998), as the docstring that stood here instructed.


def test_a_fresh_profile_has_a_nullable_caption_on_the_image(db):
    """On ``entry_media`` (the image), not on the per-entry mapping
    (decision 1), and NULL by default: no image has a caption yet."""
    cols = _columns(db, "entry_media")
    assert "caption" in cols
    assert cols["caption"]["notnull"] == 0
    assert cols["caption"]["dflt_value"] is None
    assert "caption" not in _columns(db, "entry_media_mapping")


def test_it_applies_to_a_pre_m046_profile_and_keeps_its_images(db):
    exam = db.create_exam_context(exam_name="m046", exam_description="")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=1,
        session_name="s", date_encountered=date(2026, 11, 16))
    entry = db.create_question_entry(session.id, "a", "b")
    db.add_entry_media(entry.id, "u-1", original_filename="a.png")
    db.conn.commit()
    db.execute("ALTER TABLE entry_media DROP COLUMN caption")
    db.execute("DELETE FROM schema_migrations WHERE version = 46")
    db.conn.commit()
    assert "caption" not in _columns(db, "entry_media")

    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()
    assert "caption" in _columns(db, "entry_media")
    row = db.fetchone("SELECT file_uuid, caption FROM entry_media")
    assert row["file_uuid"] == "u-1" and row["caption"] is None

    # A rerun changes nothing.
    m046_image_captions.upgrade(db.conn)
    db.conn.commit()
    assert db.fetchone("SELECT 1 AS ok FROM schema_migrations"
                       " WHERE version = 46") is not None


def _fresh(path):
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    MigrationRunner(conn, registry=MIGRATIONS, scope="user").apply_pending()
    return conn


def test_the_schema_fingerprint_both_ways(db, tmp_path):
    """#593's preflight compares an incoming profile with a freshly migrated
    database, so m046 moves the expected shape with it. Both directions:

    * a pre-m046 profile, compared as it is, lacks the column -- which is
      why an import migrates first -- and once migrated it matches;
    * a profile that has the column, compared with the shape before m046,
      has only an addition, which the comparison allows.
    """
    from database.schema_fingerprint import compare, fingerprint
    fresh = _fresh(tmp_path / "fresh.db")
    try:
        db.execute("ALTER TABLE entry_media DROP COLUMN caption")
        db.execute("DELETE FROM schema_migrations WHERE version = 46")
        db.conn.commit()
        before = fingerprint(db.conn)
        assert compare(fingerprint(fresh), before) == [
            'the table "entry_media" has no column "caption"']

        MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()
        assert compare(fingerprint(fresh), fingerprint(db.conn)) == []
        assert compare(before, fingerprint(fresh)) == []
    finally:
        fresh.close()
