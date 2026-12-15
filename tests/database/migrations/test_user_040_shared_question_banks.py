"""m040 lists one question bank on many exams and merges duplicates (#989).

The profile is seeded the way a pre-m040 profile looks: the junction table is
dropped, v40 unstamped, and ``question_sources`` rows carry an exam NAME in
``exam_context``. Then the runner applies m040 as an import into this release
would. Every assertion that something merged or moved has a control beside it
that must not, so a migration that merged everything would not pass.
"""
from __future__ import annotations

import inspect
import tempfile
from pathlib import Path

import pytest

from database import UserDatabase
from database.migration_runner import MigrationRunner
from database.migrations.user import MIGRATIONS, m040_shared_question_banks


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        database = UserDatabase(db_path=Path(tmp) / "m040.db", user_id=1,
                                username="m040_user")
        yield database
        database.close()


def _source(db, name, *, exam=None, url=None, kind="commercial_prep",
            active=1, description=None):
    return db.execute(
        "INSERT INTO question_sources (user_id, source_name, source_type,"
        " exam_context, url, is_active, description)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (db.user_id, name, kind, exam, url, active, description)).lastrowid


@pytest.fixture
def profile(db):
    a = db.create_exam_context(exam_name="Step 1").id
    b = db.create_exam_context(exam_name="Step 2 CK").id
    c = db.create_exam_context(exam_name="Shelf").id
    db.execute("DROP TABLE question_source_exams")
    # m041 adds a column to the table dropped above, so it reruns too.
    db.execute("DELETE FROM schema_migrations WHERE version >= 40")
    ids = {
        # A mergeable group: same type, one address once trimmed, one NULL.
        "uw_a": _source(db, "UWorld", exam="Step 1", url="https://uw.example"),
        "uw_b": _source(db, "uworld ", exam="Step 2 CK", url=None,
                        description="from the second row"),
        "uw_all": _source(db, " UWORLD", exam=None, url=" https://uw.example "),
        # Conflicts: different addresses, and different types.
        "amb_a": _source(db, "Amboss", exam="Step 1", url="https://a.example"),
        "amb_b": _source(db, "amboss", exam="Step 2 CK", url="https://b.example"),
        "kap_a": _source(db, "Kaplan", exam="Step 1", kind="textbook"),
        "kap_b": _source(db, "KAPLAN", exam="Step 2 CK"),
        # A name no exam holds, and an inactive row named like the merge.
        "orphan": _source(db, "NBME", exam="Deleted Exam"),
        "gone": _source(db, "UWorld", exam="Step 1", active=0),
    }
    exams = {"a": a, "b": b, "c": c}
    db.conn.commit()
    return db, ids, exams


def _migrate(db):
    MigrationRunner(db.conn, registry=MIGRATIONS, scope="user").apply_pending()


def _links(db, source_id):
    return sorted(r["exam_context_id"] for r in db.fetchall(
        "SELECT exam_context_id FROM question_source_exams"
        " WHERE question_source_id = ?", (source_id,)))


def _exists(db, source_id):
    return db.fetchone("SELECT 1 FROM question_sources WHERE id = ?",
                       (source_id,)) is not None


# --------------------------------------------------------------- registry


# The registry snapshot moved to m041's test (#991), as it instructs.


def test_nothing_lives_outside_upgrade():
    module = inspect.getsource(m040_shared_question_banks)
    assert "from database" not in module and "from .." not in module
    head = module.split("def upgrade(")[0]
    assert "INSERT" not in head.split('"""', 2)[2]


def test_the_premise_holds_before_the_migration(profile):
    db, ids, _ = profile
    assert db.fetchone("SELECT 1 FROM sqlite_master WHERE name ="
                       " 'question_source_exams'") is None
    assert all(_exists(db, i) for i in ids.values())


# --------------------------------------------------------------- backfill


def test_a_name_becomes_that_exams_link(profile):
    db, ids, ex = profile
    _migrate(db)
    assert _links(db, ids["amb_a"]) == [ex["a"]]
    assert _links(db, ids["amb_b"]) == [ex["b"]]


def test_null_becomes_every_exam_that_exists_now(profile):
    """Decision 3. The NULL row is merged here, so its links show on the
    survivor; a lone NULL row is checked on its own below."""
    db, ids, ex = profile
    _migrate(db)
    assert _links(db, ids["uw_a"]) == sorted(ex.values())


def test_a_lone_null_row_is_listed_on_every_exam(db):
    exams = sorted(db.create_exam_context(exam_name=n).id for n in ("X", "Y"))
    db.execute("DROP TABLE question_source_exams")
    # m041 adds a column to the table dropped above, so it reruns too.
    db.execute("DELETE FROM schema_migrations WHERE version >= 40")
    sid = _source(db, "Anki deck", exam=None)
    db.conn.commit()
    _migrate(db)
    assert _links(db, sid) == exams
    later = db.create_exam_context(exam_name="Z").id
    assert later not in _links(db, sid), "a new exam starts with no banks"


def test_a_name_no_exam_holds_gets_no_link(profile):
    db, ids, _ = profile
    _migrate(db)
    assert _exists(db, ids["orphan"]) and _links(db, ids["orphan"]) == []


def test_an_inactive_row_is_untouched(profile):
    db, ids, _ = profile
    before = tuple(db.fetchone("SELECT * FROM question_sources WHERE id = ?",
                               (ids["gone"],)))
    _migrate(db)
    after = tuple(db.fetchone("SELECT * FROM question_sources WHERE id = ?",
                              (ids["gone"],)))
    assert before == after
    assert _links(db, ids["gone"]) == []


# --------------------------------------------------------------- merge


def test_a_compatible_group_merges_into_the_lowest_id(profile):
    db, ids, _ = profile
    _migrate(db)
    assert _exists(db, ids["uw_a"])
    assert not _exists(db, ids["uw_b"]) and not _exists(db, ids["uw_all"])
    row = db.fetchone("SELECT url, description FROM question_sources WHERE id = ?",
                      (ids["uw_a"],))
    assert row["url"] == "https://uw.example"
    assert row["description"] == "from the second row"


def test_the_survivor_takes_the_url_when_it_had_none(db):
    e = db.create_exam_context(exam_name="E").id
    db.execute("DROP TABLE question_source_exams")
    # m041 adds a column to the table dropped above, so it reruns too.
    db.execute("DELETE FROM schema_migrations WHERE version >= 40")
    first = _source(db, "Bank", exam="E")
    second = _source(db, "bank", exam="E", url="https://bank.example")
    db.conn.commit()
    _migrate(db)
    assert not _exists(db, second)
    assert db.fetchone("SELECT url FROM question_sources WHERE id = ?",
                       (first,))["url"] == "https://bank.example"
    assert _links(db, first) == [e]


@pytest.mark.parametrize("pair", [("amb_a", "amb_b"), ("kap_a", "kap_b")])
def test_a_conflicting_group_is_left_alone(profile, pair):
    db, ids, _ = profile
    _migrate(db)
    assert all(_exists(db, ids[k]) for k in pair)


def test_a_merge_repoints_everything_that_named_a_loser(profile):
    db, ids, ex = profile
    keep, b, c = ids["uw_a"], ids["uw_b"], ids["uw_all"]
    session = db.execute(
        "INSERT INTO review_sessions (user_id, exam_context_id,"
        " question_source_id, date_encountered, total_questions,"
        " total_incorrect) VALUES (?, ?, ?, '2026-11-01', 10, 2)",
        (db.user_id, ex["b"], b)).lastrowid
    template = db.execute(
        "INSERT INTO session_templates (user_id, exam_context_id,"
        " question_source_id, name) VALUES (?, ?, ?, 'Daily block')",
        (db.user_id, ex["a"], c)).lastrowid
    plan = db.execute(
        "INSERT INTO planned_sessions (uid, user_id, exam_context_id,"
        " question_source_id, planned_date) VALUES ('p1', ?, ?, ?, '2026-11-20')",
        (db.user_id, ex["b"], b)).lastrowid
    anki_t = db.execute(
        "INSERT INTO anki_search_templates (exam_context_id, question_source_id,"
        " template) VALUES (?, ?, 'qid:{qid}')", (ex["a"], b)).lastrowid
    anki_m = db.execute(
        "INSERT INTO anki_question_matches (exam_context_id, question_source_id,"
        " question_id, last_synced_at) VALUES (?, ?, 'q1', '2026-11-01')",
        (ex["a"], c)).lastrowid
    dss = db.execute(
        "INSERT INTO device_source_settings (device_id, source_id,"
        " pane_desktop_site) VALUES ('laptop', ?, 0)", (c,)).lastrowid
    db.execute("INSERT INTO user_preferences (user_id, pane_default_source_id)"
               " VALUES (?, ?)", (db.user_id, b))
    db.conn.commit()

    _migrate(db)

    def col(table, rid, column="question_source_id"):
        return db.fetchone(f"SELECT {column} FROM {table} WHERE id = ?",
                           (rid,))[column]
    assert col("review_sessions", session) == keep
    assert col("session_templates", template) == keep
    assert col("planned_sessions", plan) == keep
    assert col("anki_search_templates", anki_t) == keep
    assert col("anki_question_matches", anki_m) == keep
    assert col("device_source_settings", dss, "source_id") == keep
    assert db.fetchone("SELECT pane_default_source_id AS p"
                       " FROM user_preferences")["p"] == keep
    assert db.fetchone("PRAGMA foreign_key_check") is None


def test_a_unique_collision_keeps_the_survivors_row(profile):
    db, ids, ex = profile
    keep, loser = ids["uw_a"], ids["uw_b"]
    mine = db.execute(
        "INSERT INTO device_source_settings (device_id, source_id,"
        " pane_desktop_site) VALUES ('desk', ?, 0)", (keep,)).lastrowid
    db.execute("INSERT INTO device_source_settings (device_id, source_id,"
               " pane_desktop_site) VALUES ('desk', ?, 1)", (loser,))
    kept_t = db.execute(
        "INSERT INTO anki_search_templates (exam_context_id, question_source_id,"
        " template) VALUES (?, ?, 'tag:{qid}')", (ex["a"], keep)).lastrowid
    db.execute("INSERT INTO anki_search_templates (exam_context_id,"
               " question_source_id, template) VALUES (?, ?, 'tag:{qid}')",
               (ex["a"], loser))
    # A loser's row that does NOT collide must still move, not vanish.
    moved = db.execute(
        "INSERT INTO device_source_settings (device_id, source_id)"
        " VALUES ('phone', ?)", (loser,)).lastrowid
    db.conn.commit()

    _migrate(db)

    rows = db.fetchall("SELECT id, pane_desktop_site FROM device_source_settings"
                       " WHERE device_id = 'desk'")
    assert [(r["id"], r["pane_desktop_site"]) for r in rows] == [(mine, 0)]
    assert [r["id"] for r in db.fetchall(
        "SELECT id FROM anki_search_templates WHERE template = 'tag:{qid}'")] \
        == [kept_t]
    assert db.fetchone("SELECT source_id FROM device_source_settings"
                       " WHERE id = ?", (moved,))["source_id"] == keep


def test_it_is_stamped_and_a_rerun_changes_nothing(profile):
    db, ids, _ = profile
    _migrate(db)
    assert db.fetchone("SELECT 1 FROM schema_migrations WHERE version = 40")
    snap = lambda: ([tuple(r) for r in db.conn.execute(
        "SELECT * FROM question_sources ORDER BY id")],
        [tuple(r) for r in db.conn.execute(
            "SELECT * FROM question_source_exams ORDER BY 1, 2")])
    before = snap()
    m040_shared_question_banks.upgrade(db.conn)
    db.conn.commit()
    assert snap() == before


def test_the_reads_go_through_the_junction_after_the_migration(profile):
    db, ids, ex = profile
    _migrate(db)
    on_c = [s.id for s in db.get_question_sources(exam_context_id=ex["c"])]
    assert on_c == [ids["uw_a"]], "only the bank that was on every exam"
    by_name = [s.id for s in db.get_question_sources(exam_context="Shelf")]
    assert by_name == on_c
