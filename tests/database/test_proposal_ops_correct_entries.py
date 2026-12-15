"""#831 Wave 0: ``entry.create`` / ``entry.update`` carry ``is_correct``.

A boolean, labelled *Right or wrong* on the card; absent means a mistake. A
correct entry is never a draft once it has a subject, and an older (typed)
session is mistake-only, so a correct entry there is refused when filed, not
at Accept. A logged session's totals follow the proposals and their undo,
because they are counted when read.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()
    proposal_ops.register_builtin_ops()
    yield


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    out = seed(db)
    out["logged"] = db.create_review_session(
        exam_context_id=out["exam"].id, total_questions=None, total_incorrect=None,
        session_name="New block", totals_source="logged")
    return out


def _payload(s, session, **over):
    payload = {"review_session_id": session.id, "user_answer": "", "correct_answer": "",
               "primary_subject_ids": [s["chf"].id], "is_correct": True}
    payload.update(over)
    return payload


def _fields(filed):
    return {f["key"]: f["value"] for f in filed["preview"]["fields"]}


def _totals(db, session):
    got = db.get_review_session(session.id)
    return got.total_questions, got.total_incorrect


def test_a_correct_entry_files_shows_right_and_is_not_a_draft(db, s):
    filed = db.create_proposal("entry.create", _payload(s, s["logged"]))
    fields = _fields(filed)
    assert fields["is_correct"] == "Right"
    # #1117 decision 4: a draft for the student to go through, complete.
    assert fields["saved_as"] == "A draft for you to go through; it has everything an entry needs."
    assert {f["key"]: f["label"] for f in filed["preview"]["fields"]}[
        "is_correct"] == "Right or wrong"
    db.apply_proposals([filed["proposal_id"]])
    row = db.fetchone("SELECT id, is_correct, is_draft FROM question_entries")
    assert (row["is_correct"], row["is_draft"]) == (1, 1)
    db.finish_assistant_review(row["id"])
    row = db.fetchone("SELECT is_correct, is_draft FROM question_entries")
    assert (row["is_correct"], row["is_draft"]) == (1, 0)
    assert _totals(db, s["logged"]) == (1, 0)


def test_absent_means_a_mistake(db, s):
    payload = _payload(s, s["logged"], user_answer="A", correct_answer="B")
    del payload["is_correct"]
    filed = db.create_proposal("entry.create", payload)
    assert _fields(filed)["is_correct"] == "Wrong"
    db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT is_correct FROM question_entries")["is_correct"] == 0
    assert _totals(db, s["logged"]) == (1, 1)


@pytest.mark.parametrize("bad", ["yes", 1, None])
def test_is_correct_must_be_a_boolean(db, s, bad):
    with pytest.raises(ProposalError, match="Right or wrong"):
        db.create_proposal("entry.create", _payload(s, s["logged"], is_correct=bad))


def test_a_typed_session_refuses_a_correct_entry_when_filed(db, s):
    with pytest.raises(ProposalError, match="only the questions the student got wrong"):
        db.create_proposal("entry.create", _payload(s, s["session"]))
    assert db.fetchone("SELECT COUNT(*) AS n FROM assistant_proposals")["n"] == 0


def test_undoing_a_created_correct_entry_takes_it_off_the_totals(db, s):
    filed = db.create_proposal("entry.create", _payload(s, s["logged"]))
    db.apply_proposals([filed["proposal_id"]])
    assert _totals(db, s["logged"]) == (1, 0)
    db.undo_assistant_batch(filed["batch_id"])
    assert _totals(db, s["logged"]) == (0, 0)


def test_an_edit_flips_right_or_wrong_and_undoes(db, s):
    made = db.create_question_entry(review_session_id=s["logged"].id, user_answer="A",
                                    correct_answer="B", reflection="r", explanation="e",
                                    primary_subject_ids=[s["chf"].id])
    assert _totals(db, s["logged"]) == (1, 1)
    filed = db.create_proposal("entry.update", {"entry_id": made.id, "is_correct": True})
    fields = _fields(filed)
    assert (fields["now_is_correct"], fields["is_correct"]) == ("Wrong", "Right")
    db.apply_proposals([filed["proposal_id"]])
    assert db.get_question_entry(made.id).is_correct is True
    assert _totals(db, s["logged"]) == (1, 0)
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_question_entry(made.id).is_correct is False
    assert _totals(db, s["logged"]) == (1, 1)


def test_an_edit_making_a_typed_sessions_entry_correct_is_refused(db, s):
    made = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                    correct_answer="B", primary_subject_ids=[s["chf"].id])
    with pytest.raises(ProposalError, match="only the questions the student got wrong"):
        db.create_proposal("entry.update", {"entry_id": made.id, "is_correct": True})


def test_the_edit_goes_stale_when_right_or_wrong_changed_in_between(db, s):
    made = db.create_question_entry(review_session_id=s["logged"].id, user_answer="A",
                                    correct_answer="B", primary_subject_ids=[s["chf"].id])
    filed = db.create_proposal("entry.update", {"entry_id": made.id, "is_correct": True})
    db.update_question_entry(made.id, is_correct=True)
    with pytest.raises(ProposalError):
        db.apply_proposals([filed["proposal_id"]])


def test_a_logged_sessions_totals_cannot_be_proposed_but_its_name_can(db, s):
    db.create_question_entry(review_session_id=s["logged"].id, user_answer="A",
                             correct_answer="B", reflection="r", explanation="e",
                             primary_subject_ids=[s["chf"].id])
    with pytest.raises(ProposalError, match="an entry is deleted instead"):
        db.create_proposal("sessions.change_review_session",
                           {"session_id": s["logged"].id, "total_incorrect": 3})
    filed = db.create_proposal("sessions.change_review_session",
                               {"session_id": s["logged"].id, "session_name": "Block 9"})
    db.apply_proposals([filed["proposal_id"]])
    got = db.get_review_session(s["logged"].id)
    assert got.session_name == "Block 9"
    assert (got.total_questions, got.total_incorrect) == (1, 1)


# -- #1097: a correct entry against a session that is still a proposal -------

def _proposed_session(db, s):
    from database.proposal_ops_content import REVIEW_SESSION_CREATE_OP
    return db.create_proposal(REVIEW_SESSION_CREATE_OP, {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-22",
        "session_name": "Block 3"})


def _against_proposal(s, session, **over):
    payload = _payload(s, s["logged"], **over)
    del payload["review_session_id"]
    payload["session_proposal_id"] = session["proposal_id"]
    return payload


def test_a_correct_entry_against_a_pending_session_is_filed_and_accepted(db, s):
    """#1097: a proposed session is a logged one, so a correct entry against
    it is filed in the same batch, and accept-all applies the session first."""
    session = _proposed_session(db, s)
    entry = db.create_proposal("entry.create", _against_proposal(s, session),
                               batch_id=session["batch_id"],
                               depends_on_proposal_id=session["proposal_id"])
    assert _fields(entry)["is_correct"] == "Right"
    outcome = db.accept_rest_of_batch(session["batch_id"])
    assert set(outcome["applied"]) == {session["proposal_id"], entry["proposal_id"]}
    made = db.fetchone("SELECT id, totals_source FROM review_sessions"
                       " WHERE session_name = 'Block 3'")
    assert made["totals_source"] == "logged"
    row = db.fetchone("SELECT review_session_id, is_correct FROM question_entries")
    assert (row["review_session_id"], row["is_correct"]) == (made["id"], 1)
    assert _totals(db, db.get_review_session(made["id"])) == (1, 0)


def test_a_correct_entry_against_an_accepted_session_proposal_is_filed(db, s):
    session = _proposed_session(db, s)
    db.apply_proposals([session["proposal_id"]])
    entry = db.create_proposal("entry.create", _against_proposal(s, session))
    assert _fields(entry)["is_correct"] == "Right"


def test_a_correct_entry_against_a_rejected_session_asks_to_accept_it_first(db, s):
    """The kind cannot be read off a proposal that will make nothing; the
    refusal says so rather than claiming the session records only mistakes."""
    session = _proposed_session(db, s)
    db.reject_proposal(session["proposal_id"])
    with pytest.raises(ProposalError, match="accept the session first") as exc:
        db.create_proposal("entry.create", _against_proposal(s, session))
    assert "only the questions the student got wrong" not in str(exc.value)


def test_a_mistake_against_a_pending_session_is_still_filed(db, s):
    session = _proposed_session(db, s)
    entry = db.create_proposal("entry.create",
                               _against_proposal(s, session, is_correct=False),
                               batch_id=session["batch_id"],
                               depends_on_proposal_id=session["proposal_id"])
    assert _fields(entry)["is_correct"] == "Wrong"
