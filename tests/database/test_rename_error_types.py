"""Renaming an error type or a group (#1142, owner 2026-11-27).

The owner's three decisions, one block of tests each:

1. Types AND groups can be renamed. One row in the shared library (#888), so
   the new name shows on every exam and entry; the impact read says how many.
2. A renamed default stays renamed: a new exam is offered the renamed row,
   and the shipped name does not come back (m058's ``default_key``).
3. A name already taken in the same place is refused with a sentence and
   nothing changes. No merge.
"""
from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase
from database.exceptions import TagError

pytestmark = pytest.mark.database


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        master = MasterDatabase(data_dir=Path(tmp))
        user = master.create_user(username="rename_user", display_name="Rename",
                                  user_types=["student"])
        udb = UserDatabase(db_path=master.ensure_user_database(user.id),
                           user_id=user.id, username=user.username)
        yield udb
        udb.close()
        master.close()


def _exam(db, name):
    exam = db.create_exam_context(exam_name=name)
    db.seed_default_tags(name)
    return exam


def _entry(db, exam, tag_ids):
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=1,
        date_encountered=date.today())
    subject = db.create_subject_node(exam_context=exam.exam_name,
                                     name=f"Subject {session.id}", level_type="System")
    return db.create_question_entry(session.id, "a", "b",
                                    primary_subject_ids=[subject.id], tag_ids=tag_ids)


def _id(db, name, *, group=False):
    return db.fetchone("SELECT id FROM tags WHERE tag_name = ? AND IFNULL(is_group, 0) = ?",
                       (name, 1 if group else 0))["id"]


def _walk(nodes):
    for node in nodes:
        yield node
        yield from _walk(node["children"])


def _names(db, exam_name):
    return [n["name"] for n in _walk(db.get_tag_hierarchy(exam_name))]


# ---- 1. types and groups, everywhere ---------------------------------------

def test_a_type_renamed_shows_on_every_exam_and_keeps_its_entries(db):
    a, b = _exam(db, "Exam A"), _exam(db, "Exam B")
    careless = _id(db, "Careless Mistake")
    entry = _entry(db, a, [careless])

    renamed = db.rename_tag(careless, "Slip")

    assert renamed.tag_name == "Slip" and renamed.id == careless
    for exam in ("Exam A", "Exam B"):
        names = _names(db, exam)
        assert "Slip" in names and "Careless Mistake" not in names, names
    carried = {r["tag_id"] for r in db.fetchall(
        "SELECT tag_id FROM entry_tags WHERE question_entry_id = ?", (entry.id,))}
    assert carried == {careless}, "the entry must keep the same type, renamed"


def test_the_definition_survives_a_rename(db):
    _exam(db, "Exam A")
    gap = _id(db, "Knowledge Gap")
    before = db.get_tag(gap).description
    assert before, "sanity: the default carries a definition"
    assert db.rename_tag(gap, "Didn't know it").description == before


def test_a_group_can_be_renamed(db):
    _exam(db, "Exam A")
    group = _id(db, "Test Strategy", group=True)
    db.rename_tag(group, "Exam Technique")
    names = _names(db, "Exam A")
    assert "Exam Technique" in names and "Test Strategy" not in names


def test_spaces_are_tidied_and_the_same_name_changes_nothing(db):
    _exam(db, "Exam A")
    gap = _id(db, "Knowledge Gap")
    assert db.rename_tag(gap, "  Did   not  know ").tag_name == "Did not know"
    assert db.rename_tag(gap, "Did not know").tag_name == "Did not know"


def test_the_impact_counts_exams_and_entries(db):
    a, b = _exam(db, "Exam A"), _exam(db, "Exam B")
    _exam(db, "Exam C")
    careless = _id(db, "Careless Mistake")
    calc = _id(db, "Calculation Error")
    db.remove_tag_from_exam("Exam C", careless)
    _entry(db, a, [careless])
    _entry(db, b, [careless, calc])
    _entry(db, b, [calc])

    assert db.tag_rename_impact(careless) == {"exam_count": 2, "entry_count": 2}
    # A group counts the entries carrying ANY type in it, once each.
    group = _id(db, "Execution Errors", group=True)
    assert db.tag_rename_impact(group)["entry_count"] == 3


# ---- 2. a renamed default stays renamed -------------------------------------

def test_a_new_exam_gets_the_renamed_default_not_the_shipped_name(db):
    _exam(db, "Exam A")
    careless = _id(db, "Careless Mistake")
    group = _id(db, "Execution Errors", group=True)
    db.rename_tag(careless, "Slip")
    db.rename_tag(group, "Doing It")

    _exam(db, "Exam B")

    names = _names(db, "Exam B")
    assert "Slip" in names and "Doing It" in names, names
    assert "Careless Mistake" not in names and "Execution Errors" not in names, names
    assert db.fetchone("SELECT COUNT(*) AS n FROM tags WHERE tag_name = 'Careless Mistake'"
                       )["n"] == 0, "the shipped name was added again to the library"


def test_a_default_without_a_key_is_found_by_name_and_given_one(db):
    """A row from before m058 that m058 could not claim, by its shipped name."""
    _exam(db, "Exam A")
    gap = _id(db, "Knowledge Gap")
    db.execute("UPDATE tags SET default_key = NULL WHERE id = ?", (gap,))
    db.conn.commit()

    _exam(db, "Exam B")

    assert db.fetchone("SELECT default_key FROM tags WHERE id = ?",
                       (gap,))["default_key"] == "type:Knowledge Gap"
    assert _names(db, "Exam B").count("Knowledge Gap") == 1


# ---- 3. a clash is refused --------------------------------------------------

def test_a_name_taken_in_the_same_group_is_refused(db):
    _exam(db, "Exam A")
    careless = _id(db, "Careless Mistake")
    with pytest.raises(TagError, match='called "Calculation Error" already exists in this group'):
        db.rename_tag(careless, "Calculation Error")
    assert db.get_tag(careless).tag_name == "Careless Mistake"


def test_the_same_name_in_another_group_is_allowed(db):
    _exam(db, "Exam A")
    careless = _id(db, "Careless Mistake")  # Execution Errors
    assert db.rename_tag(careless, "Time Pressure").tag_name == "Time Pressure"


def test_a_group_name_taken_by_another_group_is_refused(db):
    _exam(db, "Exam A")
    group = _id(db, "Test Strategy", group=True)
    with pytest.raises(TagError, match='A group called "Knowledge Issues" already exists'):
        db.rename_tag(group, "Knowledge Issues")


@pytest.mark.parametrize("name, says", [
    ("   ", "Give the error type a name"),
    ("x" * 61, "at most 60"),
])
def test_a_blank_or_long_name_is_refused(db, name, says):
    _exam(db, "Exam A")
    gap = _id(db, "Knowledge Gap")
    with pytest.raises(TagError, match=says):
        db.rename_tag(gap, name)
    assert db.get_tag(gap).tag_name == "Knowledge Gap"


def test_an_unknown_type_is_a_sentence(db):
    with pytest.raises(TagError, match="not found"):
        db.rename_tag(999_999, "Anything")
    with pytest.raises(TagError, match="not found"):
        db.tag_rename_impact(999_999)
