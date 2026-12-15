"""m041: the order a bank was set on an exam (#991).

Run with: pytest tests/database/migrations/test_user_041_bank_link_order.py --no-cov -v
"""
from __future__ import annotations

import inspect
import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m041_bank_link_order


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m041.db", user_id=1,
                                username="m041_user")
        yield database
        database.close()


def _columns(db):
    return {r["name"] for r in db.fetchall(
        "PRAGMA table_info(question_source_exams)")}


@pytest.fixture
def pre_m041(db):
    """A profile as m040 left it: links with no order column."""
    a = db.create_exam_context(exam_name="Step 1").id
    b = db.create_exam_context(exam_name="Step 2 CK").id
    ids = []
    for name in ("UWorld", "Amboss", "NBME"):
        ids.append(db.execute(
            "INSERT INTO question_sources (user_id, source_name, url)"
            " VALUES (?, ?, ?)", (db.user_id, name, "https://x.example"))
            .lastrowid)
    db.execute("DROP TABLE question_source_exams")
    db.execute(
        "CREATE TABLE question_source_exams ("
        " question_source_id INTEGER NOT NULL"
        "  REFERENCES question_sources(id) ON DELETE CASCADE,"
        " exam_context_id INTEGER NOT NULL"
        "  REFERENCES exam_contexts(id) ON DELETE CASCADE,"
        " PRIMARY KEY (question_source_id, exam_context_id)) WITHOUT ROWID")
    db.execute("CREATE INDEX idx_question_source_exams_exam"
               " ON question_source_exams (exam_context_id)")
    # Inserted out of id order, so the backfill must not follow insert order.
    for source, exam in ((ids[2], a), (ids[0], a), (ids[1], b), (ids[2], b)):
        db.execute("INSERT INTO question_source_exams VALUES (?, ?)",
                   (source, exam))
    db.execute("DELETE FROM schema_migrations WHERE version = 41")
    db.conn.commit()
    return db, ids, a, b


def _migrate(db):
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()


def _order(db, exam_id):
    return [(r["question_source_id"], r["link_order"]) for r in db.fetchall(
        "SELECT question_source_id, link_order FROM question_source_exams"
        " WHERE exam_context_id = ? ORDER BY link_order", (exam_id,))]


# test_registry_has_v41_and_keeps_the_gaps moved to
# test_user_042_assistant_proposals.py when m042 landed (#984 Wave 1), as it
# instructed: the registry snapshot lives with the newest migration.


def test_nothing_lives_outside_upgrade():
    module = inspect.getsource(m041_bank_link_order)
    head = module.split("def upgrade(")[0]
    assert "ALTER" not in head.split('"""', 2)[2]


def test_a_fresh_profile_has_the_column(db):
    assert "link_order" in _columns(db)


def test_the_backfill_ranks_each_exam_by_bank_id(pre_m041):
    db, ids, a, b = pre_m041
    assert "link_order" not in _columns(db)
    _migrate(db)
    assert _order(db, a) == [(ids[0], 1), (ids[2], 2)]
    assert _order(db, b) == [(ids[1], 1), (ids[2], 2)]


def test_it_is_stamped_and_a_rerun_changes_nothing(pre_m041):
    db, _, a, b = pre_m041
    _migrate(db)
    before = (_order(db, a), _order(db, b))
    assert db.fetchone("SELECT 1 AS ok FROM schema_migrations"
                       " WHERE version = 41") is not None
    m041_bank_link_order.upgrade(db.conn)
    db.conn.commit()
    assert (_order(db, a), _order(db, b)) == before


def test_a_new_link_after_the_migration_goes_last(pre_m041):
    db, ids, a, _ = pre_m041
    _migrate(db)
    db.add_question_source_to_exam(ids[1], a)
    assert _order(db, a)[-1] == (ids[1], 3)
