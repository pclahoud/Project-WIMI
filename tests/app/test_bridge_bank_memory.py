"""#831 Wave 4: Settings -> Question Banks' "What WIMI remembers" slots.

Read a bank's memory, point a category at another subject, forget one, and
forget the results format; a refusal comes back as success=false with the
domain's sentence, and nothing is answered without a profile.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from database import UserDatabase

pytestmark = pytest.mark.unit

FORMAT = {"result_column": "Result", "category_columns": ["Subject"]}


@pytest.fixture
def s(tmp_path):
    db = UserDatabase(tmp_path / "b.db", 1, "pat")
    exam = db.create_exam_context(exam_name="Step 1", exam_description="",
                                  hierarchy_levels=["System"])
    cardio = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                    level_type="System")
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")
    bank = db.create_question_source("UWorld", exam_ids=[exam.id])
    db.set_bank_category_subjects(bank.id, exam.id,
                                  [{"category": ["Cardiovascular", "Heart"],
                                    "subject_id": cardio.id}])
    db.set_bank_result_format(bank.id, exam.id, FORMAT)
    yield {"db": db, "bridge": DatabaseBridge(user_db=db), "exam": exam,
           "cardio": cardio, "renal": renal, "bank": bank}
    db.close()


def _ok(text):
    payload = json.loads(text)
    assert payload["success"], payload
    return payload.get("data")


def test_get_bank_memory(s):
    data = _ok(s["bridge"].getBankMemory(s["bank"].id))
    assert data["source_name"] == "UWorld"
    (f,) = data["formats"]
    assert f["exam_name"] == "Step 1" and f["format"]["result_column"] == "Result"
    assert [e["exam_name"] for e in data["exams"]] == ["Step 1"]
    (m,) = data["mappings"]
    assert m["category_label"] == "Cardiovascular › Heart"
    assert m["subject_id"] == s["cardio"].id and m["exam_name"] == "Step 1"


def test_point_a_category_at_another_subject_by_its_label(s):
    _ok(s["bridge"].setBankCategorySubject(s["bank"].id, s["exam"].id,
                                           "cardiovascular › heart", s["renal"].id))
    (m,) = s["db"].get_bank_category_subjects(s["bank"].id)
    assert m["subject_id"] == s["renal"].id


def test_forget_a_category_and_the_format(s):
    assert _ok(s["bridge"].removeBankCategorySubject(
        s["bank"].id, s["exam"].id, "cardiovascular › heart"))["removed"] == 1
    assert s["db"].get_bank_category_subjects(s["bank"].id) == []
    assert _ok(s["bridge"].forgetBankResultFormat(
        s["bank"].id, s["exam"].id))["forgotten"] is True
    assert s["db"].get_bank_result_format(s["bank"].id, s["exam"].id) is None


def test_a_refusal_carries_the_sentence(s):
    other = s["db"].create_exam_context(exam_name="Step 2", exam_description="",
                                        hierarchy_levels=["System"])
    elsewhere = s["db"].create_subject_node(exam_context=other.exam_name, name="X",
                                            level_type="System")
    payload = json.loads(s["bridge"].setBankCategorySubject(
        s["bank"].id, s["exam"].id, "cardiovascular › heart", elsewhere.id))
    assert payload["success"] is False and "not a subject of Step 1" in payload["error"]
    payload = json.loads(s["bridge"].getBankMemory(9999))
    assert payload["success"] is False and "no question bank" in payload["error"]


def test_no_profile_answers_nothing():
    bridge = DatabaseBridge(user_db=None)
    for text in (bridge.getBankMemory(1), bridge.forgetBankResultFormat(1, 1),
                 bridge.setBankResultFormat(1, 1, "{}"), bridge.copyBankResultFormat(1, 1, 2),
                 bridge.getBankFormatImportOffer(1, 1),
                 bridge.setExamQuestionSources(1, "[]"),
                 bridge.setBankCategorySubject(1, 1, "x", 1),
                 bridge.removeBankCategorySubject(1, 1, "x")):
        assert json.loads(text)["success"] is False


def test_edit_copy_and_offer_the_format_per_exam(s):
    """#831, owner comment 14474: the format is per (bank, exam). Another
    exam may copy it -- the format only, never a category's subject -- and
    linking the bank to an exam with none offers the exams that have one."""
    other = s["db"].create_exam_context(exam_name="Step 2", exam_description="",
                                        hierarchy_levels=["System"])
    offer = _ok(s["bridge"].getBankFormatImportOffer(s["bank"].id, other.id))
    assert offer["offer"] is True
    assert [f["exam_name"] for f in offer["formats"]] == ["Step 1"]
    assert _ok(s["bridge"].getBankFormatImportOffer(s["bank"].id, s["exam"].id))["offer"] is False
    _ok(s["bridge"].copyBankResultFormat(s["bank"].id, s["exam"].id, other.id))
    assert s["db"].get_bank_result_format(s["bank"].id, other.id)["result_column"] == "Result"
    assert [m["exam_name"] for m in s["db"].get_bank_category_subjects(s["bank"].id)] == [
        "Step 1"]  # no mapping travelled with it
    _ok(s["bridge"].setBankResultFormat(s["bank"].id, other.id, json.dumps(
        {"result_column": "Status", "category_columns": ["System"]})))
    assert s["db"].get_bank_result_format(s["bank"].id, other.id)["result_column"] == "Status"
    assert s["db"].get_bank_result_format(s["bank"].id, s["exam"].id)["result_column"] == "Result"
    refused = json.loads(s["bridge"].copyBankResultFormat(s["bank"].id, s["exam"].id,
                                                           s["exam"].id))
    assert refused["success"] is False and "another exam" in refused["error"]


def test_the_wizard_and_edit_exam_save_the_banks(s):
    """#831 (owner 2026-11-20): a new exam's banks are saved right after it
    is made (setExamQuestionSources); Edit Exam sends them in saveExamEdit."""
    new = s["db"].create_exam_context(exam_name="Step 2", exam_description="",
                                      hierarchy_levels=["System"])
    data = _ok(s["bridge"].setExamQuestionSources(new.id, json.dumps([
        {"id": s["bank"].id, "copy_format_from": s["exam"].id},
        {"name": "Amboss", "url": "amboss.example"}])))
    assert data["source_ids"][0] == s["bank"].id and len(data["created"]) == 1
    assert s["db"].get_bank_result_format(s["bank"].id, new.id)["result_column"] == "Result"
    edited = _ok(s["bridge"].saveExamEdit(new.id, json.dumps({
        "settings": {"exam_name": "Step 2"}, "banks": [{"id": data["created"][0]}]})))
    assert edited["banks"]["source_ids"] == [data["created"][0]]
    assert s["db"].get_question_source(s["bank"].id) is not None
    refused = json.loads(s["bridge"].setExamQuestionSources(new.id, json.dumps([{"name": ""}])))
    assert refused["success"] is False and "needs a name" in refused["error"]
