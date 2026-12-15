"""#984 Waves 3 and 4 meet here: an entry proposed for a session the AI is
also proposing (decision 17).

Wave 4 built the entry half against a stand-in session operation while
Wave 3's real one was on a parallel branch, and each wave was green alone.
The two had picked different NAMES for the one operation, so with both on
master an entry naming a real session proposal was refused as "not a
proposed review session". Nothing but the combined tree could see it, so
this file uses only the real, registered operations: no stand-in.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.proposal_ops_content import REVIEW_SESSION_CREATE_OP

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def test_the_entry_side_names_an_operation_that_is_registered():
    op = proposal_ops.get(REVIEW_SESSION_CREATE_OP)
    assert op.target_kind == "review_session"
    assert not op.test_only


def test_an_entry_waits_for_a_real_session_proposal_and_lands_in_it(db):
    s = seed(db)
    session = db.create_proposal(REVIEW_SESSION_CREATE_OP, {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-02",
        "session_name": "Block 2"})
    entry = db.create_proposal("entry.create", {
        "session_proposal_id": session["proposal_id"], "user_answer": "A",
        "correct_answer": "B", "explanation": "Preload falls.",
        "reflection": "I rushed.", "primary_subject_ids": [s["chf"].id]},
        batch_id=session["batch_id"],
        depends_on_proposal_id=session["proposal_id"])
    outcome = db.accept_rest_of_batch(session["batch_id"])
    assert set(outcome["applied"]) == {session["proposal_id"], entry["proposal_id"]}
    made = db.fetchone("SELECT id FROM review_sessions WHERE session_name = 'Block 2'")
    rows = db.fetchall("SELECT review_session_id FROM question_entries")
    assert [r["review_session_id"] for r in rows] == [made["id"]]
