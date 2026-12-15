"""#984 Wave 4: entry proposals (design items 2, 7, 8, 9).

Filing writes nothing; accepting goes through create_question_entry /
update_question_entry; a multi-parent subject never ends NULL; is_draft is
never taken; an unlisted error type is refused; an entry waits for (and
fails with) the session proposal it depends on; an edit turns stale when
the field it replaces changed in between.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops_content import (
    REVIEW_SESSION_CREATE_OP, STUDENT_WORDS_LABEL, register_all, unregister_all,
)

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()
    proposal_ops.register_builtin_ops()  # Wave 3's real session operation
    yield


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    return seed(db)


def _entry_payload(s, **over):
    payload = {"review_session_id": s["session"].id, "user_answer": "A",
               "correct_answer": "B", "question_id": "Q1",
               "explanation": "Preload falls.", "reflection": "I rushed.",
               "primary_subject_ids": [s["htn"].id], "tag_ids": [s["tag"].id]}
    payload.update(over)
    return payload


def _entries(db):
    return db.fetchall("SELECT * FROM question_entries")


def _context(db, entry_id, subject_id):
    return db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings WHERE"
                       " question_entry_id = ? AND subject_node_id = ?",
                       (entry_id, subject_id))["primary_parent_id"]


def test_filing_writes_no_entry_and_accepting_writes_one(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    assert _entries(db) == []
    db.apply_proposals([filed["proposal_id"]])
    rows = _entries(db)
    assert len(rows) == 1 and rows[0]["question_id"] == "Q1"
    # #1117 decision 4: complete, and still a draft until the student goes
    # through it; their own Save then makes it a finished entry.
    assert (rows[0]["is_draft"], rows[0]["assistant_review"]) == (1, 1)
    db.finish_assistant_review(rows[0]["id"])
    assert _entries(db)[0]["is_draft"] == 0


def test_a_multi_parent_subject_gets_its_canonical_parent(db, s):
    """Mutation check: drop the canonical-parent default in
    apply_primary_parents and this reads NULL."""
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = _entries(db)[0]["id"]
    canonical = db.get_edges_for_child(s["htn"].id)[0]["parent_id"]
    assert _context(db, entry_id, s["htn"].id) == canonical is not None


def test_a_chosen_parent_is_kept_and_a_single_parent_stays_null(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(
        s, primary_subject_ids=[s["htn"].id, s["chf"].id],
        primary_parents={str(s["htn"].id): s["renal"].id}))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = _entries(db)[0]["id"]
    assert _context(db, entry_id, s["htn"].id) == s["renal"].id
    assert _context(db, entry_id, s["chf"].id) is None


def test_a_parent_the_subject_is_not_under_is_refused(db, s):
    with pytest.raises(ProposalError, match="not filed under"):
        db.create_proposal("entry.create", _entry_payload(
            s, primary_parents={str(s["htn"].id): s["chf"].id}))


def test_is_draft_is_never_taken(db, s):
    """Mutation check: let validate pass is_draft through and this files."""
    with pytest.raises(ProposalError, match="works out whether an entry is a draft"):
        db.create_proposal("entry.create", _entry_payload(s, is_draft=False))
    with pytest.raises(ProposalError, match="works out whether an entry is a draft"):
        db.create_proposal("entry.update", {"entry_id": 1, "is_draft": True})


def test_the_card_shows_the_derived_draft_state(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s, reflection=None))
    saved_as = {f["key"]: f["value"] for f in filed["preview"]["fields"]}["saved_as"]
    assert saved_as.startswith("A draft") and "reflection" in saved_as
    db.apply_proposals([filed["proposal_id"]])
    assert _entries(db)[0]["is_draft"] == 1


def test_an_unlisted_error_type_is_refused(db, s):
    with pytest.raises(ProposalError, match="not on Step 1's list"):
        db.create_proposal("entry.create", _entry_payload(s, tag_ids=[s["unlisted"].id]))


def test_there_is_no_default_session(db, s):
    payload = _entry_payload(s)
    del payload["review_session_id"]
    with pytest.raises(ProposalError, match="There is no default session"):
        db.create_proposal("entry.create", payload)


def test_the_card_shows_the_session_first(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    assert filed["preview"]["fields"][0]["key"] == "session"
    assert "Block 1" in filed["preview"]["fields"][0]["value"]


def test_an_outside_clients_words_are_labelled(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s, words="unverified"))
    labels = {f["key"]: f["label"] for f in filed["preview"]["fields"]}
    assert STUDENT_WORDS_LABEL in labels["explanation"]
    assert STUDENT_WORDS_LABEL in labels["reflection"]
    checked = db.create_proposal("entry.create", _entry_payload(s, words="checked"))
    labels = {f["key"]: f["label"] for f in checked["preview"]["fields"]}
    assert STUDENT_WORDS_LABEL not in labels["explanation"]


def _session_then_entry(db, s):
    session = db.create_proposal(REVIEW_SESSION_CREATE_OP, {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-02",
        "session_name": "Block 2"})
    payload = _entry_payload(s)
    del payload["review_session_id"]
    payload["session_proposal_id"] = session["proposal_id"]
    entry = db.create_proposal("entry.create", payload, batch_id=session["batch_id"],
                               depends_on_proposal_id=session["proposal_id"])
    return session, entry


def test_an_entry_whose_session_was_rejected_fails_and_writes_nothing(db, s):
    session, entry = _session_then_entry(db, s)
    db.reject_proposal(session["proposal_id"])
    row = db.fetchone("SELECT status, error FROM assistant_proposals WHERE id = ?",
                      (entry["proposal_id"],))
    assert row["status"] == "failed" and "was rejected" in row["error"]
    assert _entries(db) == []


def test_accept_the_rest_applies_the_session_before_its_entries(db, s):
    session, entry = _session_then_entry(db, s)
    outcome = db.accept_rest_of_batch(session["batch_id"])
    assert set(outcome["applied"]) == {session["proposal_id"], entry["proposal_id"]}
    made = db.fetchone("SELECT id FROM review_sessions WHERE session_name = 'Block 2'")
    assert _entries(db)[0]["review_session_id"] == made["id"]


def test_an_entry_cannot_be_accepted_before_its_session(db, s):
    _session, entry = _session_then_entry(db, s)
    with pytest.raises(ProposalError, match="first"):
        db.apply_proposals([entry["proposal_id"]])


def test_an_edit_shows_before_and_after_and_goes_stale(db, s):
    made = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                    correct_answer="B", explanation="<p>Old</p>",
                                    reflection="Mine", primary_subject_ids=[s["chf"].id])
    filed = db.create_proposal("entry.update", {"entry_id": made.id,
                                                "explanation": "<p>New</p>"})
    fields = {f["key"]: f for f in filed["preview"]["fields"]}
    assert fields["now_explanation"]["value"] == "<p>Old</p>"
    assert fields["now_explanation"]["kind"] == "rich"
    assert fields["explanation"]["value"] == "<p>New</p>"
    assert fields["explanation"]["kind"] == "rich"
    db.update_question_entry(made.id, explanation="<p>Student edit</p>")
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]])
    assert db.get_question_entry(made.id).explanation == "<p>Student edit</p>"


def test_an_edit_applies_and_undoes(db, s):
    made = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                    correct_answer="B", explanation="Old",
                                    explanation_json='{"ops":[]}', reflection="Mine",
                                    primary_subject_ids=[s["chf"].id])
    filed = db.create_proposal("entry.update", {"entry_id": made.id, "explanation": "New",
                                                "primary_subject_ids": [s["htn"].id]})
    db.apply_proposals([filed["proposal_id"]])
    after = db.get_question_entry(made.id)
    assert after.explanation == "New" and after.explanation_json is None
    assert _context(db, made.id, s["htn"].id) is not None  # multi-parent, never NULL
    db.undo_assistant_batch(filed["batch_id"])
    back = db.get_question_entry(made.id)
    assert back.explanation == "Old" and back.explanation_json == '{"ops":[]}'
    assert [m["subject_node_id"] for m in db.fetchall(
        "SELECT subject_node_id FROM entry_subject_mappings WHERE question_entry_id = ?",
        (made.id,))] == [s["chf"].id]


def test_undoing_a_created_entry_deletes_it_unless_edited_since(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = _entries(db)[0]["id"]
    db.add_entry_note(entry_id, content_html="Mine, added after")
    with pytest.raises(ProposalError, match="changed again after it was accepted"):
        db.undo_assistant_batch(filed["batch_id"])
    assert len(_entries(db)) == 1

    second = db.create_proposal("entry.create", _entry_payload(s, question_id="Q2"))
    db.apply_proposals([second["proposal_id"]])
    outcome = db.undo_assistant_batch(second["batch_id"])
    assert outcome["undone"] == [second["proposal_id"]]
    assert [r["question_id"] for r in _entries(db)] == ["Q1"]


def test_an_entry_in_another_exams_subject_is_refused(db, s):
    exam2 = db.fetchone("SELECT exam_name FROM exam_contexts WHERE exam_name = 'Step 2'")
    sub = db.create_subject_node(exam_context=exam2["exam_name"], name="X", level_type="System")
    with pytest.raises(ProposalError, match="belongs to another exam"):
        db.create_proposal("entry.create", _entry_payload(s, primary_subject_ids=[sub.id]))


def test_a_type_the_exam_stopped_listing_may_stay_on_the_entry(db, s):
    """#888: the list decides only what can be ADDED. An entry keeps a type
    its exam no longer lists, so a proposal that keeps it while adding a
    listed one is allowed; adding an unlisted one is still refused."""
    from database.proposal_ops_entries import listed_tags
    listed = sorted(listed_tags(db, "Step 1"))
    kept, added = s["tag"].id, next(t for t in listed if t != s["tag"].id)
    made = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                    correct_answer="B", primary_subject_ids=[s["chf"].id],
                                    tag_ids=[kept])
    db.remove_tag_from_exam("Step 1", kept)
    assert kept not in listed_tags(db, "Step 1")
    filed = db.create_proposal("entry.update", {"entry_id": made.id,
                                                "tag_ids": [kept, added]})
    db.apply_proposals([filed["proposal_id"]])
    assert sorted(r["tag_id"] for r in db.fetchall(
        "SELECT tag_id FROM entry_tags WHERE question_entry_id = ?", (made.id,))) == \
        sorted([kept, added])
    with pytest.raises(ProposalError, match="not on Step 1's list"):
        db.create_proposal("entry.update", {"entry_id": made.id,
                                            "tag_ids": [kept, s["unlisted"].id]})
