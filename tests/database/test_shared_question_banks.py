"""One question bank listed on many exams (#989).

A bank is one ``question_sources`` row; the exams it is listed on are its
``question_source_exams`` rows, keyed by exam id. These cover the domain's
reads and writes; the migration is m040's own test.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase
from database.exceptions import ValidationError


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        master = MasterDatabase(data_dir=Path(tmp))
        user = master.create_user(username="bank_user", display_name="Bank User",
                                  user_types=["student"])
        database = UserDatabase(db_path=master.ensure_user_database(user.id),
                                user_id=user.id, username=user.username)
        yield database
        database.close()
        master.close()


@pytest.fixture
def exams(db):
    return [db.create_exam_context(exam_name=n).id for n in ("Step 1", "Step 2", "Shelf")]


def _ids(sources):
    return [s.id for s in sources]


def test_create_lists_the_bank_on_its_exams(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0], exams[1]])
    assert bank.exam_ids == [exams[0], exams[1]]
    assert _ids(db.get_question_sources(exam_context_id=exams[0])) == [bank.id]
    assert _ids(db.get_question_sources(exam_context_id=exams[2])) == []


def test_the_legacy_name_argument_resolves_to_the_exam(db, exams):
    bank = db.create_question_source("Kaplan", exam_context="Step 2")
    assert bank.exam_ids == [exams[1]]
    assert _ids(db.get_question_sources(exam_context="Step 2")) == [bank.id]
    stored = db.fetchone("SELECT exam_context FROM question_sources WHERE id = ?",
                         (bank.id,))["exam_context"]
    assert stored is None, "the name is not stored: nothing reads it any more"


def test_a_name_no_exam_holds_lists_the_bank_nowhere(db, exams):
    bank = db.create_question_source("Orphan", exam_context="No such exam")
    assert bank.exam_ids == []
    assert db.get_question_sources(exam_context="No such exam") == []


def test_every_bank_without_a_filter_carries_its_exams(db, exams):
    a = db.create_question_source("A", exam_ids=[exams[2], exams[0]])
    b = db.create_question_source("B")
    got = {s.id: s.exam_ids for s in db.get_question_sources()}
    assert got == {a.id: sorted([exams[0], exams[2]]), b.id: []}


def test_set_replaces_the_list_and_may_empty_it(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0]])
    assert db.set_question_source_exams(bank.id, [exams[1], exams[2]]) \
        == [exams[1], exams[2]]
    assert db.set_question_source_exams(bank.id, []) == []
    assert db.get_question_source(bank.id) is not None, "a bank on no exam stays"


def test_add_links_once_and_never_copies(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0]])
    before = db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"]
    assert db.add_question_source_to_exam(bank.id, exams[1]) == [exams[0], exams[1]]
    assert db.add_question_source_to_exam(bank.id, exams[1]) == [exams[0], exams[1]]
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"] == before


@pytest.mark.parametrize("bad", [[999], ["1"], [True], "1"])
def test_an_exam_that_is_not_this_profiles_is_refused(db, exams, bad):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0]])
    with pytest.raises(ValidationError):
        db.set_question_source_exams(bank.id, bad)
    assert db.get_question_source(bank.id).exam_ids == [exams[0]], \
        "a refused save changes nothing"


def test_another_profiles_exam_and_bank_are_refused(db, exams):
    theirs = db.execute("INSERT INTO exam_contexts (user_id, exam_name)"
                        " VALUES (?, 'Not mine')", (db.user_id + 1,)).lastrowid
    bank = db.create_question_source("UWorld")
    with pytest.raises(ValidationError):
        db.add_question_source_to_exam(bank.id, theirs)
    foreign = db.execute("INSERT INTO question_sources (user_id, source_name)"
                         " VALUES (?, 'Theirs')", (db.user_id + 1,)).lastrowid
    with pytest.raises(ValidationError):
        db.add_question_source_to_exam(foreign, exams[0])
    with pytest.raises(ValidationError):
        db.set_question_source_exams(foreign, [exams[0]])
    with pytest.raises(ValidationError):
        db.create_question_source("Bad", exam_ids=[theirs])


def test_source_is_on_exam(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0]])
    assert db.source_is_on_exam(bank.id, exams[0])
    assert not db.source_is_on_exam(bank.id, exams[1])


def test_remove_takes_off_one_exam_and_keeps_the_others(db, exams):
    """#989 (owner 2026-11-12): session setup's *Remove from this exam*."""
    bank = db.create_question_source("UWorld", exam_ids=exams)
    assert db.remove_question_source_from_exam(bank.id, exams[1]) == [exams[0], exams[2]]
    assert db.get_question_source(bank.id) is not None, "the bank stays"
    assert _ids(db.get_question_sources(exam_context_id=exams[1])) == []
    assert _ids(db.get_question_sources(exam_context_id=exams[0])) == [bank.id]


def test_remove_from_the_last_exam_leaves_the_bank_on_none(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0]])
    session = db.create_review_session(exam_context_id=exams[0], total_questions=1,
                                       total_incorrect=1, question_source_id=bank.id)
    assert db.remove_question_source_from_exam(bank.id, exams[0]) == []
    assert db.get_question_source(bank.id).exam_ids == []
    assert db.fetchone("SELECT question_source_id FROM review_sessions WHERE id = ?",
                       (session.id,))["question_source_id"] == bank.id


def test_remove_refuses_another_profiles_bank_or_exam(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0]])
    theirs = db.execute("INSERT INTO exam_contexts (user_id, exam_name)"
                        " VALUES (?, 'Not mine')", (db.user_id + 1,)).lastrowid
    foreign = db.execute("INSERT INTO question_sources (user_id, source_name)"
                         " VALUES (?, 'Theirs')", (db.user_id + 1,)).lastrowid
    db.execute("INSERT INTO question_source_exams (question_source_id, exam_context_id)"
               " VALUES (?, ?)", (foreign, exams[0]))
    with pytest.raises(ValidationError):
        db.remove_question_source_from_exam(bank.id, theirs)
    with pytest.raises(ValidationError):
        db.remove_question_source_from_exam(foreign, exams[0])
    assert db.source_is_on_exam(foreign, exams[0]), "a refusal deletes nothing"
    assert db.get_question_source(bank.id).exam_ids == [exams[0]]


def test_a_rename_moves_nothing_and_a_delete_keeps_the_bank(db, exams):
    bank = db.create_question_source("UWorld", exam_ids=[exams[0], exams[1]])
    db.update_exam_context_settings(exams[0], exam_name="USMLE Step 1")
    assert db.get_question_source(bank.id).exam_ids == [exams[0], exams[1]]
    db.update_exam_context_settings(exams[0], is_active=False)
    db.hard_delete_exam_context(exams[0])
    assert db.get_question_source(bank.id).exam_ids == [exams[1]]
