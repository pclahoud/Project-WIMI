"""#1117 Wave 3: the bridge half of *From the assistant, to review*.

``getEntriesPaginated`` passes ``assistant_review`` through, and
``getAssistantReviewCount`` is what the dashboard's link and the entry
browser's "Go through them in the entry form" read. ``finishAssistantReview``
is the entry form's Save.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from database import UserDatabase, proposal_ops

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    proposal_ops.register_builtin_ops()
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _data(text):
    reply = json.loads(text)
    assert reply["success"] is True, reply
    return reply.get("data")


def test_the_filter_and_the_count_reach_the_store(db):
    s = seed(db)
    bridge = DatabaseBridge(user_db=db)
    made = db.create_question_entry(
        review_session_id=s["session"].id, question_id="AI", user_answer="A",
        correct_answer="B", reflection="r", explanation="e",
        primary_subject_ids=[s["htn"].id], assistant_review=True)
    db.create_question_entry(
        review_session_id=s["session"].id, question_id="MINE", user_answer="A",
        correct_answer="B", reflection="r", explanation="e",
        primary_subject_ids=[s["htn"].id])
    page = _data(bridge.getEntriesPaginated(json.dumps(
        {"exam_context_id": s["exam"].id, "assistant_review": True})))
    assert [e["id"] for e in page["entries"]] == [made.id]
    assert page["entries"][0]["assistant_review"] is True
    count = _data(bridge.getAssistantReviewCount(json.dumps(
        {"exam_context_id": s["exam"].id})))
    assert count == {"count": 1, "first": {"entry_id": made.id,
                                           "review_session_id": s["session"].id}}
    assert _data(bridge.getAssistantReviewCount(json.dumps({})))["count"] == 1
    done = _data(bridge.finishAssistantReview(made.id))
    assert done["assistant_review"] is False
    assert _data(bridge.getAssistantReviewCount("{}"))["count"] == 0


def test_with_no_profile_the_count_is_refused(tmp_path):
    bridge = DatabaseBridge(user_db=None)
    reply = json.loads(bridge.getAssistantReviewCount("{}"))
    assert reply["success"] is False


def test_clear_marks_can_take_the_whole_object_mark_with_a_field(db):
    """#1117 Wave 4: ``include_whole`` reaches the store, and without it a
    field clear leaves a subject's whole-object mark (the tree editor's
    rename after an assistant made the subject)."""
    s = seed(db)
    bridge = DatabaseBridge(user_db=db)
    made = db.create_proposal("subject.create", {"exam_context_id": s["exam"].id,
                                                 "name": "Afterload", "parent_id": s["chf"].id})
    db.apply_proposals([made["proposal_id"]])
    node = db.fetchone("SELECT id FROM subject_nodes WHERE name = 'Afterload'")["id"]

    def clear(**extra):
        return _data(bridge.clearAssistantMarks(json.dumps(
            dict({"target_kind": "subject", "target_id": node, "field": "name"}, **extra))))

    assert clear() == {"cleared": 0}
    assert clear(include_whole=True) == {"cleared": 1}
    marks = _data(bridge.getAssistantMarks(json.dumps(
        {"target_kind": "subject", "target_ids": [node]})))
    assert marks == {"marks": []}
