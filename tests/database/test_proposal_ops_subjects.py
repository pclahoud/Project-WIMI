"""#984 Wave 4: subject proposals (design items 3, 4).

Create, rename, move, add or remove a parent (#1162), archive, restore, aliases
and relations, each through
the tree editor's or the deep dive's own method, each with its undo. An
archive's apply re-plans and refuses when the plan moved since; a relation
is written as origin='user' with the confirmed reason.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError, ValidationError
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    return seed(db)


def _status(db, node_id):
    return db.fetchone("SELECT status FROM subject_nodes WHERE id = ?", (node_id,))["status"]


def test_create_derives_the_level_and_undo_archives(db, s):
    filed = db.create_proposal("subject.create", {"exam_context_id": s["exam"].id,
                                                  "name": "Afterload", "parent_id": s["chf"].id})
    assert db.fetchone("SELECT 1 FROM subject_nodes WHERE name = 'Afterload'") is None
    db.apply_proposals([filed["proposal_id"]])
    node = db.fetchone("SELECT * FROM subject_nodes WHERE name = 'Afterload'")
    assert node["level_type"] == "Subtopic"
    assert db.get_edges_for_child(node["id"])[0]["parent_id"] == s["chf"].id
    outcome = db.undo_assistant_batch(filed["batch_id"])
    assert _status(db, node["id"]) == "archived"
    assert "Archived subjects panel" in outcome["message"]


def test_rename_and_undo(db, s):
    filed = db.create_proposal("subject.rename", {"subject_id": s["chf"].id,
                                                  "name": "Heart failure"})
    db.apply_proposals([filed["proposal_id"]])
    assert db.get_subject_node(s["chf"].id).name == "Heart failure"
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_subject_node(s["chf"].id).name == "CHF"


def test_move_refiles_entries_and_undo_moves_back(db, s):
    entry = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                     correct_answer="B", primary_subject_ids=[s["chf"].id])
    db.set_entry_primary_parent(entry.id, s["chf"].id, s["cardio"].id)
    filed = db.create_proposal("subject.move", {"subject_id": s["chf"].id,
                                                "new_parent_id": s["renal"].id})
    db.apply_proposals([filed["proposal_id"]])
    assert [e["parent_id"] for e in db.get_edges_for_child(s["chf"].id)] == [s["renal"].id]
    ctx = db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings"
                      " WHERE question_entry_id = ?", (entry.id,))["primary_parent_id"]
    assert ctx == s["renal"].id
    db.undo_assistant_batch(filed["batch_id"])
    assert [e["parent_id"] for e in db.get_edges_for_child(s["chf"].id)] == [s["cardio"].id]


def test_a_move_that_makes_a_cycle_is_refused(db, s):
    with pytest.raises(ProposalError, match="inside"):
        db.create_proposal("subject.move", {"subject_id": s["cardio"].id,
                                            "new_parent_id": s["htn"].id})


def test_archive_and_restore_round_trip(db, s):
    archive = db.create_proposal("subject.archive", {"subject_id": s["chf"].id})
    db.apply_proposals([archive["proposal_id"]])
    assert _status(db, s["chf"].id) == "archived"
    batch_id = db.fetchone("SELECT deleted_batch_id FROM subject_nodes WHERE id = ?",
                           (s["chf"].id,))["deleted_batch_id"]
    restore = db.create_proposal("subject.restore", {"batch_id": batch_id})
    db.apply_proposals([restore["proposal_id"]])
    assert _status(db, s["chf"].id) == "active"
    db.undo_assistant_batch(restore["batch_id"])
    assert _status(db, s["chf"].id) == "archived"


def test_undoing_an_archive_goes_through_restore(db, s):
    archive = db.create_proposal("subject.archive", {"subject_id": s["chf"].id})
    db.apply_proposals([archive["proposal_id"]])
    db.undo_assistant_batch(archive["batch_id"])
    assert _status(db, s["chf"].id) == "active"


def test_an_archive_apply_replans_and_refuses_a_moved_plan(db, s):
    """Mutation check: apply an archive without the digest check and this
    archives a plan the student never saw."""
    op = proposal_ops.get("subject.archive")
    payload = op.validate(db, {"subject_id": s["cardio"].id})
    db.create_subject_node(exam_context=s["exam"].exam_name, name="New child",
                           level_type="Topic", parent_id=s["cardio"].id)
    with pytest.raises(ValidationError, match="changed since"):
        op.apply(db, payload, None)
    assert _status(db, s["cardio"].id) == "active"


def test_an_archive_is_stale_once_its_plan_moves(db, s):
    archive = db.create_proposal("subject.archive", {"subject_id": s["cardio"].id})
    db.create_subject_node(exam_context=s["exam"].exam_name, name="New child",
                           level_type="Topic", parent_id=s["cardio"].id)
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([archive["proposal_id"]])


def test_alias_and_undo(db, s):
    filed = db.create_proposal("alias.create", {"subject_id": s["htn"].id,
                                                "alias_name": "High blood pressure"})
    db.apply_proposals([filed["proposal_id"]])
    assert [a.alias_name for a in db.get_aliases_for_subject(s["htn"].id)] == ["High blood pressure"]
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_aliases_for_subject(s["htn"].id) == []


def test_a_relation_is_the_students_with_origin_user(db, s):
    with pytest.raises(ProposalError, match="needs a reason"):
        db.create_proposal("relation.create", {"from_subject_id": s["htn"].id,
                                               "to_subject_id": s["chf"].id, "reason": " "})
    filed = db.create_proposal("relation.create", {"from_subject_id": s["htn"].id,
                                                   "to_subject_id": s["chf"].id,
                                                   "reason": "Pressure overload"})
    reason = [f for f in filed["preview"]["fields"] if f["key"] == "reason"][0]
    assert reason["editable"]
    db.apply_proposals([filed["proposal_id"]],
                       edits={filed["proposal_id"]: {"reason": "Pressure overload, in my words"}})
    row = db.fetchone("SELECT origin, reason, confirmed_at FROM subject_relations")
    assert row["origin"] == "user" and row["reason"] == "Pressure overload, in my words"
    assert row["confirmed_at"] is not None
    db.undo_assistant_batch(filed["batch_id"])
    assert db.fetchone("SELECT 1 FROM subject_relations") is None


def test_moving_off_a_secondary_parent_keeps_the_primary_and_undo_restores_it(db, s):
    """HTN: Cardio primary, Renal secondary. Moving it off Renal must not
    demote Cardio, and undo must leave HTN with exactly one primary."""
    def primaries():
        return {e["parent_id"]: bool(e["is_primary"])
                for e in db.fetchall("SELECT parent_id, is_primary FROM subject_edges"
                                     " WHERE child_id = ?", (s["htn"].id,))}
    assert primaries() == {s["cardio"].id: True, s["renal"].id: False}
    filed = db.create_proposal("subject.move", {"subject_id": s["htn"].id,
                                                "new_parent_id": s["chf"].id,
                                                "from_parent_id": s["renal"].id})
    db.apply_proposals([filed["proposal_id"]])
    assert primaries() == {s["cardio"].id: True, s["chf"].id: False}
    db.undo_assistant_batch(filed["batch_id"])
    assert primaries() == {s["cardio"].id: True, s["renal"].id: False}


def test_undoing_a_relation_that_adopted_an_extraction_keeps_the_row(db, s):
    """#382: the write adopted an extraction that existed before the
    assistant asked. Undo must not delete that row (#390's suppression
    lives on it), and must say why it stayed."""
    entry = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                     correct_answer="B", primary_subject_ids=[s["chf"].id])
    db.create_subject_relation(s["htn"].id, s["chf"].id, "extracted passage",
                               origin="extracted", source_entry_id=entry.id)
    filed = db.create_proposal("relation.create", {"from_subject_id": s["htn"].id,
                                                   "to_subject_id": s["chf"].id,
                                                   "reason": "mine"})
    db.apply_proposals([filed["proposal_id"]])
    outcome = db.undo_assistant_batch(filed["batch_id"])
    rows = db.fetchall("SELECT origin, source_entry_id FROM subject_relations")
    assert [(r["origin"], r["source_entry_id"]) for r in rows] == [("extracted", entry.id)]
    assert "already proposed from one of your entries" in outcome["message"]


# -- #1162 Wave 0: subject.add_parent ------------------------------------------

def _edge(db, parent_id, child_id):
    row = db.fetchone("SELECT * FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                      (parent_id, child_id))
    return dict(row) if row else None


def _ctx(db, entry_id, subject_id):
    return db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings"
                       " WHERE question_entry_id = ? AND subject_node_id = ?",
                       (entry_id, subject_id))["primary_parent_id"]


def _entry_on(db, s, subject_id, parent_id=None):
    entry = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                     correct_answer="B", primary_subject_ids=[subject_id])
    db.set_entry_primary_parent(entry.id, subject_id, parent_id)
    return entry


def _add(db, subject_id, parent_id):
    filed = db.create_proposal("subject.add_parent",
                               {"subject_id": subject_id, "parent_id": parent_id})
    return filed, db.apply_direct(filed["proposal_id"])


def test_adding_a_parent_keeps_the_primary(db, s):
    """Kills ``is_primary=True`` on the new edge."""
    _filed, outcome = _add(db, s["chf"].id, s["renal"].id)
    assert outcome["status"] == "applied"
    assert _edge(db, s["cardio"].id, s["chf"].id)["is_primary"] == 1
    assert _edge(db, s["renal"].id, s["chf"].id)["is_primary"] == 0


def test_the_new_parent_link_has_no_weight(db, s):
    """Kills writing 0.0, or anchoring the new edge (#1162 decision 2)."""
    _add(db, s["chf"].id, s["renal"].id)
    edge = _edge(db, s["renal"].id, s["chf"].id)
    assert edge["relative_weight"] is None
    assert edge["is_anchor"] == 0
    assert edge["weight_source"] == "derived"


def test_the_new_parent_link_gets_no_questions(db, s):
    """0% as on import (#64): a weighted sibling takes the whole budget."""
    htn_renal = _edge(db, s["renal"].id, s["htn"].id)["id"]
    db.update_edge_relative_weight(htn_renal, 40.0)
    _filed, outcome = _add(db, s["chf"].id, s["renal"].id)
    allocation = db.allocate_questions_hamilton(s["renal"].id, 10)
    assert allocation[outcome["result"]["new_edge_id"]] == 0
    assert allocation[htn_renal] == 10


def test_a_top_level_subjects_first_parent_is_its_primary(db, s):
    """Kills a hard-coded ``is_primary=False``."""
    _add(db, s["renal"].id, s["cardio"].id)
    assert _edge(db, s["cardio"].id, s["renal"].id)["is_primary"] == 1


def test_the_card_says_how_many_entries_will_also_count(db, s):
    """The owner's answer on #1162 (comment 15405): entries with no parent
    chosen count under both parents, and the card says how many. Primary
    tags only (owner, on PR #1172): kills counting a secondary tag, which
    shifts no total (#13)."""
    _entry_on(db, s, s["chf"].id, None)
    _entry_on(db, s, s["chf"].id, s["cardio"].id)
    db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                             correct_answer="B", primary_subject_ids=[s["renal"].id],
                             secondary_subject_ids=[s["chf"].id])
    filed = db.create_proposal("subject.add_parent",
                               {"subject_id": s["chf"].id, "parent_id": s["renal"].id})
    fields = {f["key"]: f["value"] for f in filed["preview"]["fields"]}
    assert fields["entries"] == 1
    assert fields["stays"] == "Cardio" and fields["also"] == "Renal"
    assert "counts as 0%" in fields["weight"]


@pytest.mark.parametrize("make, sentence", [
    (lambda db, s: (s["chf"].id, s["chf"].id), "its own parent"),
    (lambda db, s: (s["htn"].id, s["renal"].id), "already under Renal"),
    (lambda db, s: (s["chf"].id, db.create_subject_node(
        exam_context="Step 2", name="Neuro", level_type="System").id), "its own exam"),
    (lambda db, s: (s["cardio"].id, s["htn"].id), "HTN is inside Cardio"),
], ids=["self", "already", "other-exam", "cycle"])
def test_adding_a_parent_is_refused_with_a_sentence(db, s, make, sentence):
    subject_id, parent_id = make(db, s)
    with pytest.raises(ProposalError, match=sentence):
        db.create_proposal("subject.add_parent",
                           {"subject_id": subject_id, "parent_id": parent_id})


def test_a_parent_in_another_axis_is_refused(db, s):
    first = db.create_dimension(s["exam"].id, "System", 1)
    second = db.create_dimension(s["exam"].id, "Task", 2)
    x = db.create_subject_node(exam_context=s["exam"].exam_name, name="X",
                               level_type="System", dimension_id=first)
    y = db.create_subject_node(exam_context=s["exam"].exam_name, name="Y",
                               level_type="System", dimension_id=second)
    with pytest.raises(ProposalError, match="another axis"):
        db.create_proposal("subject.add_parent", {"subject_id": x.id, "parent_id": y.id})


def test_a_cycle_through_an_archived_descendant_is_refused(db, s):
    """#262: the cycle walk sees archived subjects. Lone sits under an
    archived child of CHF, so it is inside CHF."""
    gone = db.create_subject_node(exam_context=s["exam"].exam_name, name="Gone",
                                  level_type="Subtopic", parent_id=s["chf"].id)
    db.delete_subject_subtree(gone.id)
    lone = db.create_subject_node(exam_context=s["exam"].exam_name, name="Lone",
                                  level_type="System")
    db.add_edge(gone.id, lone.id)
    with pytest.raises(ProposalError, match="Lone is inside CHF"):
        db.create_proposal("subject.add_parent",
                           {"subject_id": s["chf"].id, "parent_id": lone.id})


def test_a_cycle_made_after_filing_fails_and_writes_nothing(db, s):
    """The fingerprint sees only the two subjects' own edges; a cycle made
    deeper down is caught by add_edge at apply (plan, risk 2)."""
    a = db.create_subject_node(exam_context=s["exam"].exam_name, name="A",
                               level_type="Subtopic", parent_id=s["chf"].id)
    b = db.create_subject_node(exam_context=s["exam"].exam_name, name="B",
                               level_type="System")
    p = db.create_subject_node(exam_context=s["exam"].exam_name, name="P",
                               level_type="Topic", parent_id=b.id)
    filed = db.create_proposal("subject.add_parent",
                               {"subject_id": s["chf"].id, "parent_id": p.id})
    db.add_edge(a.id, b.id)  # now P is inside CHF
    outcome = db.apply_direct(filed["proposal_id"])
    assert outcome["status"] == "failed"
    assert _edge(db, p.id, s["chf"].id) is None


def test_adding_a_parent_marks_the_parents_and_the_link(db, s):
    _filed, outcome = _add(db, s["chf"].id, s["renal"].id)
    edge_id = outcome["result"]["new_edge_id"]
    assert [(m["target_kind"], m["target_id"], m["field"]) for m in outcome["marks"]] == [
        ("subject", s["chf"].id, "parent"), ("subject_edge", edge_id, None)]


def test_undoing_an_added_parent_removes_the_link(db, s):
    filed, _outcome = _add(db, s["chf"].id, s["renal"].id)
    db.undo_assistant_proposal(filed["proposal_id"])
    assert _edge(db, s["renal"].id, s["chf"].id) is None
    assert _edge(db, s["cardio"].id, s["chf"].id)["is_primary"] == 1


def test_the_inverse_sends_entries_filed_under_the_new_parent_to_the_primary(db, s):
    """remove_edge's own default (#738). Through the store this cannot be
    reached: re-filing an entry moves the applied state, so undo refuses
    (next test). The inverse is checked directly for that reason."""
    entry = _entry_on(db, s, s["chf"].id, None)
    _filed, outcome = _add(db, s["chf"].id, s["renal"].id)
    db.set_entry_primary_parent(entry.id, s["chf"].id, s["renal"].id)
    proposal_ops.get("subject.add_parent").inverse(db, {"had_primary": True},
                                                   outcome["result"])
    assert _ctx(db, entry.id, s["chf"].id) == s["cardio"].id


def test_undoing_an_added_parent_is_refused_once_an_entry_is_filed_under_it(db, s):
    entry = _entry_on(db, s, s["chf"].id, None)
    filed, _outcome = _add(db, s["chf"].id, s["renal"].id)
    db.set_entry_primary_parent(entry.id, s["chf"].id, s["renal"].id)
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(filed["proposal_id"])
    assert _edge(db, s["renal"].id, s["chf"].id) is not None


def test_undoing_an_added_parent_is_refused_once_the_student_weights_it(db, s):
    filed, outcome = _add(db, s["chf"].id, s["renal"].id)
    db.set_explicit_edge_weight(outcome["result"]["new_edge_id"], 25.0, "%", "mine")
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(filed["proposal_id"])
    assert _edge(db, s["renal"].id, s["chf"].id)["relative_weight"] == 25.0


def test_undoing_an_added_parent_is_refused_once_the_student_makes_it_main(db, s):
    """Kills digesting edges the pre-#1170 way (``tuple`` over a dict, the
    column names): a primary flag that moved would be invisible, and undo
    would delete the student's main parent."""
    filed, _outcome = _add(db, s["chf"].id, s["renal"].id)
    db.set_primary_parent(s["chf"].id, s["renal"].id)
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(filed["proposal_id"])
    assert _edge(db, s["renal"].id, s["chf"].id)["is_primary"] == 1


# -- #1162 Wave 0: subject.remove_parent ---------------------------------------

def _remove(db, subject_id, parent_id, **extra):
    return db.create_proposal("subject.remove_parent",
                              {"subject_id": subject_id, "parent_id": parent_id, **extra})


def test_removing_a_parent_asks_first(db, s):
    filed = _remove(db, s["htn"].id, s["renal"].id)
    assert db.apply_direct(filed["proposal_id"])["status"] == "asks_first"
    assert _edge(db, s["renal"].id, s["htn"].id) is not None


def test_accepting_removes_the_link_and_re_files_to_the_primary_by_default(db, s):
    entry = _entry_on(db, s, s["htn"].id, s["renal"].id)
    filed = _remove(db, s["htn"].id, s["renal"].id)
    fields = {f["key"]: f for f in filed["preview"]["fields"]}
    assert fields["entries"]["value"] == 1
    assert fields["entries"]["label"].endswith("moved to Cardio")
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    assert _edge(db, s["renal"].id, s["htn"].id) is None
    assert _ctx(db, entry.id, s["htn"].id) == s["cardio"].id


def test_accepting_re_files_to_the_named_parent(db, s):
    db.add_edge(s["chf"].id, s["htn"].id)
    entry = _entry_on(db, s, s["htn"].id, s["renal"].id)
    filed = _remove(db, s["htn"].id, s["renal"].id, entries_to_parent_id=s["chf"].id)
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    assert _ctx(db, entry.id, s["htn"].id) == s["chf"].id


def test_removing_the_primary_or_the_only_parent_is_refused(db, s):
    with pytest.raises(ProposalError, match="main parent"):
        _remove(db, s["htn"].id, s["cardio"].id)
    lone = db.create_subject_node(exam_context=s["exam"].exam_name, name="Lone",
                                  level_type="System")
    db.add_edge(s["cardio"].id, lone.id, is_primary=False)
    with pytest.raises(ProposalError, match="only parent"):
        _remove(db, lone.id, s["cardio"].id)


def test_a_target_that_is_not_a_remaining_parent_is_refused(db, s):
    with pytest.raises(ProposalError, match="other parents"):
        _remove(db, s["htn"].id, s["renal"].id, entries_to_parent_id=s["chf"].id)


def test_undoing_a_removal_restores_the_link_with_its_weight(db, s):
    edge_id = _edge(db, s["renal"].id, s["htn"].id)["id"]
    db.set_explicit_edge_weight(edge_id, 30.0, "%", "mine")
    filed = _remove(db, s["htn"].id, s["renal"].id)
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    db.undo_assistant_proposal(filed["proposal_id"])
    edge = _edge(db, s["renal"].id, s["htn"].id)
    assert (edge["is_primary"], edge["relative_weight"], edge["is_anchor"],
            edge["weight_source"]) == (0, 30.0, 1, "user_explicit")
    assert _edge(db, s["cardio"].id, s["htn"].id)["is_primary"] == 1


def test_undoing_a_removal_re_files_only_the_entries_it_moved(db, s):
    """Kills re-filing every entry on the subject that sits under the
    target: the one already under Cardio stays there."""
    moved = _entry_on(db, s, s["htn"].id, s["renal"].id)
    stayed = _entry_on(db, s, s["htn"].id, s["cardio"].id)
    filed = _remove(db, s["htn"].id, s["renal"].id)
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    db.undo_assistant_proposal(filed["proposal_id"])
    assert _ctx(db, moved.id, s["htn"].id) == s["renal"].id
    assert _ctx(db, stayed.id, s["htn"].id) == s["cardio"].id


def test_undoing_a_removal_is_refused_once_a_moved_entry_is_re_filed(db, s):
    moved = _entry_on(db, s, s["htn"].id, s["renal"].id)
    filed = _remove(db, s["htn"].id, s["renal"].id)
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    db.set_entry_primary_parent(moved.id, s["htn"].id, None)
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(filed["proposal_id"])
    assert _edge(db, s["renal"].id, s["htn"].id) is None
