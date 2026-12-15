"""#831 Wave 4 (owner 2026-11-20): the exam wizard's and Edit Exam's bank list.

``set_exam_question_sources`` sets the banks on ONE exam, in order: library
banks by id, new ones by name and address, each optionally copying a
confirmed results format from another exam (the format only). A bank that
stays keeps its place (#991); a dropped one is taken off this exam only and
never deleted (#989). Edit Exam saves it inside ``save_exam_edit``'s one
transaction, so a refused bank saves nothing.
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.exceptions import ValidationError

pytestmark = pytest.mark.unit

FORMAT = {"result_column": "Result", "category_columns": ["Subject"]}


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "q.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    step1 = db.create_exam_context(exam_name="Step 1", exam_description="",
                                   hierarchy_levels=["System"])
    step2 = db.create_exam_context(exam_name="Step 2", exam_description="",
                                   hierarchy_levels=["System"])
    cardio = db.create_subject_node(exam_context="Step 1", name="Cardio", level_type="System")
    uworld = db.create_question_source("UWorld", exam_ids=[step1.id])
    amboss = db.create_question_source("Amboss", exam_ids=[step1.id])
    db.set_bank_result_format(uworld.id, step1.id, FORMAT)
    db.set_bank_category_subjects(uworld.id, step1.id,
                                  [{"category": "Cardiology", "subject_id": cardio.id}])
    return {"step1": step1, "step2": step2, "uworld": uworld, "amboss": amboss}


def test_banks_are_listed_in_order_and_a_format_copied_alone(db, s):
    result = db.set_exam_question_sources(s["step2"].id, [
        {"id": s["amboss"].id},
        {"id": s["uworld"].id, "copy_format_from": s["step1"].id},
        {"name": "  Kaplan  Qbank ", "url": "kaplan.example"},
    ])
    kaplan = result["created"][0]
    assert result["source_ids"] == [s["amboss"].id, s["uworld"].id, kaplan]
    assert db.get_question_source(kaplan).source_name == "Kaplan Qbank"
    assert db.get_question_source(kaplan).url == "https://kaplan.example"
    assert db.get_bank_result_format(s["uworld"].id, s["step2"].id)["result_column"] == "Result"
    assert db.get_bank_category_subjects(s["uworld"].id, s["step2"].id) == []
    assert result["formats_copied"] == [{"source_id": s["uworld"].id,
                                         "from_exam_id": s["step1"].id}]
    # Step 1 is untouched.
    assert db.get_exam_question_source_ids(s["step1"].id) == [s["uworld"].id, s["amboss"].id]


def test_the_saved_order_is_the_lists_and_a_dropped_bank_is_only_unlisted(db, s):
    """Round-2 review D: after a remove and re-add in one visit, the list
    shown is the order saved, so its first bank is the real default. (This
    test pinned the opposite -- a kept bank keeping its place -- until then.)"""
    db.set_exam_question_sources(s["step1"].id, [{"id": s["amboss"].id}])
    assert db.get_exam_question_source_ids(s["step1"].id) == [s["amboss"].id]
    assert db.get_question_source(s["uworld"].id) is not None  # never deleted
    db.set_exam_question_sources(s["step1"].id, [{"id": s["uworld"].id},
                                                 {"id": s["amboss"].id}])
    assert db.get_exam_question_source_ids(s["step1"].id) == [s["uworld"].id, s["amboss"].id]
    before = db.fetchall("SELECT question_source_id, link_order FROM question_source_exams"
                         " WHERE exam_context_id = ? ORDER BY link_order", (s["step1"].id,))
    db.set_exam_question_sources(s["step1"].id, [{"id": s["uworld"].id},
                                                 {"id": s["amboss"].id}])
    after = db.fetchall("SELECT question_source_id, link_order FROM question_source_exams"
                        " WHERE exam_context_id = ? ORDER BY link_order", (s["step1"].id,))
    assert [tuple(r) for r in before] == [tuple(r) for r in after]  # unchanged: untouched
    db.set_exam_question_sources(s["step1"].id, [])
    assert db.get_exam_question_source_ids(s["step1"].id) == []


@pytest.mark.parametrize("banks, match", [
    ([{"name": "   "}], "needs a name"),
    ([{"id": 9999}], "no question bank"),
    ([{"id": "x"}], "must be an id"),
    ([{"name": "B" * 101}], "longer than 100"),
])
def test_refusals(db, s, banks, match):
    with pytest.raises(ValidationError, match=match):
        db.set_exam_question_sources(s["step2"].id, banks)


def test_edit_exam_saves_the_banks_in_its_one_transaction(db, s):
    result = db.save_exam_edit(s["step2"].id, {"exam_name": "Step 2"}, banks=[
        {"id": s["uworld"].id, "copy_format_from": s["step1"].id}])
    assert result["banks"]["source_ids"] == [s["uworld"].id]
    assert db.get_bank_result_format(s["uworld"].id, s["step2"].id) is not None
    with pytest.raises(ValidationError, match="Nothing was saved. The exam's question banks"):
        db.save_exam_edit(s["step2"].id, {"exam_name": "Renamed"}, banks=[
            {"id": s["amboss"].id}, {"id": s["uworld"].id, "copy_format_from": s["step2"].id}])
    assert db.get_exam_context_config(s["step2"].id).exam_name == "Step 2"
    assert db.get_exam_question_source_ids(s["step2"].id) == [s["uworld"].id]


def test_none_leaves_the_banks_alone(db, s):
    db.save_exam_edit(s["step1"].id, {"exam_name": "Step 1"})
    assert db.get_exam_question_source_ids(s["step1"].id) == [s["uworld"].id, s["amboss"].id]



def test_a_copy_whose_source_is_gone_is_skipped_and_the_banks_still_listed(db, s):
    """Round-2 review E: the format was forgotten between the offer and the
    save; the banks are listed and the skipped copy is reported."""
    db.forget_bank_result_format(s["uworld"].id, s["step1"].id)
    result = db.set_exam_question_sources(s["step2"].id, [
        {"id": s["uworld"].id, "copy_format_from": s["step1"].id},
        {"id": s["amboss"].id}])
    assert result["source_ids"] == [s["uworld"].id, s["amboss"].id]
    assert result["formats_copied"] == []
    assert result["formats_skipped"] == [{"source_id": s["uworld"].id,
                                          "from_exam_id": s["step1"].id}]
