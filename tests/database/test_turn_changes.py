"""#1193 Wave 10: one turn's changes, field by field, and undoing them.

The plan's Wave 10 (owner's Q12, "Both"): at the end of a turn the panel
lists the turn's changes, each with what it changed field by field, before
and after (``before_json`` and the payload, read through each operation's
own ``describe``), with each change's own Undo and *Undo all of this turn*.
``ProposalsMixin.undo_assistant_turn`` is new and all or nothing:

* the field-level before and after for an entry, a subject and a plan;
* undo all undoes three changes in one go;
* with one of three changed since, it undoes none and names that one;
* a change with a dependent made later in the same turn is undone with it;
* a dependent from a later turn that was changed blocks it;
* nothing left to undo: no ``undoable`` ids, and the call is refused.

The panel's half (the slots, the reopen, the media sweep and the redraw
event) is ``tests/app/test_assistant_turn_changes.py``.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_change_fields import MAX_VALUE_CHARS, field_text
from database.proposal_ops_content import REVIEW_SESSION_CREATE_OP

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


def _status(db, pid):
    return db.fetchone("SELECT status FROM assistant_proposals WHERE id = ?", (pid,))["status"]


def _made(db, op, payload, **kw):
    filed = db.create_proposal(op, payload, **kw)
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied", out
    return filed["proposal_id"], out["result"]


def _change(turn, pid):
    return next(c for c in turn["changes"] if c["id"] == pid)


def _fields(change):
    return {f["label"]: (f["before"], f["after"]) for f in change["fields"]}


# -- before and after, field by field ----------------------------------------------

def test_an_entry_change_lists_each_changed_field_before_and_after(db, s):
    entry = db.create_question_entry(
        review_session_id=s["session"].id, user_answer="A", correct_answer="B",
        reflection="<p>I <b>rushed</b>.</p>", primary_subject_ids=[s["chf"].id])
    pid, _ = _made(db, "entry.update", {
        "entry_id": entry.id, "reflection": "I misread the stem.",
        "user_answer": "C", "primary_subject_ids": [s["htn"].id],
        "primary_parents": {str(s["htn"].id): s["cardio"].id}})
    change = _change(db.turn_changes([pid]), pid)
    fields = _fields(change)
    assert change["status"] == "applied" and change["status_text"] == "Made."
    assert change["new"] is False and change["can_undo"] is True
    assert fields["Your answer"] == ("A", "C")
    assert fields["Subjects"] == ("CHF", "HTN")
    # Rich text reaches the panel as plain words, never as markup.
    before, after = fields["Reflection"]
    assert "<" not in before and "rushed" in before
    assert after == "I misread the stem."
    # Nothing unchanged is listed: the correct answer stayed B.
    assert not any(k.startswith("Correct answer") for k in fields)
    # The card's "Will be saved as" line describes the outcome, not a field.
    assert not any("saved as" in k.lower() for k in fields)


def test_a_new_entry_lists_its_fields_with_nothing_before(db, s):
    pid, _ = _made(db, "entry.create", {
        "review_session_id": s["session"].id, "question_id": "Q7",
        "user_answer": "A", "correct_answer": "B", "explanation": "Preload falls.",
        "reflection": "I rushed.", "primary_subject_ids": [s["chf"].id],
        "tag_ids": [s["tag"].id]})
    change = _change(db.turn_changes([pid]), pid)
    assert change["new"] is True
    fields = _fields(change)
    assert fields["Question id"] == (None, "Q7")
    assert fields["Explanation"] == (None, "Preload falls.")
    assert all(before is None for before, _after in fields.values())


def test_a_subject_rename_lists_the_old_and_new_name(db, s):
    pid, _ = _made(db, "subject.rename", {"subject_id": s["chf"].id,
                                           "name": "Heart failure"})
    change = _change(db.turn_changes([pid]), pid)
    assert _fields(change) == {"Name": ("CHF", "Heart failure")}


def test_a_new_subject_lists_what_it_was_made_with(db, s):
    pid, _ = _made(db, "subject.create", {"name": "Aortic stenosis", "exam_context_id": s["exam"].id,
                                           "parent_id": s["cardio"].id})
    change = _change(db.turn_changes([pid]), pid)
    assert change["new"] is True
    assert any(after == "Aortic stenosis" for _b, after in _fields(change).values())


def test_a_plan_change_lists_the_old_and_new_values(db, s):
    day = (date.today() + timedelta(days=3)).isoformat()
    plan = db.create_planned_session(day, exam_context_id=s["exam"].id,
                                     title="Cardio block", planned_questions=20)
    planned_id = plan["id"] if isinstance(plan, dict) else plan
    pid, _ = _made(db, "plans.change_planned_session", {
        "planned_id": planned_id, "title": "Cardio and renal", "planned_questions": 40})
    fields = _fields(_change(db.turn_changes([pid]), pid))
    assert fields["Title"] == ("Cardio block", "Cardio and renal")
    assert fields["Questions"] == ("20", "40")


def test_a_removal_says_what_the_student_chose(db, s):
    archive = db.create_proposal("subject.archive", {"subject_id": s["chf"].id})
    db.reject_proposal(archive["proposal_id"], "I still use it")
    change = _change(db.turn_changes([archive["proposal_id"]]), archive["proposal_id"])
    assert change["asked_first"] is True
    assert change["status_text"] == "You chose to keep it, so nothing was removed."
    assert change["reject_note"] == "I still use it"
    assert change["can_undo"] is False


def test_a_value_is_plain_text_and_cut_when_long():
    assert field_text(["HTN", None, "CHF"]) == "HTN, CHF"
    assert field_text(True) == "Yes"
    assert field_text("<p>a &amp; b</p><p>c</p>", "rich") == "a & b c"
    long = field_text("x" * (MAX_VALUE_CHARS + 50))
    assert len(long) == MAX_VALUE_CHARS and long.endswith("…")


def test_unknown_ids_are_left_out(db, s):
    assert db.turn_changes([999999]) == {"changes": [], "undoable": []}
    assert db.turn_changes([]) == {"changes": [], "undoable": []}


# -- undo all of this turn ----------------------------------------------------------

def _three(db, s):
    first, _ = _made(db, "subject.rename", {"subject_id": s["chf"].id, "name": "Heart failure"})
    second, _ = _made(db, "subject.rename", {"subject_id": s["htn"].id, "name": "Hypertension"})
    third, _ = _made(db, "subject.rename", {"subject_id": s["renal"].id, "name": "Kidney"})
    return [first, second, third]


def _names(db, s):
    return [db.fetchone("SELECT name FROM subject_nodes WHERE id = ?", (s[k].id,))["name"]
            for k in ("chf", "htn", "renal")]


def test_undo_all_undoes_three_changes_in_one_go(db, s):
    ids = _three(db, s)
    assert db.turn_changes(ids)["undoable"] == ids
    out = db.undo_assistant_turn(ids)
    assert sorted(out["undone"]) == sorted(ids)
    assert out["message"] == "Undid 3 changes."
    assert _names(db, s) == ["CHF", "HTN", "Renal"]
    assert [_status(db, i) for i in ids] == ["undone"] * 3
    turn = db.turn_changes(ids)
    assert turn["undoable"] == [], "nothing is left: the button is not drawn"
    assert all(c["status_text"] == "Undone." and not c["can_undo"] for c in turn["changes"])
    with pytest.raises(ProposalError, match="Nothing from this turn is left to undo"):
        db.undo_assistant_turn(ids)


def test_with_one_of_three_changed_since_undo_all_undoes_none_and_names_it(db, s):
    ids = _three(db, s)
    db.rename_subject(s["htn"].id, "Essential hypertension")
    with pytest.raises(ProposalError) as exc:
        db.undo_assistant_turn(ids)
    message = str(exc.value)
    assert message.startswith("Nothing from this turn was undone: ")
    assert f"proposal {ids[1]}" in message and "changed after it was made" in message
    assert exc.value.proposal_ids == [ids[1]]
    # The newest (third) was undone inside the transaction first, then rolled back.
    assert _names(db, s) == ["Heart failure", "Essential hypertension", "Kidney"]
    assert [_status(db, i) for i in ids] == ["applied"] * 3


def test_a_dependent_made_later_in_the_same_turn_is_undone_with_it(db, s):
    session = db.create_proposal(REVIEW_SESSION_CREATE_OP, {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-02",
        "session_name": "Block 2"})
    entry = db.create_proposal("entry.create", {
        "session_proposal_id": session["proposal_id"], "user_answer": "A",
        "correct_answer": "B", "question_id": "Q1", "explanation": "E.",
        "reflection": "R.", "primary_subject_ids": [s["chf"].id]},
        batch_id=session["batch_id"], depends_on_proposal_id=session["proposal_id"])
    db.apply_direct(session["proposal_id"])
    db.apply_direct(entry["proposal_id"])
    ids = [session["proposal_id"], entry["proposal_id"]]
    out = db.undo_assistant_turn(ids)
    assert set(out["undone"]) == set(ids)
    assert db.fetchone("SELECT 1 FROM review_sessions WHERE session_name = 'Block 2'") is None


def test_a_dependent_from_a_later_turn_that_was_changed_blocks_it(db, s):
    session = db.create_proposal(REVIEW_SESSION_CREATE_OP, {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-02",
        "session_name": "Block 2"})
    db.apply_direct(session["proposal_id"])
    # A later turn: an entry on that session, which the student then edits.
    entry = db.create_proposal("entry.create", {
        "session_proposal_id": session["proposal_id"], "user_answer": "A",
        "correct_answer": "B", "question_id": "Q9", "explanation": "E.",
        "reflection": "R.", "primary_subject_ids": [s["chf"].id]},
        batch_id=session["batch_id"], depends_on_proposal_id=session["proposal_id"])
    made = db.apply_direct(entry["proposal_id"])
    db.update_question_entry(made["result"]["entry_id"], reflection="My own words.")
    with pytest.raises(ProposalError, match="depends on it, was changed") as exc:
        db.undo_assistant_turn([session["proposal_id"]])
    assert str(exc.value).startswith("Nothing from this turn was undone: ")
    assert _status(db, session["proposal_id"]) == "applied"
    assert _status(db, entry["proposal_id"]) == "applied"


def test_undone_and_pending_changes_are_left_out_of_undo_all(db, s):
    ids = _three(db, s)
    db.undo_assistant_proposal(ids[0])
    waiting = db.create_proposal("subject.archive", {"subject_id": s["chf"].id})
    turn = db.turn_changes(ids + [waiting["proposal_id"]])
    assert turn["undoable"] == ids[1:]
    out = db.undo_assistant_turn(ids + [waiting["proposal_id"]])
    assert sorted(out["undone"]) == sorted(ids[1:])
    assert _status(db, waiting["proposal_id"]) == "pending"


def test_marks_are_read_before_an_undo_deletes_them(db, s):
    ids = _three(db, s)
    marks = db.assistant_marks_of(ids)
    assert marks[ids[0]] == [{"target_kind": "subject", "target_id": s["chf"].id,
                              "field": marks[ids[0]][0]["field"]}]
    db.undo_assistant_turn(ids)
    assert db.assistant_marks_of(ids) == {i: [] for i in ids}
