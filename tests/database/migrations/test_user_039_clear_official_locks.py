"""m039 clears the locks the old *Official (Locked)* path wrote (#968).

The owner's own reference profile holds no such row, so the profile here is
seeded: four subjects locked under each ``weight_source`` the app writes,
one Official subject never locked, and one archived Official lock. v39 is
then unstamped and the runner applies m039 as an import into this release
would. Every assertion that something changed has a control beside it that
must not, so a migration that unlocked everything would not pass.
"""
from __future__ import annotations

import inspect
import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m039_clear_official_locks

EXAM = "M039 Exam"


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m039.db", user_id=1,
                                username="m039_user")
        yield database
        database.close()


def _subject(db, name, *, source, locked, parent_id=None):
    """A subject written the way ``createSubjectNodeWithWeight`` did."""
    return db.create_subject_node_with_weight(
        exam_context=EXAM, name=name, parent_id=parent_id, level_type="System",
        exam_weight_low=10.0, exam_weight_high=20.0,
        weight_source=source, weight_locked=locked).id


@pytest.fixture
def profile(db):
    db.create_exam_context(exam_name=EXAM, exam_description="")
    root = _subject(db, "Root", source="user_defined", locked=False)
    ids = {
        "official_locked": _subject(db, "Official locked", source="official",
                                    locked=True, parent_id=root),
        "official_unlocked": _subject(db, "Official open", source="official",
                                      locked=False, parent_id=root),
        "user_defined_locked": _subject(db, "User locked", source="user_defined",
                                        locked=True, parent_id=root),
        "user_estimate_locked": _subject(db, "Estimate locked",
                                         source="user_estimate", locked=True,
                                         parent_id=root),
        "derived_locked": _subject(db, "Derived locked", source="derived",
                                   locked=True, parent_id=root),
        "archived_official_locked": _subject(db, "Archived official",
                                             source="official", locked=True,
                                             parent_id=root),
    }
    db.execute("UPDATE subject_nodes SET status = 'archived' WHERE id = ?",
               (ids["archived_official_locked"],))
    # An anchor on the Official subject's edge: anchoring is a separate,
    # deliberate action and m039 must leave it alone.
    db.execute("UPDATE subject_edges SET is_anchor = 1 WHERE child_id = ?",
               (ids["official_locked"],))
    db.execute("DELETE FROM schema_migrations WHERE version = 39")
    db.conn.commit()
    return db, ids


def _locked(db, node_id) -> int:
    return db.fetchone("SELECT weight_locked FROM subject_nodes WHERE id = ?",
                       (node_id,))["weight_locked"]


def _migrate(db):
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()


# --------------------------------------------------------------- registry


def test_registry_has_v39():
    """The registry snapshot moved to test_user_040_shared_question_banks.py
    when m040 landed (#989), as its docstring instructed."""
    versions = [m.version for m in MIGRATIONS]
    assert versions[versions.index(39) - 1] == 38
    assert {m.version: m.name for m in MIGRATIONS}[39] == "clear_official_locks"


def test_nothing_lives_outside_upgrade():
    module = inspect.getsource(m039_clear_official_locks)
    assert "from database" not in module and "from .." not in module


# --------------------------------------------------------------- the clear


def test_the_premise_holds_before_the_migration(profile):
    db, ids = profile
    assert all(_locked(db, i) == 1 for k, i in ids.items()
               if k != "official_unlocked")
    assert db.fetchone("SELECT 1 FROM schema_migrations WHERE version = 39") is None


def test_an_official_lock_is_cleared(profile):
    db, ids = profile
    _migrate(db)
    assert _locked(db, ids["official_locked"]) == 0


def test_an_archived_official_lock_is_cleared_too(profile):
    db, ids = profile
    _migrate(db)
    assert _locked(db, ids["archived_official_locked"]) == 0


@pytest.mark.parametrize("key", ["user_defined_locked", "user_estimate_locked",
                                 "derived_locked"])
def test_a_lock_on_any_other_source_stays(profile, key):
    db, ids = profile
    _migrate(db)
    assert _locked(db, ids[key]) == 1


def test_the_source_and_the_edge_anchor_are_untouched(profile):
    db, ids = profile
    _migrate(db)
    row = db.fetchone("SELECT weight_source FROM subject_nodes WHERE id = ?",
                      (ids["official_locked"],))
    assert row["weight_source"] == "official"
    edge = db.fetchone("SELECT is_anchor FROM subject_edges WHERE child_id = ?",
                       (ids["official_locked"],))
    assert edge["is_anchor"] == 1
    assert _locked(db, ids["official_unlocked"]) == 0


def test_it_is_stamped_and_a_rerun_changes_nothing(profile):
    db, ids = profile
    _migrate(db)
    assert db.fetchone("SELECT 1 FROM schema_migrations WHERE version = 39")
    before = db.fetchall("SELECT id, weight_locked FROM subject_nodes ORDER BY id")
    m039_clear_official_locks.upgrade(db.conn)
    after = db.fetchall("SELECT id, weight_locked FROM subject_nodes ORDER BY id")
    assert [tuple(r) for r in before] == [tuple(r) for r in after]
