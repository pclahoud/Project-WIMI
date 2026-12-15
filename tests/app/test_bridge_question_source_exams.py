"""Bridge contract for shared question banks (#989).

``getQuestionSourcesForExam``, ``setQuestionSourceExams`` and
``addQuestionSourceToExam``, plus ``exam_ids`` on every source payload and the
name arity of ``getQuestionSources`` still working. The domain rules are in
``tests/database/test_shared_question_banks.py``.
"""
import json
import tempfile
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase


@pytest.fixture
def env():
    with tempfile.TemporaryDirectory() as tmp:
        master = MasterDatabase(data_dir=Path(tmp), error_logger=None)
        db = UserDatabase(db_path=Path(tmp) / "u.db", user_id=1, username="u")
        bridge = DatabaseBridge(master_db=master, user_db=db)
        a = db.create_exam_context(exam_name="Step 1").id
        b = db.create_exam_context(exam_name="Step 2").id
        yield bridge, db, a, b
        db.close()
        master.close()


def _ok(raw):
    payload = json.loads(raw)
    assert payload["success"], payload
    return payload.get("data")


def _err(raw):
    payload = json.loads(raw)
    assert payload["success"] is False, payload
    return payload["error"]


def test_create_takes_exam_ids_and_the_payload_carries_them(env):
    bridge, _, a, b = env
    data = _ok(bridge.createQuestionSource(json.dumps(
        {"source_name": "UWorld", "url": "https://uw.example", "exam_ids": [a, b]})))
    assert data["exam_ids"] == [a, b] and data["url"] == "https://uw.example"
    assert "exam_context" not in data


def test_create_with_a_legacy_exam_name_lists_that_exam(env):
    bridge, _, a, _ = env
    data = _ok(bridge.createQuestionSource(json.dumps(
        {"source_name": "Kaplan", "exam_context": "Step 1"})))
    assert data["exam_ids"] == [a]


def test_read_by_exam_id_and_by_name(env):
    bridge, db, a, b = env
    one = db.create_question_source("One", exam_ids=[a])
    both = db.create_question_source("Both", exam_ids=[a, b])
    on_b = _ok(bridge.getQuestionSourcesForExam(b))
    assert [s["id"] for s in on_b] == [both.id]
    assert on_b[0]["exam_ids"] == [a, b]
    by_name = _ok(bridge.getQuestionSources("Step 1"))
    assert sorted(s["id"] for s in by_name) == sorted([one.id, both.id])
    assert len(_ok(bridge.getQuestionSources(""))) == 2


def test_set_and_add(env):
    bridge, db, a, b = env
    bank = db.create_question_source("UWorld", exam_ids=[a])
    assert _ok(bridge.setQuestionSourceExams(bank.id, json.dumps([b]))) \
        == {"id": bank.id, "exam_ids": [b]}
    assert _ok(bridge.setQuestionSourceExams(bank.id, "[]"))["exam_ids"] == []
    assert _ok(bridge.addQuestionSourceToExam(bank.id, a))["exam_ids"] == [a]
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"] == 1


def test_a_refusal_is_success_false_with_a_sentence(env):
    bridge, db, a, _ = env
    bank = db.create_question_source("UWorld", exam_ids=[a])
    assert "not one of this profile's exams" in _err(
        bridge.setQuestionSourceExams(bank.id, json.dumps([9999])))
    assert "not one of this profile's banks" in _err(
        bridge.addQuestionSourceToExam(9999, a))
    assert _err(bridge.setQuestionSourceExams(bank.id, "not json"))


def test_remove_from_exam(env):
    bridge, db, a, b = env
    bank = db.create_question_source("UWorld", exam_ids=[a, b])
    assert _ok(bridge.removeQuestionSourceFromExam(bank.id, a)) \
        == {"id": bank.id, "exam_ids": [b]}
    assert db.get_question_source(bank.id) is not None
    assert "not one of this profile's banks" in _err(
        bridge.removeQuestionSourceFromExam(9999, b))
    assert "not one of this profile's exams" in _err(
        bridge.removeQuestionSourceFromExam(bank.id, 9999))


@pytest.mark.parametrize("slot,args", [
    ("removeQuestionSourceFromExam", (1, 1)),
    ("getQuestionSourcesForExam", (1,)),
    ("setQuestionSourceExams", (1, "[]")),
    ("addQuestionSourceToExam", (1, 1)),
])
def test_no_profile_is_refused(slot, args):
    with tempfile.TemporaryDirectory() as tmp:
        master = MasterDatabase(data_dir=Path(tmp), error_logger=None)
        bridge = DatabaseBridge(master_db=master, user_db=None)
        assert "No user database" in _err(getattr(bridge, slot)(*args))
        master.close()
