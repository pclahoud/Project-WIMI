"""#831 Wave 4: a block's results as one proposal (``entry.block_results``).

One proposal, one editable table, one Accept; up to 100 rows; an omitted
question is a mistake; every row is matched against the session's entries
(question id, then position, then subject), a match is skipped and shown and
a missing question id is filled on it; an older (typed) session is refused;
a block applies at once, its first block included (owner 2026-11-25,
#1117), and what it would remember for the bank (the format, the category
subjects) is written when the student first saves one of its entries; undo
is row by row. ``bank.category_subjects`` corrects the bank's memory.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.block_results import normalise_qid
from database.exceptions import ProposalError
from database.proposal_ops_block_results import (
    BANK_MAPPINGS_OP, BLOCK_RESULTS_OP, MAX_BLOCK_ROWS, UNVERIFIED_SOURCE_LINE,
)
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit

FORMAT = {"result_column": "Result", "category_columns": ["Subject", "System"],
          "question_id_column": "ID"}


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
    bank = db.create_question_source("UWorld", exam_ids=[out["exam"].id])
    out["bank"] = bank
    out["logged"] = db.create_review_session(
        exam_context_id=out["exam"].id, total_questions=None, total_incorrect=None,
        question_source_id=bank.id, session_name="Block 12", totals_source="logged")
    return out


def _rows(s, n=3):
    rows = []
    for i in range(1, n + 1):
        rows.append({"position": i, "bank_qid": str(1000 + i),
                     "result": "correct" if i % 2 else "incorrect",
                     "bank_category": ["Cardiovascular", "Heart"],
                     "subject_id": s["chf"].id})
    return rows


def _payload(s, **over):
    payload = {"review_session_id": s["logged"].id, "bank_label": "UWorld",
               "format": dict(FORMAT), "rows": _rows(s)}
    payload.update(over)
    return payload


def _fields(card):
    return {f["key"]: f for f in card["fields"]}


def _entries(db, session_id):
    return db.fetchall("SELECT * FROM question_entries WHERE review_session_id = ?"
                       " ORDER BY entry_order, id", (session_id,))


def _confirm(fmt=None):
    """A card edit of the format. Since 2026-11-25 nothing waits on it; it
    is kept so a corrected reading still reaches the payload."""
    return {"format_choice": dict(fmt or FORMAT)}


def _save_one(db, s, index=0):
    """The student's own Save of one entry from the block (the entry form
    calls ``finish_assistant_review``; an autosave does not)."""
    entry_id = _entries(db, s["logged"].id)[index]["id"]
    db.finish_assistant_review(entry_id)
    return entry_id


# -- normalising -------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    ("#0012", "12"), ("Q12", "12"), ("QID: 104523", "104523"), ("question 7", "7"),
    ("No. 9", "9"), (" 104523 ", "104523"), ("node7", "node7"), (None, ""),
    ("ABC-12", "abc-12"),
])
def test_question_ids_are_normalised(raw, want):
    assert normalise_qid(raw) == want


# -- validation ---------------------------------------------------------------

@pytest.mark.parametrize("over, match", [
    ({"rows": []}, "at least one row"),
    ({"is_draft": True}, "is_draft"),
    ({"format": None}, "how the results were read"),
    ({"format": {"category_columns": ["S"]}}, "result is read from is required"),
])
def test_refusals(db, s, over, match):
    with pytest.raises(ProposalError, match=match):
        db.create_proposal(BLOCK_RESULTS_OP, _payload(s, **over))


def test_over_the_cap_is_refused(db, s):
    rows = [{"position": i, "result": "correct"} for i in range(1, MAX_BLOCK_ROWS + 2)]
    with pytest.raises(ProposalError, match="at most 100"):
        db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))


def test_a_hundred_rows_are_allowed(db, s):
    rows = [{"position": i, "result": "correct", "subject_id": s["chf"].id}
            for i in range(1, MAX_BLOCK_ROWS + 1)]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    assert len(_fields(filed["preview"])["choices"]["value"]["rows"]) == 100


@pytest.mark.parametrize("rows, match", [
    ([{"position": 1, "result": "correct"}, {"position": 1, "result": "incorrect"}],
     "appears twice"),
    ([{"position": 1, "bank_qid": "Q5", "result": "correct"},
      {"position": 2, "bank_qid": "5", "result": "correct"}], "same bank id"),
    ([{"position": 1, "result": "right"}], "never guesses"),
    ([{"position": 1}], "never guesses"),
])
def test_row_refusals_name_the_row(db, s, rows, match):
    with pytest.raises(ProposalError, match=match):
        db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))


def test_a_subject_from_another_exam_is_refused(db, s):
    other = db.create_subject_node(exam_context="Step 2", name="Elsewhere",
                                   level_type="System")
    rows = [{"position": 1, "result": "correct", "subject_id": other.id}]
    with pytest.raises(ProposalError, match="another exam"):
        db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))


def test_a_typed_session_is_refused(db, s):
    """Owner's answer 2: an older session is mistake-only."""
    with pytest.raises(ProposalError, match="start a new session"):
        db.create_proposal(BLOCK_RESULTS_OP, _payload(s, review_session_id=s["session"].id))


def test_another_users_session_is_refused(db, s, tmp_path):
    other = UserDatabase(tmp_path / "p.db", 2, "sam")
    try:
        with pytest.raises(ProposalError, match="no review session"):
            other.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    finally:
        other.close()


def test_an_unknown_row_in_the_card_choices_is_refused(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    with pytest.raises(ProposalError, match="no row"):
        db.apply_proposals([filed["proposal_id"]],
                           edits={filed["proposal_id"]: {"choices": {"r99": {"action": "log"}},
                                                         **_confirm()}})


# -- the card -----------------------------------------------------------------

def test_the_card_counts_and_says_where(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    card = filed["preview"]
    assert card["sentence"].startswith("Log 3 questions from UWorld in Block 12")
    assert "2 right and 1 wrong to add" in card["sentence"]
    fields = _fields(card)
    table = fields["choices"]
    assert table["kind"] == "block_results" and table["editable"]
    row = table["value"]["rows"][0]
    assert row["result_label"] == "Right" and row["category_label"] == "Cardiovascular › Heart"
    assert fields["source"]["value"] == UNVERIFIED_SOURCE_LINE
    assert ("WIMI will remember 1 category for UWorld on Step 1 (1 new, 0 changed) "
            "once you save one of these entries.") in fields["remember"]["value"]


def test_omitted_is_logged_as_a_mistake_and_labelled(db, s):
    rows = [{"position": 1, "result": "omitted", "subject_id": s["chf"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    assert _fields(filed["preview"])["choices"]["value"]["rows"][0]["result_label"] == "Omitted"
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    (entry,) = _entries(db, s["logged"].id)
    assert entry["is_correct"] == 0 and entry["is_draft"] == 1


def test_a_bank_mismatch_is_named(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, bank_label="AMBOSS"))
    assert "AMBOSS" in _fields(filed["preview"])["bank_mismatch"]["value"]


# -- the format: applied at once, remembered on the first Save ------------------

def test_the_first_block_applies_at_once_as_drafts_with_marks(db, s):
    """Owner 2026-11-25 (#1117): "handled as single questions are handled"."""
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    fmt = _fields(filed["preview"])["format_choice"]
    assert fmt["kind"] == "block_format" and fmt["editable"]
    assert fmt["value"]["status"] == "new" and "confirmed" not in fmt["value"]
    assert fmt["value"]["line"].startswith("Result from column “Result”")
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied", out
    entries = _entries(db, s["logged"].id)
    assert len(entries) == 3
    assert all(e["assistant_review"] == 1 and e["is_draft"] == 1 for e in entries)
    marked = {(m["target_kind"], m["target_id"]) for m in out["marks"]}
    assert {("entry", e["id"]) for e in entries} <= marked
    assert all(m["target_kind"] == "entry" for m in out["marks"])


def test_nothing_is_remembered_until_one_of_its_entries_is_saved(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    out = db.apply_direct(filed["proposal_id"])
    assert out["result"]["pending_memory"]["format"]["result_column"] == "Result"
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id) == []
    # An autosave is an ordinary update and remembers nothing.
    first = _entries(db, s["logged"].id)[0]["id"]
    db.update_question_entry(first, reflection="Thinking.")
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    _save_one(db, s)
    assert db.bank_formats_equal(db.get_bank_result_format(s["bank"].id, s["exam"].id),
                                 FORMAT)
    (mapping,) = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert mapping["subject_id"] == s["chf"].id
    result = db.proposal_outcome(filed["proposal_id"])["result"]
    assert result["pending_memory"] is None and result["format_written"]
    assert result["remembered"] == {mapping["category_key"]: s["chf"].id}
    marks = {(m["target_kind"], m["field"]) for m in db.proposal_outcome(
        filed["proposal_id"])["marks"]}
    assert ("question_source", "result_format") in marks
    assert ("question_source", "category_subjects") in marks


def test_saving_a_second_entry_from_the_block_writes_nothing_more(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_direct(filed["proposal_id"])
    _save_one(db, s, 0)
    stored = db._proposal_row(filed["proposal_id"])["result_json"]
    # The student points the category elsewhere and forgets the format.
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": ["Cardiovascular", "Heart"], "subject_id": s["htn"].id}])
    db.forget_bank_result_format(s["bank"].id, s["exam"].id)
    _save_one(db, s, 1)
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    (mapping,) = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert mapping["subject_id"] == s["htn"].id
    assert db._proposal_row(filed["proposal_id"])["result_json"] == stored


def test_a_format_or_category_remembered_in_between_is_not_overwritten(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_direct(filed["proposal_id"])
    other = dict(FORMAT, result_column="Status")
    db.set_bank_result_format(s["bank"].id, s["exam"].id, other)  # Settings
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": ["Cardiovascular", "Heart"], "subject_id": s["htn"].id}])
    _save_one(db, s)
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id)["result_column"] == "Status"
    (mapping,) = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert mapping["subject_id"] == s["htn"].id
    result = db.proposal_outcome(filed["proposal_id"])["result"]
    assert result["pending_memory"] is None
    assert result["format_written"] is None and result["remembered"] == {}
    # Undo then leaves what was set in between alone.
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id)["result_column"] == "Status"
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id)[0]["subject_id"] == s["htn"].id


def test_undo_after_a_save_restores_the_memory_and_keeps_the_saved_entry(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_direct(filed["proposal_id"])
    saved = _save_one(db, s)
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is not None
    db.undo_assistant_batch(filed["batch_id"])
    assert [e["id"] for e in _entries(db, s["logged"].id)] == [saved]
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id) == []


def test_undo_before_any_save_writes_nothing_to_memory(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_direct(filed["proposal_id"])
    db.undo_assistant_batch(filed["batch_id"])
    assert _entries(db, s["logged"].id) == []
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id) == []


def test_a_corrected_format_on_the_card_is_what_a_save_remembers(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    corrected = dict(FORMAT, category_columns=["Subject"])
    db.apply_proposals([filed["proposal_id"]],
                       edits={filed["proposal_id"]: {"format_choice": corrected}})
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    _save_one(db, s)
    remembered = db.get_bank_result_format(s["bank"].id, s["exam"].id)
    assert remembered["category_columns"] == ["Subject"]
    again = db.create_proposal(BLOCK_RESULTS_OP, _payload(
        s, format=dict(FORMAT, category_columns=["Subject"]),
        rows=[{"position": 1, "bank_qid": "2001", "result": "correct",
               "subject_id": s["chf"].id}]))
    fields = _fields(again["preview"])
    assert "format_choice" not in fields
    assert "Remembered for UWorld" in fields["format_remembered"]["value"]
    db.apply_proposals([again["proposal_id"]])
    assert len(_entries(db, s["logged"].id)) == 4


def test_a_block_read_in_other_columns_asks_again(db, s):
    db.set_bank_result_format(s["bank"].id, s["exam"].id, FORMAT)
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(
        s, format=dict(FORMAT, result_column="Status")))
    value = _fields(filed["preview"])["format_choice"]["value"]
    assert value["status"] == "changed" and "Result" in value["remembered_line"]


# -- matching -----------------------------------------------------------------

def _entry(db, s, qid=None, correct=False, subjects=None):
    return db.create_question_entry(
        review_session_id=s["logged"].id, user_answer="", correct_answer="",
        question_id=qid, is_correct=correct,
        primary_subject_ids=subjects if subjects is not None else [s["chf"].id])


def _table(filed):
    return {r["key"]: r for r in _fields(filed["preview"])["choices"]["value"]["rows"]}


def test_a_question_id_match_is_skipped_and_a_conflict_is_left_alone(db, s):
    _entry(db, s, qid="#1001", correct=True)   # row 1 is right: already logged
    _entry(db, s, qid="1003", correct=False)   # row 3 is right: a conflict
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    table = _table(filed)
    assert table["r1"]["match_kind"] == "already_logged" and table["r1"]["action"] == "skip"
    assert "by question id" in table["r1"]["match_label"]
    assert table["r3"]["match_kind"] == "conflict" and table["r3"]["action"] == "skip"
    assert table["r2"]["action"] == "log"
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    assert len(_entries(db, s["logged"].id)) == 3


def test_a_block_sent_twice_logs_nothing_the_second_time(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    again = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    assert {r["action"] for r in _table(again).values()} == {"skip"}
    assert "nothing new to add" in again["preview"]["sentence"]


def test_a_position_match(db, s):
    _entry(db, s, qid="2", correct=False)
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(
        s, rows=[{"position": i, "result": "incorrect" if i == 2 else "correct",
                  "subject_id": s["chf"].id} for i in (1, 2, 3)]))
    table = _table(filed)
    assert table["r2"]["match_kind"] == "already_logged"
    assert "by position" in table["r2"]["match_label"]


def test_a_subject_match_prefers_exact_and_fills_the_missing_question_id(db, s):
    exact = _entry(db, s, qid=None, subjects=[s["htn"].id])
    parent = _entry(db, s, qid=None, subjects=[s["cardio"].id])
    rows = [{"position": 1, "bank_qid": "5001", "result": "incorrect",
             "subject_id": s["htn"].id},
            {"position": 2, "bank_qid": "5002", "result": "incorrect",
             "subject_id": s["chf"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    table = _table(filed)
    assert table["r1"]["match_label"].startswith(f"your entry #{exact.id}, by subject")
    # CHF is a child of Cardio: the ancestor entry fits the descendant row.
    assert f"#{parent.id}" in table["r2"]["match_label"]
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    ids = {e["id"]: e["question_id"] for e in _entries(db, s["logged"].id)}
    assert ids == {exact.id: "5001", parent.id: "5002"}  # filled, nothing new
    db.undo_assistant_batch(filed["batch_id"])
    ids = {e["id"]: e["question_id"] for e in _entries(db, s["logged"].id)}
    assert ids == {exact.id: None, parent.id: None}


def test_a_correct_row_never_matches_by_subject(db, s):
    _entry(db, s, qid=None, subjects=[s["chf"].id])
    rows = [{"position": 1, "result": "correct", "subject_id": s["chf"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    assert _table(filed)["r1"]["match_kind"] is None
    assert "Already in the session, not in this table" in str(filed["preview"]["fields"])


def test_duplicate_ids_match_the_first_and_name_the_other(db, s):
    first = _entry(db, s, qid="1001", correct=True)
    second = _entry(db, s, qid="Q1001", correct=True)
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    label = _table(filed)["r1"]["match_label"]
    assert f"#{second.id} may be a duplicate" in label and str(first.id) not in label.split(";")[1]


def test_an_entry_with_no_subject_and_no_id_is_listed_as_unusable(db, s):
    _entry(db, s, qid=None, subjects=[])
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    assert "could not match" in _fields(filed["preview"])["unusable"]["label"]


# -- ready, apply, memory -----------------------------------------------------

def test_a_row_to_log_without_a_subject_is_logged_as_a_draft(db, s):
    """Owner 2026-11-21 (#831): a subject is not required. A row with none
    is logged with none, so it arrives as a draft (#462), right or wrong."""
    rows = [{"position": 1, "result": "correct", "subject_id": s["chf"].id},
            {"position": 7, "result": "incorrect"},
            {"position": 19, "result": "correct"}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    assert db._proposal_row(filed["proposal_id"])["status"] == "applied"
    got = _entries(db, s["logged"].id)
    # #1117 decision 4: every entry an assistant logs is a draft until the
    # student goes through it; then the #462 rule decides.
    assert [(r["is_correct"], bool(r["is_draft"]), r["assistant_review"]) for r in got] == [
        (1, True, 1), (0, True, 1), (1, True, 1)], [dict(r) for r in got]
    for r in got:
        db.finish_assistant_review(r["id"])
    got = _entries(db, s["logged"].id)
    assert [(r["is_correct"], bool(r["is_draft"])) for r in got] == [
        (1, False), (0, True), (1, True)], [dict(r) for r in got]
    subjects = [db.fetchone("SELECT COUNT(*) AS n FROM entry_subject_mappings"
                            " WHERE question_entry_id = ?", (r["id"],))["n"] for r in got]
    assert subjects == [1, 0, 0]


def test_a_chosen_subject_and_a_skip_still_apply(db, s):
    rows = [{"position": 1, "result": "correct", "subject_id": s["chf"].id},
            {"position": 7, "result": "incorrect"},
            {"position": 19, "result": "incorrect"}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        **_confirm(), "choices": {"r7": {"subject_id": s["htn"].id},
                                  "r19": {"action": "skip"}}}})
    rows = _entries(db, s["logged"].id)
    # A row with no bank id stores no question id: a row number is not one
    # (review finding 2).
    assert [r["question_id"] for r in rows] == [None, None] and len(rows) == 2


def test_apply_logs_entries_with_their_parent_context_and_counts(db, s):
    rows = [{"position": 1, "bank_qid": "9001", "result": "correct",
             "subject_id": s["htn"].id},
            {"position": 2, "bank_qid": "9002", "result": "incorrect",
             "subject_id": s["htn"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    entries = _entries(db, s["logged"].id)
    # #1117 decision 4: drafts until the student goes through them.
    assert [(e["question_id"], e["is_correct"], e["is_draft"]) for e in entries] == [
        ("9001", 1, 1), ("9002", 0, 1)]
    for e in entries:
        db.finish_assistant_review(e["id"])
    entries = _entries(db, s["logged"].id)
    assert [(e["question_id"], e["is_correct"], e["is_draft"]) for e in entries] == [
        ("9001", 1, 0), ("9002", 0, 1)]
    canonical = db.get_edges_for_child(s["htn"].id)[0]["parent_id"]
    for e in entries:
        assert db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings WHERE"
                           " question_entry_id = ?", (e["id"],))["primary_parent_id"] == canonical
    session = db.get_review_session(s["logged"].id)
    assert (session.total_questions, session.total_incorrect) == (2, 1)


def test_memory_fills_a_subject_and_beats_the_assistant(db, s):
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": ["Cardiovascular", "Heart"], "subject_id": s["htn"].id}])
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    row = _table(filed)["r1"]
    assert row["subject_id"] == s["htn"].id and row["mapped_by"] == "remembered"


def test_an_archived_remembered_subject_is_not_used(db, s):
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": "Lungs", "subject_id": s["chf"].id}])
    db.delete_subject_subtree(s["chf"].id)
    (mapping,) = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert mapping["stale"] is True
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(
        s, rows=[{"position": 1, "result": "correct", "bank_category": "Lungs"}]))
    assert _table(filed)["r1"]["subject_id"] is None


def test_a_category_given_two_subjects_is_not_remembered(db, s):
    rows = [{"position": 1, "result": "correct", "bank_category": "Mixed",
             "subject_id": s["chf"].id},
            {"position": 2, "result": "correct", "bank_category": "Mixed",
             "subject_id": s["htn"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    assert "Not remembered" in _fields(filed["preview"])["remember"]["value"]
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id) == []


def test_a_failure_part_way_leaves_nothing(db, s, monkeypatch):
    rows = [{"position": i, "result": "correct", "subject_id": s["chf"].id,
             "bank_category": f"Cat {i}"} for i in range(1, 31)]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    real = db.create_question_entry
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 30:
            raise RuntimeError("disk full")
        return real(*a, **kw)
    monkeypatch.setattr(db, "create_question_entry", flaky)
    with pytest.raises(ProposalError, match="disk full"):
        db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    assert _entries(db, s["logged"].id) == []
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id) == []
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None
    assert db._proposal_row(filed["proposal_id"])["status"] == "failed"


def test_a_mistake_logged_after_filing_makes_it_stale(db, s):
    db.set_bank_result_format(s["bank"].id, s["exam"].id, FORMAT)  # no card edit
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    _entry(db, s, qid="77")
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]])


def test_archiving_a_mapped_subject_makes_it_stale(db, s):
    db.set_bank_result_format(s["bank"].id, s["exam"].id, FORMAT)  # nothing to confirm: no card edit
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.delete_subject_subtree(s["chf"].id)
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]])


# -- undo, row by row -----------------------------------------------------------

def test_undo_deletes_untouched_rows_keeps_an_edited_one_and_restores_memory(db, s):
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": ["Cardiovascular", "Heart"], "subject_id": s["htn"].id}])
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        **_confirm(), "choices": {f"r{i}": {"subject_id": s["chf"].id} for i in (1, 2, 3)}}})
    entries = _entries(db, s["logged"].id)
    db.update_question_entry(entries[1]["id"], reflection="I read it too fast.")
    db.finish_assistant_review(entries[1]["id"])  # the Save that remembers
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id)[0]["subject_id"] == s["chf"].id
    db.delete_question_entry(entries[2]["id"])
    result = db.undo_assistant_batch(filed["batch_id"])
    left = _entries(db, s["logged"].id)
    assert [e["id"] for e in left] == [entries[1]["id"]]
    assert "Question 1002 was kept" in result["message"]
    (mapping,) = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert mapping["subject_id"] == s["htn"].id
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is None


def test_undo_keeps_memory_changed_since(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    saved = _save_one(db, s)
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": ["Cardiovascular", "Heart"], "subject_id": s["htn"].id}])
    db.set_bank_result_format(s["bank"].id, s["exam"].id, dict(FORMAT, result_column="Status"))
    result = db.undo_assistant_batch(filed["batch_id"])
    assert "kept what it remembers" in result["message"]
    assert "kept the bank's remembered results format" in result["message"]
    assert db.get_bank_category_subjects(s["bank"].id, s["exam"].id)[0]["subject_id"] == s["htn"].id
    assert [e["id"] for e in _entries(db, s["logged"].id)] == [saved]


def test_a_student_may_correct_a_result_on_the_card(db, s):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        **_confirm(), "choices": {"r1": {"result": "incorrect"}}}})
    assert _entries(db, s["logged"].id)[0]["is_correct"] == 0


# -- the bank's memory, directly -------------------------------------------------

def test_the_category_key(db):
    assert db.bank_category_key(["  Cardio ", "Heart  failure"]) == "cardio › heart failure"
    assert db.bank_category_key("Cardio") == db.bank_category_key(["cardio"])
    assert db.bank_category_key([]) == ""


def test_set_is_an_upsert_and_remove_forgets(db, s):
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id,
                                  [{"category": "Heart", "subject_id": s["chf"].id}])
    written = db.set_bank_category_subjects(
        s["bank"].id, s["exam"].id, [{"category": "heart ", "subject_id": s["htn"].id}])
    assert written[0]["before_subject_id"] == s["chf"].id
    (row,) = db.get_bank_category_subjects(s["bank"].id)
    assert row["subject_id"] == s["htn"].id and row["subject_path"].endswith("HTN")
    assert db.remove_bank_category_subjects(s["bank"].id, s["exam"].id, ["HEART"]) == 1
    assert db.get_bank_category_subjects(s["bank"].id) == []


def test_set_refuses_a_subject_of_another_exam(db, s):
    other = db.create_subject_node(exam_context="Step 2", name="Elsewhere",
                                   level_type="System")
    with pytest.raises(Exception, match="not a subject of Step 1"):
        db.set_bank_category_subjects(s["bank"].id, s["exam"].id,
                                      [{"category": "X", "subject_id": other.id}])


def test_a_permanent_exam_delete_cascades_and_a_bank_delete_keeps_the_rows(db, s):
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id,
                                  [{"category": "Heart", "subject_id": s["chf"].id}])
    db.set_bank_result_format(s["bank"].id, s["exam"].id, FORMAT)
    db.delete_question_source(s["bank"].id)  # a soft delete
    assert db.get_bank_category_subjects(s["bank"].id) != []
    assert db.get_bank_result_format(s["bank"].id, s["exam"].id) is not None
    db.execute("UPDATE exam_contexts SET is_active = 0 WHERE id = ?", (s["exam"].id,))
    db.hard_delete_exam_context(s["exam"].id)
    assert db.fetchone("SELECT COUNT(*) AS n FROM bank_category_subjects")["n"] == 0


# -- bank.category_subjects ---------------------------------------------------

def test_the_mapping_correction_proposal_sets_removes_and_undoes(db, s):
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id, [
        {"category": "Heart", "subject_id": s["chf"].id},
        {"category": "Kidney", "subject_id": s["renal"].id}])
    filed = db.create_proposal(BANK_MAPPINGS_OP, {
        "question_source_id": s["bank"].id, "exam_context_id": s["exam"].id,
        "set": [{"category": "Heart", "subject_id": s["htn"].id}], "remove": ["Kidney"]})
    assert filed["preview"]["sentence"] == (
        "Correct 2 remembered categories for UWorld on Step 1.")
    db.apply_proposals([filed["proposal_id"]])
    rows = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert [(r["category_label"], r["subject_id"]) for r in rows] == [("Heart", s["htn"].id)]
    db.undo_assistant_batch(filed["batch_id"])
    rows = db.get_bank_category_subjects(s["bank"].id, s["exam"].id)
    assert sorted((r["category_label"], r["subject_id"]) for r in rows) == sorted(
        [("Heart", s["chf"].id), ("Kidney", s["renal"].id)])


def test_the_mapping_correction_refuses_forgetting_nothing(db, s):
    with pytest.raises(ProposalError, match="remembers nothing"):
        db.create_proposal(BANK_MAPPINGS_OP, {
            "question_source_id": s["bank"].id, "exam_context_id": s["exam"].id,
            "remove": ["Nope"]})



def test_the_format_is_per_exam(db, s):
    """Owner, #831 comment 14474: a format confirmed for the bank on one
    exam does not answer for another exam; a block there asks again."""
    other = db.create_exam_context(exam_name="Step 2b", exam_description="",
                                   hierarchy_levels=["System"])
    db.add_question_source_to_exam(s["bank"].id, other.id)
    subject = db.create_subject_node(exam_context=other.exam_name, name="Lungs",
                                     level_type="System")
    second = db.create_review_session(
        exam_context_id=other.id, total_questions=None, total_incorrect=None,
        question_source_id=s["bank"].id, session_name="Other", totals_source="logged")
    db.set_bank_result_format(s["bank"].id, s["exam"].id, FORMAT)
    filed = db.create_proposal(BLOCK_RESULTS_OP, {
        "review_session_id": second.id, "format": dict(FORMAT),
        "rows": [{"position": 1, "result": "correct", "subject_id": subject.id}]})
    assert _fields(filed["preview"])["format_choice"]["value"]["status"] == "new"
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    db.finish_assistant_review(_entries(db, second.id)[0]["id"])
    assert db.get_bank_result_format(s["bank"].id, other.id)["result_column"] == "Result"
    offer = db.bank_format_import_offer(s["bank"].id, other.id)
    assert offer == {"offer": False, "formats": []}


def test_the_import_offer_lists_other_exams_and_copy_copies_the_format_only(db, s):
    db.set_bank_result_format(s["bank"].id, s["exam"].id, FORMAT)
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id,
                                  [{"category": "Heart", "subject_id": s["chf"].id}])
    other = db.create_exam_context(exam_name="Step 3", exam_description="",
                                   hierarchy_levels=["System"])
    offer = db.bank_format_import_offer(s["bank"].id, other.id)
    assert offer["offer"] and offer["formats"][0]["exam_context_id"] == s["exam"].id
    db.copy_bank_result_format(s["bank"].id, s["exam"].id, other.id)
    assert db.bank_formats_equal(db.get_bank_result_format(s["bank"].id, other.id), FORMAT)
    assert db.get_bank_category_subjects(s["bank"].id, other.id) == []


def test_a_session_with_no_bank_asks_every_time_and_says_to_set_the_bank(db, s):
    """Owner, #831 comment 14474: kept as built. Nothing can be remembered,
    so the format is confirmed on every block, and the card says how to have
    it remembered."""
    bankless = db.create_review_session(
        exam_context_id=s["exam"].id, total_questions=None, total_incorrect=None,
        session_name="No bank", totals_source="logged")
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, review_session_id=bankless.id))
    fields = _fields(filed["preview"])
    assert fields["format_choice"]["value"]["status"] == "no_bank"
    assert "set the session's bank in Session Setup" in fields["remember"]["value"]
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    again = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, review_session_id=bankless.id))
    assert "format_choice" in _fields(again["preview"])



# -- the independent review of PR #1076 (each failed before its fix) ----------

def _card_choices(filed, **over):
    """What the card sends: every row's subject, action and result as drawn,
    with ``over`` (row key -> changes) applied."""
    out = {}
    for row in _fields(filed["preview"])["choices"]["value"]["rows"]:
        out[row["key"]] = {"subject_id": row["subject_id"], "action": row["action"],
                           "result": row["result"]}
        out[row["key"]].update(over.get(row["key"], {}))
    return out


def test_finding_1_a_match_that_appears_on_accept_is_never_logged_unseen(db, s):
    """A hand-logged Cardiology mistake with no id; row 5 Wrong had no
    subject, so the card showed it unmatched, to add. The student picks the
    subject: the fresh match finds the hand-logged entry. Accept must not log
    it twice; it waits and says so. Mutant: fold every row's action as the
    student's again and this logs a second entry."""
    hand = _entry(db, s, qid=None, subjects=[s["chf"].id])
    rows = [{"position": 5, "result": "incorrect", "bank_category": "Cardiology"}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    assert _table(filed)["r5"]["action"] == "log" and _table(filed)["r5"]["match_kind"] is None
    edits = {**_confirm(), "choices": _card_choices(filed, r5={"subject_id": s["chf"].id})}
    with pytest.raises(ProposalError, match=f"question 5 now matches your entry #{hand.id}"):
        db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: edits})
    assert [e["id"] for e in _entries(db, s["logged"].id)] == [hand.id]
    assert db._proposal_row(filed["proposal_id"])["status"] == "pending"
    # Set to Skip, as the sentence says, and it is accepted with nothing added.
    edits["choices"]["r5"]["action"] = "skip"
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: edits})
    assert [e["id"] for e in _entries(db, s["logged"].id)] == [hand.id]


def test_finding_1_an_unchanged_action_is_not_the_students_choice(db, s):
    """The card sends every action; a matched row it shows as skipped stays
    skipped when its action was not changed."""
    _entry(db, s, qid="1001", correct=True)
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    edits = {**_confirm(), "choices": _card_choices(filed)}
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: edits})
    stored = db._proposal_row(filed["proposal_id"])["payload_json"]
    assert '"action_by"' not in stored
    assert len(_entries(db, s["logged"].id)) == 3  # rows 2 and 3, not row 1 again


def test_finding_2_a_different_second_block_is_not_matched_by_position(db, s):
    """Two DIFFERENT blocks in one session, no bank ids: block 1's entries
    must not swallow block 2's rows by position."""
    block1 = [{"position": i, "result": "correct", "bank_category": "Cardiology",
               "subject_id": s["chf"].id} for i in (1, 2)]
    block2 = [{"position": i, "result": "correct", "bank_category": "Renal",
               "subject_id": s["chf"].id} for i in (1, 2)]
    first = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block1))
    db.apply_proposals([first["proposal_id"]], edits={first["proposal_id"]: _confirm()})
    second = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block2))
    assert {r["action"] for r in _table(second).values()} == {"log"}


def _five_rows(s, category="Cardiology", result=lambda i: "correct" if i % 2 else "incorrect"):
    return [{"position": i, "result": result(i), "bank_category": f"{category} {i}",
             "subject_id": s["chf"].id} for i in range(1, 6)]


def _accept(db, s, rows, **over):
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows, **over))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm(
        over.get("format"))})
    return filed


def test_round_2_b_the_same_id_less_block_sent_twice_logs_nothing_new(db, s):
    """An id-less block of five accepted once and sent again: its rows equal
    the accepted block's at every position, so the entries it made are
    matched and nothing is logged twice -- the right rows included, and a
    wrong row with no subject this time. The card says so at the top (round
    3, F2). A similar block is not the same; an UNDONE block no longer
    counts."""
    block = _five_rows(s)
    first = _accept(db, s, block)
    resent = [dict(r) for r in block]
    del resent[1]["subject_id"]  # the assistant did not suggest one this time
    again = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=resent))
    table = _table(again)
    assert {r["match_kind"] for r in table.values()} == {"already_logged"}, table
    assert {r["action"] for r in table.values()} == {"skip"}
    assert "this same block" in table["r1"]["match_label"]
    notice = _fields(again["preview"])["same_block"]["value"]
    assert notice.startswith("This looks like the block you accepted on ")
    assert "its 5 rows are marked Skip. Choose Add anyway on any row that is new." in notice
    similar = [dict(r) for r in block]
    similar[0]["result"] = "incorrect"
    other = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=similar))
    assert not any("this same block" in (r["match_label"] or "")
                   for r in _table(other).values()), _table(other)
    assert "same_block" not in _fields(other["preview"])
    db.undo_assistant_batch(first["batch_id"])
    after = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block))
    assert {r["action"] for r in _table(after).values()} == {"log"}


def test_round_3_f1_a_block_with_other_bank_ids_is_not_the_same_block(db, s):
    """Block 2 (ids 2001-2005) with block 1's categories and results is a
    new block: pass 2b runs only for a table with no bank ids."""
    block1 = [dict(r, bank_qid=str(1000 + r["position"])) for r in _five_rows(s)]
    _accept(db, s, block1)
    block2 = [dict(r, bank_qid=str(2000 + r["position"])) for r in _five_rows(s)]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block2))
    table = _table(filed)
    assert not any("this same block" in (r["match_label"] or "") for r in table.values())
    assert [table[f"r{i}"]["action"] for i in range(1, 6)] == ["log"] * 5, table


@pytest.mark.parametrize("case", ["short", "no_category", "other_format"])
def test_round_3_f2_id_less_look_alikes_are_not_the_same_block(db, s, case):
    if case == "short":
        rows = [{"position": i, "result": "correct", "bank_category": "Cardiology",
                 "subject_id": s["chf"].id} for i in range(1, 5)]       # four rows
        later = rows
        over = {}
    elif case == "no_category":
        rows = [{"position": i, "result": "correct", "subject_id": s["chf"].id}
                for i in range(1, 7)]                                  # all Right, no category
        later = rows
        over = {}
    else:
        rows = _five_rows(s)
        later = rows
        over = {"format": dict(FORMAT, result_column="Status")}
    _accept(db, s, rows)
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=later, **over))
    table = _table(filed)
    assert not any("this same block" in (r["match_label"] or "") for r in table.values()), case
    assert "same_block" not in _fields(filed["preview"])


def test_round_3_f4_a_block_in_another_session_is_not_read(db, s):
    block = _five_rows(s)
    _accept(db, s, block)
    other = db.create_review_session(
        exam_context_id=s["exam"].id, total_questions=None, total_incorrect=None,
        question_source_id=s["bank"].id, session_name="Block 13", totals_source="logged")
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block,
                                                          review_session_id=other.id))
    assert {r["action"] for r in _table(filed).values()} == {"log"}
    assert "same_block" not in _fields(filed["preview"])
    # Accepted there too, the newer copy in the other session must not hide
    # this session's own block from a resend here: only this session's
    # blocks are read (mutant: drop the session filter and this resend is
    # not recognised, because the other session's block is read first).
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    resend = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block))
    assert {r["action"] for r in _table(resend).values()} == {"skip"}


def test_finding_3_without_ids_a_real_bank_id_still_reaches_the_subject_pass(db, s):
    """Round-2 review A's rule, no-ids half: a table with no bank ids keeps
    out of the subject pass only an entry whose id is one of its positions;
    88888 is a real bank id, so it meets its row by subject."""
    hand = _entry(db, s, qid="88888", subjects=[s["chf"].id])
    rows = [{"position": 1, "result": "incorrect", "subject_id": s["chf"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    row = _table(filed)["r1"]
    assert row["match_kind"] == "already_logged" and "88888" in row["match_label"], row


def test_round_2_a_with_ids_another_blocks_mistakes_are_not_matched_by_subject(db, s):
    """Block 1's mistake (bank id 11111) must not swallow block 2's wrong
    row (bank id 22222) by subject: with ids in the table, every entry with
    an id is out of the subject pass. (The finding-3 test pinned the
    opposite, 88888 against a table with 1001, until round 2.)"""
    _entry(db, s, qid="11111", subjects=[s["chf"].id])
    rows = [{"position": 1, "bank_qid": "22222", "result": "incorrect",
             "subject_id": s["chf"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    row = _table(filed)["r1"]
    assert row["match_kind"] is None and row["action"] == "log", row


def test_round_2_c_a_skipped_row_that_stops_matching_is_never_added_unseen(db, s):
    """A row drawn "Already logged: skip" whose result the student changes so
    it no longer matches stays skipped, as the card shows it; Add anyway adds
    it. (Round 3, F3: this refused instead, and choosing Skip -- the drawn
    action, sent again -- could never clear the refusal.)"""
    _entry(db, s, qid=None, subjects=[s["chf"].id])
    rows = [{"position": 1, "result": "incorrect", "subject_id": s["chf"].id},
            {"position": 2, "result": "incorrect", "subject_id": s["htn"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    assert _table(filed)["r1"]["action"] == "skip"
    # The Skip path: result changed, Skip left as drawn: accepted, row 1 not added.
    edits = {**_confirm(), "choices": _card_choices(filed, r1={"result": "correct"})}
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: edits})
    rows_now = _entries(db, s["logged"].id)
    assert len(rows_now) == 2  # the hand-logged one and row 2
    # The Add anyway path, on a fresh card.
    again = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows[:1]))
    assert _table(again)["r1"]["action"] == "skip"
    edits = {**_confirm(), "choices": _card_choices(
        again, r1={"result": "correct", "action": "log"})}
    db.apply_proposals([again["proposal_id"]], edits={again["proposal_id"]: edits})
    assert len(_entries(db, s["logged"].id)) == 3


def test_finding_4_a_client_cannot_mark_a_row_as_the_students(db, s):
    rows = [{"position": 1, "result": "correct", "subject_id": s["chf"].id,
             "mapped_by": "student", "action_by": "student", "result_by": "student",
             "action": "log", "match": {"entry_id": 1}}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    row = _fields(filed["preview"])["choices"]["value"]["rows"][0]
    assert row["mapped_by"] == "assistant" and row["result_by"] is None
    stored = db._proposal_row(filed["proposal_id"])["payload_json"]
    assert '"student"' not in stored


def test_finding_8_a_skipped_rows_subject_is_not_remembered(db, s):
    _entry(db, s, qid="1001", correct=True)
    rows = [{"position": 1, "bank_qid": "1001", "result": "correct",
             "bank_category": "Skipped cat", "subject_id": s["chf"].id},
            {"position": 2, "bank_qid": "1002", "result": "correct",
             "bank_category": "Logged cat", "subject_id": s["chf"].id}]
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=rows))
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: _confirm()})
    new = [e for e in _entries(db, s["logged"].id) if e["question_id"] == "1002"]
    db.finish_assistant_review(new[0]["id"])
    labels = [m["category_label"] for m in db.get_bank_category_subjects(s["bank"].id)]
    assert labels == ["Logged cat"], labels


def test_finding_10_a_possible_duplicate_is_not_also_not_in_the_table(db, s):
    _entry(db, s, qid="1002", correct=False)
    second = _entry(db, s, qid="Q1002", correct=False)
    filed = db.create_proposal(BLOCK_RESULTS_OP, _payload(s))
    assert f"#{second.id} may be a duplicate" in _table(filed)["r2"]["match_label"]
    fields = _fields(filed["preview"])
    assert "unmatched" not in fields or f"#{second.id}" not in fields["unmatched"]["value"]


def test_finding_6_a_long_joined_label_can_be_pointed_elsewhere_by_its_key(db, s):
    parts = ["A" * 120, "B" * 120]
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id,
                                  [{"category": parts, "subject_id": s["chf"].id}])
    (m,) = db.get_bank_category_subjects(s["bank"].id)
    assert len(m["category_label"]) > 120
    db.set_bank_category_subjects(s["bank"].id, s["exam"].id,
                                  [{"category_key": m["category_key"], "subject_id": s["htn"].id}])
    (m,) = db.get_bank_category_subjects(s["bank"].id)
    assert m["subject_id"] == s["htn"].id and m["category_label"] == " \u203a ".join(parts)



def test_round_4_the_notice_keeps_the_sessions_date_and_counts_what_is_skipped(db, s):
    """Round-4 review: the notice's accept day must not replace the Session
    field's date, and it counts the rows still marked Skip -- none left, no
    notice."""
    block = _five_rows(s)
    _accept(db, s, block)
    db.execute("UPDATE assistant_proposals SET applied_at = '2001-02-03 12:00:00'")
    again = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block))
    fields = _fields(again["preview"])
    session = db.get_review_session(s["logged"].id)
    assert str(session.date_encountered) in fields["session"]["value"]
    assert "2001-02-0" not in fields["session"]["value"]
    assert "its 5 rows are marked Skip" in fields["same_block"]["value"]
    assert "2001-02-0" in fields["same_block"]["value"]
    choose = _card_choices(again, r1={"action": "log"}, r2={"action": "log"})
    db.apply_proposals([again["proposal_id"]], edits={again["proposal_id"]: {
        **_confirm(), "choices": choose}})
    stored = db._proposal_row(again["proposal_id"])
    card = db._describe(stored)
    notice = {f["key"]: f for f in card["fields"]}.get("same_block")
    assert notice and "its 3 rows are marked Skip" in notice["value"], card
    everything = _card_choices(again, **{f"r{i}": {"action": "log"} for i in range(1, 6)})
    third = db.create_proposal(BLOCK_RESULTS_OP, _payload(s, rows=block))
    db.apply_proposals([third["proposal_id"]], edits={third["proposal_id"]: {
        **_confirm(), "choices": everything}})
    card = db._describe(db._proposal_row(third["proposal_id"]))
    assert "same_block" not in {f["key"] for f in card["fields"]}
