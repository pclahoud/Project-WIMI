"""#1117 Wave 3: *From the assistant, to review*, in the store.

* ``get_entries_paginated(assistant_review=True)`` lists only the entries an
  assistant made that the student has not gone through, **in the order it
  made them** (session by session, then entry order), whatever ``sort_by``
  says; ``False`` lists none of them.
* ``count_assistant_review_entries`` counts them, per exam or on all, and
  names the first in that same order, so the entry browser's "Go through
  them" opens the one its list starts with.
* ``get_entry_statistics`` carries ``to_review``, the entry browser
  header's count.
* A mark carries its proposal's ``op``, so the entry form can say that Undo
  of an ``entry.create`` removes the whole entry.
* The student's Save (``finish_assistant_review``) takes an entry off the
  list; an autosave (an ordinary update) does not.
"""
from __future__ import annotations

from datetime import date

import pytest

from database import UserDatabase, proposal_ops

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()
    yield


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    return seed(db)


def _made(db, session_id, qid, subject_id):
    return db.create_question_entry(
        review_session_id=session_id, question_id=qid, user_answer="A",
        correct_answer="B", reflection="r", explanation="e",
        primary_subject_ids=[subject_id], assistant_review=True)


def test_the_filter_lists_only_the_assistants_entries_in_the_order_made(db, s):
    later = db.create_review_session(
        exam_context_id=s["exam"].id, total_questions=10, total_incorrect=3,
        session_name="Block 2", date_encountered=date(2026, 11, 5))
    mine = db.create_question_entry(
        review_session_id=s["session"].id, question_id="MINE", user_answer="A",
        correct_answer="B", reflection="r", explanation="e",
        primary_subject_ids=[s["htn"].id])
    # Made out of order on purpose: the later session's first.
    b1 = _made(db, later.id, "B1", s["htn"].id)
    a1 = _made(db, s["session"].id, "A1", s["htn"].id)
    a2 = _made(db, s["session"].id, "A2", s["htn"].id)
    for sort_by in ("date_desc", "difficulty_asc", "time_desc"):
        listed, total = db.get_entries_paginated(
            exam_context_id=s["exam"].id, assistant_review=True, sort_by=sort_by)
        assert [e.id for e in listed] == [a1.id, a2.id, b1.id], sort_by
        assert total == 3
    others, total = db.get_entries_paginated(
        exam_context_id=s["exam"].id, assistant_review=False)
    assert [e.id for e in others] == [mine.id] and total == 1
    everything, total = db.get_entries_paginated(exam_context_id=s["exam"].id)
    assert total == 4


def test_the_count_names_the_first_in_the_same_order(db, s):
    assert db.count_assistant_review_entries(s["exam"].id) == {"count": 0, "first": None}
    later = db.create_review_session(
        exam_context_id=s["exam"].id, total_questions=10, total_incorrect=3,
        session_name="Block 2", date_encountered=date(2026, 11, 5))
    _made(db, later.id, "B1", s["htn"].id)
    a1 = _made(db, s["session"].id, "A1", s["htn"].id)
    found = db.count_assistant_review_entries(s["exam"].id)
    assert found == {"count": 2, "first": {"entry_id": a1.id,
                                           "review_session_id": s["session"].id}}
    assert db.count_assistant_review_entries(None)["count"] == 2
    other = db.fetchone("SELECT id FROM exam_contexts WHERE exam_name = 'Step 2'")["id"]
    assert db.count_assistant_review_entries(other) == {"count": 0, "first": None}


def test_the_students_save_takes_it_off_the_list_and_an_autosave_does_not(db, s):
    entry = _made(db, s["session"].id, "A1", s["htn"].id)
    assert db.get_entry_statistics(s["exam"].id)["to_review"] == 1
    # An autosave is an ordinary update: still to review, still a draft.
    db.update_question_entry(entry.id, reflection="My own words.")
    after = db.get_question_entry(entry.id)
    assert after.assistant_review is True and after.is_draft is True
    assert db.get_entry_statistics(s["exam"].id)["to_review"] == 1
    db.finish_assistant_review(entry.id)
    done = db.get_question_entry(entry.id)
    assert done.assistant_review is False and done.is_draft is False
    assert db.get_entry_statistics(s["exam"].id)["to_review"] == 0
    assert db.count_assistant_review_entries(s["exam"].id)["count"] == 0


def test_a_mark_carries_its_operation(db, s):
    filed = db.create_proposal("entry.create", {
        "review_session_id": s["session"].id, "user_answer": "A",
        "correct_answer": "B", "reflection": "I rushed.",
        "primary_subject_ids": [s["htn"].id]})
    db.apply_proposals([filed["proposal_id"]])
    entry_id = db.fetchone("SELECT id FROM question_entries")["id"]
    marks = db.get_assistant_marks("entry", [entry_id])
    assert marks and {m["op"] for m in marks} == {"entry.create"}
    update = db.create_proposal("entry.update", {"entry_id": entry_id,
                                                 "explanation": "Afterload."})
    db.apply_proposals([update["proposal_id"]])
    by_field = {m["field"]: m["op"] for m in db.get_assistant_marks("entry", [entry_id])}
    assert by_field["explanation"] == "entry.update"
    assert by_field["reflection"] == "entry.create"
