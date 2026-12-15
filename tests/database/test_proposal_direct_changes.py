"""#1117 Wave 1: the store under "the assistant changes things directly".

What is pinned here, each a test a mutation turns red:

* **Every operation chooses ``asks_first``** (decision 6: a removal asks
  first), and the table below is the whole registry, so a new operation
  that does not appear in it fails.
* **Every operation says what it touched** (``marks``), and one that does
  not is refused at registration, like one with no ``inverse``.
* **An assistant's entry is a draft until the student goes through it**
  (decision 4, m057's ``assistant_review``), whatever it contains, and goals
  (#12) do not count it until then.
* **Applying writes marks in the same transaction**, and undo removes them.
* **apply_direct** applies one change at once, refuses a removal (it stays
  pending), and reports stale and failed without raising.
* **undo_assistant_proposal** undoes one change and what depends on it, all
  or nothing.
"""
from __future__ import annotations

from datetime import date

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops import Op
from database.proposal_ops_content import REVIEW_SESSION_CREATE_OP
from database.proposal_test_ops import register_test_ops, unregister_test_ops

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit

#: Every operation a student can be sent, and whether it asks first.
#: ``"payload"`` means it depends on what the change does (a callable).
#: A NEW OPERATION MUST BE ADDED HERE, deliberately: the test compares the
#: whole registry against this table.
ASKS_FIRST = {
    "alias.create": False,
    "bank.category_subjects": "payload",  # asks when it forgets a category
    "entry.block_results": False,
    "entry.create": False,
    "entry.update": False,  # not a removal; undo covers it (plan, "My call")
    "error_types.add_to_exam": False,
    "error_types.create_error_type": False,
    "error_types.create_group": False,
    "error_types.remove_from_exam": True,
    "exams.change_exam": False,
    "exams.create_exam": False,
    "goals.set_weekly_goal": False,
    "import.session": False,
    "import.subjects": "payload",  # asks when its plan archives anything
    "levels.add": False,  # #1159: adds levels, moves no subject
    "levels.remove": True,  # #1159 decision 6: a removal asks first
    "media.add": False,  # #1153: adds an image; Undo takes it back
    "media.attach": False,  # #1153: puts an existing image on one more entry
    "media.set_caption": False,
    "note.attach": False,
    "note.create": False,
    "note.delete": True,
    "note.detach": True,
    "note.update": False,
    "plans.change_planned_session": False,
    "plans.create_planned_session": False,
    "plans.remove_planned_session": True,
    "relation.create": False,
    "sessions.change_review_session": False,
    "sessions.create_review_session": False,
    "settings.update_preferences": False,
    "sources.change_question_source": False,
    "sources.create_question_source": False,
    "subject.archive": True,
    "subject.create": False,
    "subject.add_parent": False,  # nothing is removed (#1162)
    "subject.move": True,  # it removes the old edge
    "subject.remove_parent": True,  # it removes a link (#1162)
    "subject.rename": False,
    "subject.set_level": False,  # #1159: re-levels; undo puts the old level back
    "subject.restore": False,
    "weight.batch": False,
    "weight.range": False,
    "weight.rebalance": False,
    "weight.set": False,
    # #1203 Wave 3: Anki. Q2 asks first above 50 cards or notes ("payload");
    # Q1 asks first for what WIMI cannot undo (a deck delete, always).
    "anki.suspend_cards": "payload",
    "anki.unsuspend_cards": "payload",
    "anki.move_cards": "payload",
    "anki.tag_notes": "payload",
    "anki.create_deck": False,
    "anki.rename_deck": False,
    "anki.delete_deck": True,
    "anki.set_card_verdict": False,
    # #1203 Wave 5: a shared preset asks (Q2, Q4); rescheduling, every
    # scheduling change, removing from or deleting a note type, and a note
    # type created without API v1 cannot be undone, so always ask (Q1, Q5,
    # Q6); a template edit asks above 50 notes using the type (Q2).
    "anki.set_deck_options": "payload",
    "anki.set_deck_options_rescheduling": True,
    "anki.forget_cards": True,
    "anki.set_due_date": True,
    "anki.relearn_cards": True,
    "anki.set_ease_factors": True,
    "anki.edit_note_type": "payload",
    "anki.create_note_type": False,
    "anki.create_note_type_without_undo": True,
    "anki.remove_note_type_part": True,
    "anki.delete_note_type": True,
    # #1203 Wave 4: notes, images and media. Adding notes asks above 50
    # notes or for card text WIMI could not check (R2-Q1); changing a note
    # asks for unchecked card text; an image never asks; both deletions
    # always ask (Q1, Q16).
    "anki.add_notes": "payload",
    "anki.update_note": "payload",
    "anki.add_image_to_note": False,
    "anki.delete_notes": True,
    "anki.delete_media_file": True,
}


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()
    register_test_ops()
    yield
    unregister_test_ops()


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


def _entry(db, entry_id):
    return db.fetchone("SELECT * FROM question_entries WHERE id = ?", (entry_id,))


def _status(db, proposal_id):
    return db.fetchone("SELECT status FROM assistant_proposals WHERE id = ?",
                       (proposal_id,))["status"]


def _marks(db, proposal_id):
    return [(r["target_kind"], r["target_id"], r["field"]) for r in db.fetchall(
        "SELECT * FROM assistant_marks WHERE proposal_id = ? ORDER BY id", (proposal_id,))]


# -- the registry --------------------------------------------------------------

def test_every_operation_chooses_whether_it_asks_first():
    real = {n for n in proposal_ops.names() if not proposal_ops.get(n).test_only}
    assert real == set(ASKS_FIRST), (
        "An operation was added or removed: decide whether it asks first "
        "(#1117 decision 6) and record it in ASKS_FIRST.",
        sorted(real ^ set(ASKS_FIRST)))
    for name, expected in ASKS_FIRST.items():
        value = proposal_ops.get(name).asks_first
        if expected == "payload":
            assert callable(value), name
        else:
            assert value is expected, name


def test_every_operation_says_what_it_touched():
    for name in proposal_ops.names():
        assert callable(proposal_ops.get(name).marks), name


def test_an_operation_without_marks_is_refused():
    with pytest.raises(ValueError, match="marks"):
        proposal_ops.register(Op(
            name="test.no_marks", target_kind="x", title="x",
            validate=lambda db, p: p, describe=lambda db, p: {},
            fingerprint=lambda db, p: "", capture=lambda db, p: None,
            apply=lambda db, p, d: None, applied_state=lambda db, p, r: "",
            inverse=lambda db, b, r: None))
    assert "test.no_marks" not in proposal_ops.names()


def test_asks_first_must_be_a_bool_or_a_callable():
    with pytest.raises(ValueError, match="asks_first"):
        proposal_ops.register(Op(
            name="test.bad_ask", target_kind="x", title="x",
            validate=lambda db, p: p, describe=lambda db, p: {},
            fingerprint=lambda db, p: "", capture=lambda db, p: None,
            apply=lambda db, p, d: None, applied_state=lambda db, p, r: "",
            inverse=lambda db, b, r: None, marks=lambda db, p, r: [],
            asks_first="yes"))


# -- asks_first that depends on the payload ----------------------------------

def test_a_bank_correction_asks_first_only_when_it_forgets(db, s):
    bank = db.create_question_source("UWorld", exam_ids=[s["exam"].id])
    db.set_bank_category_subjects(bank.id, s["exam"].id, [
        {"category": "Heart", "subject_id": s["htn"].id}])
    setting = db.create_proposal("bank.category_subjects", {
        "question_source_id": bank.id, "exam_context_id": s["exam"].id,
        "set": [{"category": "Lungs", "subject_id": s["chf"].id}]})
    forgetting = db.create_proposal("bank.category_subjects", {
        "question_source_id": bank.id, "exam_context_id": s["exam"].id,
        "remove": ["Heart"]})
    assert db.proposal_asks_first(setting["proposal_id"]) is False
    assert db.proposal_asks_first(forgetting["proposal_id"]) is True


def test_an_import_asks_first_only_when_it_archives(db):
    exam = db.create_exam_context(exam_name="Step 2", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    db.create_subject_node(exam_context=exam.exam_name, name="Old", level_type="System")
    adding = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id,
        "file": {"root_nodes": [{"name": "Old"}, {"name": "Cardio"}]}})
    archiving = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id, "file": {"root_nodes": [{"name": "Cardio"}]}})
    assert db.proposal_asks_first(adding["proposal_id"]) is False
    assert db.proposal_asks_first(archiving["proposal_id"]) is True


# -- drafts (decision 4) -------------------------------------------------------

def test_an_assistants_complete_entry_is_a_draft_until_the_student_goes_through_it(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    made = db.fetchone("SELECT * FROM question_entries")
    assert (made["is_draft"], made["assistant_review"], made["draft_missing_fields"]) == (
        1, 1, None), "complete, so nothing is missing; still a draft"
    assert db.get_review_session(s["session"].id).entries_completed == 0
    finished = db.finish_assistant_review(made["id"])
    assert (finished.is_draft, finished.assistant_review) == (False, False)
    assert _entry(db, made["id"])["completed_at"] is not None
    assert db.get_review_session(s["session"].id).entries_completed == 1


def test_going_through_an_incomplete_entry_leaves_it_a_draft(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s, reflection=""))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = db.fetchone("SELECT id FROM question_entries")["id"]
    finished = db.finish_assistant_review(entry_id)
    assert (finished.is_draft, finished.assistant_review) == (True, False)
    assert finished.draft_missing_fields == ["reflection"]


def test_an_autosave_does_not_finish_the_review(db, s):
    """Decision 5: the form's autosave is an ordinary update; only the
    student's Save (finish_assistant_review, Wave 3) ends the review."""
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = db.fetchone("SELECT id FROM question_entries")["id"]
    db.update_question_entry(entry_id, reflection="I rushed the stem.")
    assert (_entry(db, entry_id)["is_draft"], _entry(db, entry_id)["assistant_review"]) == (1, 1)


def test_the_students_own_entry_is_untouched_by_the_rule(db, s):
    entry = db.create_question_entry(
        review_session_id=s["session"].id, user_answer="A", correct_answer="B",
        reflection="r", explanation="e", primary_subject_ids=[s["chf"].id])
    assert (entry.is_draft, entry.assistant_review) == (False, False)
    assert db.finish_assistant_review(entry.id).is_draft is False


def test_a_goal_counts_an_assistants_entry_only_once_it_is_gone_through(db, s):
    """#12: goals count finished entries. An assistant's entry is a draft,
    so it counts toward a goal only after the student goes through it, and
    until then it is one of the goal's drafts remaining."""
    db.set_weekly_goal(5, s["exam"].id)
    today = date.today()
    session = db.create_review_session(
        exam_context_id=s["exam"].id, total_questions=None, total_incorrect=None,
        totals_source="logged", session_name="Today", date_encountered=today)
    filed = db.create_proposal("entry.create", _entry_payload(s, review_session_id=session.id))
    db.apply_proposals([filed["proposal_id"]])

    def goal():
        return next(g for g in db.get_user_goals(s["exam"].id)
                    if g["goal_type"] == "weekly_entries")

    before = goal()
    assert (before["current_value"], before["drafts_remaining"]) == (0, 1), before
    db.finish_assistant_review(db.fetchone("SELECT id FROM question_entries"
                                           " WHERE review_session_id = ?", (session.id,))["id"])
    after = goal()
    assert (after["current_value"], after["drafts_remaining"]) == (1, 0), after


def test_a_session_import_makes_every_entry_wait_for_the_student(db, s):
    filed = db.create_proposal("import.session", {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-20",
        "questions": [{"user_answer": "A", "correct_answer": "B", "question_id": "7"},
                      {"user_answer": "C", "correct_answer": "D"}]})
    db.apply_proposals([filed["proposal_id"]])
    rows = db.fetchall("SELECT id, is_draft, assistant_review FROM question_entries"
                       " WHERE review_session_id != ?", (s["session"].id,))
    assert [(r["is_draft"], r["assistant_review"]) for r in rows] == [(1, 1), (1, 1)]
    marks = _marks(db, filed["proposal_id"])
    assert marks[0][0] == "review_session"
    assert ("entry", rows[0]["id"], "question_id") in marks
    assert ("entry", rows[1]["id"], "question_id") not in marks


def test_the_card_says_an_assistants_entry_is_a_draft_to_go_through(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    saved_as = {f["key"]: f["value"] for f in filed["preview"]["fields"]}["saved_as"]
    assert saved_as == "A draft for you to go through; it has everything an entry needs."


# -- marks ---------------------------------------------------------------------

def test_applying_an_entry_marks_each_field_it_filled(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = db.fetchone("SELECT id FROM question_entries")["id"]
    assert {f for _k, _i, f in _marks(db, filed["proposal_id"])} == {
        "question_id", "user_answer", "correct_answer", "explanation", "reflection",
        "primary_subject_ids", "tag_ids", "is_correct"}
    assert {(k, i) for k, i, _f in _marks(db, filed["proposal_id"])} == {("entry", entry_id)}


def test_an_entry_update_marks_only_the_fields_it_changed(db, s):
    entry = db.create_question_entry(review_session_id=s["session"].id,
                                     user_answer="A", correct_answer="B")
    filed = db.create_proposal("entry.update", {"entry_id": entry.id,
                                                "reflection": "I misread it."})
    db.apply_proposals([filed["proposal_id"]])
    assert _marks(db, filed["proposal_id"]) == [("entry", entry.id, "reflection")]


def test_a_failed_apply_writes_no_marks(db):
    filed = db.create_proposal("test.fail", {})
    with pytest.raises(ProposalError):
        db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT COUNT(*) AS n FROM assistant_marks")["n"] == 0


def test_a_mark_reads_back_undoable_until_the_student_changes_it(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = db.fetchone("SELECT id FROM question_entries")["id"]
    marks = db.get_assistant_marks("entry", [entry_id])
    assert marks and all(m["can_undo"] for m in marks)
    assert {m["batch_id"] for m in marks} == {filed["batch_id"]}
    db.update_question_entry(entry_id, reflection="My own words.")
    assert not any(m["can_undo"] for m in db.get_assistant_marks("entry", [entry_id]))
    assert db.get_assistant_marks("entry", [entry_id + 1]) == []


def test_clearing_a_field_keeps_the_others(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    entry_id = db.fetchone("SELECT id FROM question_entries")["id"]
    assert db.clear_assistant_marks("entry", entry_id, "reflection") == 1
    fields = {m["field"] for m in db.get_assistant_marks("entry", [entry_id])}
    assert "reflection" not in fields and "explanation" in fields
    assert db.clear_assistant_marks("entry", entry_id, "reflection") == 0
    assert db.clear_assistant_marks("entry", entry_id) == len(fields)
    assert db.get_assistant_marks("entry", [entry_id]) == []
    # Cleared, not deleted: the record of what the assistant did stays.
    assert len(_marks(db, filed["proposal_id"])) == len(fields) + 1


def test_editing_a_field_also_clears_the_whole_object_mark(db, s):
    """#1117 Wave 4: a subject the assistant made carries one mark with no
    field; the student renaming it has edited what that mark is about, so
    ``include_whole`` clears it with the field's. Another field's mark on
    the same subject stays."""
    made = db.create_proposal("subject.create", {"exam_context_id": s["exam"].id,
                                                 "name": "Afterload", "parent_id": s["chf"].id})
    db.apply_proposals([made["proposal_id"]])
    node = db.fetchone("SELECT id FROM subject_nodes WHERE name = 'Afterload'")["id"]
    ranged = db.create_proposal("weight.range", {"subject_id": node, "low": 2, "high": 4})
    db.apply_proposals([ranged["proposal_id"]])
    fields = sorted(str(m["field"]) for m in db.get_assistant_marks("subject", [node]))
    assert fields == ["None", "exam_weight"]

    # Without the flag a field clear never reaches the whole-object mark.
    assert db.clear_assistant_marks("subject", node, "name") == 0
    assert db.clear_assistant_marks("subject", node, "name", include_whole=True) == 1
    left = [m["field"] for m in db.get_assistant_marks("subject", [node])]
    assert left == ["exam_weight"]


def test_settings_and_weights_are_marked_by_field(db, s):
    prefs = db.create_proposal("settings.update_preferences", {"theme_name": "midnight"})
    weight = db.create_proposal("weight.set", {"subject_id": s["chf"].id,
                                               "parent_id": s["cardio"].id, "value": 30})
    db.apply_proposals([prefs["proposal_id"]])
    db.apply_proposals([weight["proposal_id"]])
    assert _marks(db, prefs["proposal_id"]) == [("preferences", 0, "theme_name")]
    edge = db.fetchone("SELECT id FROM subject_edges WHERE child_id = ? AND parent_id = ?",
                       (s["chf"].id, s["cardio"].id))["id"]
    assert _marks(db, weight["proposal_id"]) == [("subject_edge", edge, "relative_weight")]


def test_batch_undo_removes_the_marks_of_what_it_undid(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    db.apply_proposals([filed["proposal_id"]])
    db.undo_assistant_batch(filed["batch_id"])
    assert _marks(db, filed["proposal_id"]) == []


# -- apply_direct ----------------------------------------------------------------

def test_direct_applies_at_once_and_returns_the_result_and_marks(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied" and out["error"] is None
    entry_id = out["result"]["entry_id"]
    assert _entry(db, entry_id)["assistant_review"] == 1
    assert {m["field"] for m in out["marks"]} >= {"reflection", "explanation"}
    assert _status(db, filed["proposal_id"]) == "applied"


def test_a_removal_is_never_applied_directly(db, s):
    """Decision 6. Mutation check: drop the asks_first check in apply_direct
    and the subject is archived without the student's Accept."""
    filed = db.create_proposal("test.archive_subject", {"node_id": s["chf"].id})
    out = db.apply_direct(filed["proposal_id"])
    assert out == {"status": "asks_first", "result": None, "marks": [], "error": None}
    assert _status(db, filed["proposal_id"]) == "pending"
    assert db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                       (s["chf"].id,))["status"] == "active"
    db.apply_proposals([filed["proposal_id"]])  # the student's Accept still works
    assert _status(db, filed["proposal_id"]) == "applied"


def test_a_real_removal_asks_first(db, s):
    note = db.add_free_note(content_html="<p>keep me</p>")
    filed = db.create_proposal("note.delete", {"note_id": note.id})
    assert db.apply_direct(filed["proposal_id"])["status"] == "asks_first"
    assert db.fetchone("SELECT 1 FROM entry_notes WHERE id = ?", (note.id,))


def test_direct_reports_stale_without_writing(db):
    source = db.create_question_source("UWorld", url="https://a.example")
    filed = db.create_proposal("test.set_source_url",
                               {"source_id": source.id, "url": "https://b.example"})
    db.update_question_source(source.id, url="https://mine.example")
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "stale" and "out of date" in out["error"]
    assert db.get_question_source(source.id).url == "https://mine.example"


def test_direct_reports_failed_without_raising(db):
    filed = db.create_proposal("test.fail", {})
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "failed" and "on purpose" in out["error"]


def test_direct_leaves_pending_what_waits_on_another_change(db, s):
    removal = db.create_proposal("test.archive_subject", {"node_id": s["chf"].id})
    waiting = db.create_proposal("test.create_source", {"name": "After"},
                                 batch_id=removal["batch_id"],
                                 depends_on_proposal_id=removal["proposal_id"])
    out = db.apply_direct(waiting["proposal_id"])
    assert out["status"] == "pending" and "first" in out["error"]
    assert _status(db, waiting["proposal_id"]) == "pending"


def test_direct_may_apply_a_calendar_plan(db, s):
    """A plan is reviewed in the Calendar (#984 decision 10); 'direct' is
    WIMI accepting it on arrival, which the Calendar's rule allows."""
    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": date.today().isoformat(), "exam_context_id": s["exam"].id})
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied"
    assert out["marks"] == [{"target_kind": "planned_session",
                             "target_id": out["result"]["planned_id"], "field": None}]
    with pytest.raises(ProposalError, match="accepted in the Calendar"):
        other = db.create_proposal("plans.create_planned_session", {
            "planned_date": date.today().isoformat(), "exam_context_id": s["exam"].id})
        db.apply_proposals([other["proposal_id"]], surface="review")


def test_direct_refuses_a_proposal_already_decided(db):
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    db.apply_direct(filed["proposal_id"])
    with pytest.raises(ProposalError, match="already applied"):
        db.apply_direct(filed["proposal_id"])


# -- per-change undo -------------------------------------------------------------

def _session_then_entry(db, s):
    session = db.create_proposal(REVIEW_SESSION_CREATE_OP, {
        "exam_context_id": s["exam"].id, "date_encountered": "2026-11-02",
        "session_name": "Block 2"})
    payload = _entry_payload(s)
    del payload["review_session_id"]
    payload["session_proposal_id"] = session["proposal_id"]
    entry = db.create_proposal("entry.create", payload, batch_id=session["batch_id"],
                               depends_on_proposal_id=session["proposal_id"])
    db.apply_direct(session["proposal_id"])
    db.apply_direct(entry["proposal_id"])
    return session, entry


def test_undoing_one_change_undoes_what_depends_on_it_first(db, s):
    """A session's state counts its entries, so judging it before its
    entry is undone would refuse every such undo."""
    session, entry = _session_then_entry(db, s)
    other = db.create_proposal("test.create_source", {"name": "Kept"},
                               batch_id=session["batch_id"])
    db.apply_direct(other["proposal_id"])
    out = db.undo_assistant_proposal(session["proposal_id"])
    assert out["undone"] == [entry["proposal_id"], session["proposal_id"]]
    assert out["message"] == "Undid 2 changes."
    assert db.fetchone("SELECT 1 FROM review_sessions WHERE session_name = 'Block 2'") is None
    assert _status(db, other["proposal_id"]) == "applied", "one change, not the batch"
    assert _marks(db, session["proposal_id"]) == [] and _marks(db, entry["proposal_id"]) == []


def test_undo_is_all_or_nothing_when_a_dependent_was_changed(db, s):
    session, entry = _session_then_entry(db, s)
    entry_id = db.fetchone("SELECT id FROM question_entries WHERE question_id = 'Q1'"
                           " AND review_session_id != ?", (s["session"].id,))["id"]
    db.update_question_entry(entry_id, reflection="My own words.")
    with pytest.raises(ProposalError, match="depends on it, was changed") as exc:
        db.undo_assistant_proposal(session["proposal_id"])
    assert exc.value.proposal_ids == [entry["proposal_id"]]
    assert _status(db, session["proposal_id"]) == "applied"
    assert _status(db, entry["proposal_id"]) == "applied"
    assert _entry(db, entry_id) is not None


def test_undo_refuses_a_change_the_student_altered(db, s):
    filed = db.create_proposal("entry.create", _entry_payload(s))
    out = db.apply_direct(filed["proposal_id"])
    db.update_question_entry(out["result"]["entry_id"], reflection="Mine.")
    with pytest.raises(ProposalError, match="was changed after it was made"):
        db.undo_assistant_proposal(filed["proposal_id"])
    assert _entry(db, out["result"]["entry_id"]) is not None


def test_undo_refuses_what_was_never_applied(db):
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    with pytest.raises(ProposalError, match="is pending, so there is nothing to undo"):
        db.undo_assistant_proposal(filed["proposal_id"])


def test_undoing_one_entry_of_a_block_leaves_the_rest(db, s):
    first = db.create_proposal("entry.create", _entry_payload(s, question_id="Q1"))
    second = db.create_proposal("entry.create", _entry_payload(s, question_id="Q2"),
                                batch_id=first["batch_id"])
    db.apply_direct(first["proposal_id"])
    db.apply_direct(second["proposal_id"])
    db.undo_assistant_proposal(first["proposal_id"])
    assert [r["question_id"] for r in db.fetchall(
        "SELECT question_id FROM question_entries")] == ["Q2"]

