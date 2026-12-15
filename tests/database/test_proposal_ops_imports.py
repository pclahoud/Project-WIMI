"""#984 Wave 4: import proposals (design item 4; #67, #241, #605).

The proposal stores the request; the card runs the planner; the apply
re-plans and compares. Risk is read from counts and dimensions_removed,
never from warnings -- an axis removal is never a warning. The first-axis
question is asked on the card and never answered by the assistant.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops_content import register_all
from database.proposal_ops_imports import plan_for, risk_lines

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _exam(db, name="Step 2"):
    return db.create_exam_context(exam_name=name, exam_description="",
                                  hierarchy_levels=["System", "Topic"])


def _axis(name, ident, roots):
    return {"name": name, "id": ident,
            "root_nodes": [{"name": r, "id": f"{ident}-{r}", "weight": {"low": 40, "high": 60}}
                           for r in roots]}


def _whole(*axes):
    return {"dimensions": list(axes)}


def _fields(filed):
    return {f["key"]: f for f in filed["preview"]["fields"]}


def test_filing_stores_the_request_and_imports_nothing(db):
    exam = _exam(db)
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id,
                                                   "file": {"root_nodes": [{"name": "Cardio"}]}})
    assert db.fetchone("SELECT 1 FROM subject_nodes") is None
    stored = json.loads(db.fetchone("SELECT payload_json FROM assistant_proposals")["payload_json"])
    assert stored["request"]["root_nodes"] == [{"name": "Cardio"}]
    assert "plan" not in stored and "file" not in stored
    db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT name FROM subject_nodes")["name"] == "Cardio"


def test_an_empty_file_or_empty_dimensions_removes_nothing(db):
    exam = _exam(db)
    db.create_subject_node(exam_context=exam.exam_name, name="Kept", level_type="System")
    for body in ({"root_nodes": []}, {"dimensions": []}):
        filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": body})
        db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT status FROM subject_nodes WHERE name = 'Kept'")["status"] == "active"


def test_a_one_axis_proposal_plans_identically_to_the_bridge_preview(db):
    exam = _exam(db)
    file = _whole(_axis("System", "sys", ["Cardio", "Renal"]))
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": file})
    payload = json.loads(db.fetchone("SELECT payload_json FROM assistant_proposals")["payload_json"])
    plan = plan_for(db, payload)
    bridge = DatabaseBridge(master_db=None, user_db=db)
    preview = json.loads(bridge.previewSubjectHierarchyImport(exam.id, json.dumps(file)))["data"]
    assert plan["counts"] == preview["counts"]
    assert plan["dimensions_removed"] == preview["dimensions_removed"]
    assert [a["coverage"] for a in plan["axes"]] == [a["coverage"] for a in preview["axes"]]
    assert _fields(filed)["added"]["value"] == preview["counts"]["added"]


def test_risk_comes_from_counts_and_dimensions_removed_never_warnings(db):
    """An axis removal is never in plan['warnings'] (measured 2026-10-07).
    Mutation check: read warnings in risk_lines and the archive goes unsaid."""
    exam = _exam(db)
    three = _whole(_axis("System", "sys", ["Cardio"]), _axis("Task", "task", ["Diagnosis"]),
                   _axis("Discipline", "disc", ["Path"]))
    first = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": three})
    db.apply_proposals([first["proposal_id"]])
    one = _whole(_axis("System", "sys", ["Cardio"]))
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": one})
    payload = json.loads(db.fetchone(
        "SELECT payload_json FROM assistant_proposals WHERE id = ?",
        (filed["proposal_id"],))["payload_json"])
    plan = plan_for(db, payload)
    assert not any("Task" in w or "Discipline" in w for w in plan["warnings"])
    lines = risk_lines(plan)
    assert any("Task" in line for line in lines) and any("Discipline" in line for line in lines)
    assert "Task" in _fields(filed)["risk"]["value"]
    assert "archives things" in filed["preview"]["sentence"]


def test_the_first_axis_question_is_asked_on_the_card(db):
    exam = _exam(db)
    db.create_subject_node(exam_context=exam.exam_name, name="Old root", level_type="System")
    file = _whole(_axis("System", "sys", ["Cardio"]))
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": file})
    question = _fields(filed)["first_axis_choice"]
    assert question["kind"] == "choice" and question["editable"]
    assert question["value"] == ""
    assert {o["value"] for o in question["options"]} >= {"", "aside", "move:0"}
    with pytest.raises(ProposalError, match="Choose what happens"):
        db.apply_proposals([filed["proposal_id"]],
                           edits={filed["proposal_id"]: {"first_axis_choice": ""}})
    with pytest.raises(ProposalError, match="Choose what happens"):
        db.apply_proposals([filed["proposal_id"]])  # no answer at all
    assert db.fetchone("SELECT status FROM assistant_proposals WHERE id = ?",
                       (filed["proposal_id"],))["status"] == "pending"
    db.apply_proposals([filed["proposal_id"]],
                       edits={filed["proposal_id"]: {"first_axis_choice": "move:0"}})
    old = db.fetchone("SELECT dimension_id FROM subject_nodes WHERE name = 'Old root'")
    assert old["dimension_id"] is not None


def test_the_assistant_cannot_answer_the_first_axis_question(db):
    """The tool takes no such argument; a payload that names one at filing
    is still only ever the student's answer from the card."""
    import inspect
    from mcp_tools import propose_content
    source = inspect.getsource(propose_content.register)
    assert "first_axis_choice" not in source and "existing_subjects" not in source


def test_an_import_apply_refuses_a_plan_that_moved(db):
    exam = _exam(db)
    op = proposal_ops.get("import.subjects")
    payload = op.validate(db, {"exam_context_id": exam.id,
                               "file": {"root_nodes": [{"name": "Cardio"}]}})
    db.create_subject_node(exam_context=exam.exam_name, name="Cardio", level_type="System")
    with pytest.raises(Exception, match="changed since"):
        op.apply(db, payload, None)


def test_undoing_an_import_archives_what_it_added(db):
    exam = _exam(db)
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id,
                                                   "file": {"root_nodes": [{"name": "Cardio"}]}})
    db.apply_proposals([filed["proposal_id"]])
    outcome = db.undo_assistant_batch(filed["batch_id"])
    assert db.fetchone("SELECT status FROM subject_nodes WHERE name = 'Cardio'")["status"] == "archived"
    assert "Archived panel" in outcome["message"]


def test_undoing_a_first_axis_import_keeps_the_students_own_subjects(db):
    """#605: the student's answer moved Old root into the new axis.
    Archiving that axis on undo would archive Old root with it."""
    exam = _exam(db)
    db.create_subject_node(exam_context=exam.exam_name, name="Old root", level_type="System")
    file = _whole(_axis("System", "sys", ["Cardio"]))
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": file})
    db.apply_proposals([filed["proposal_id"]],
                       edits={filed["proposal_id"]: {"first_axis_choice": "move:0"}})
    outcome = db.undo_assistant_batch(filed["batch_id"])
    assert db.fetchone("SELECT status FROM subject_nodes WHERE name = 'Old root'")[
        "status"] == "active"
    assert db.fetchone("SELECT status FROM subject_nodes WHERE name = 'Cardio'")[
        "status"] == "archived"
    assert "stays" in outcome["message"]
    assert "stay where they are" not in outcome["message"]


def test_the_card_says_when_the_file_was_written_for_another_exam(db):
    exam = _exam(db)
    filed = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id,
        "file": {"exam_context": {"name": "Step 1"}, "root_nodes": [{"name": "Cardio"}]}})
    assert "Step 1" in _fields(filed)["file_exam"]["value"]
    assert "different exam" in filed["preview"]["sentence"]
    same = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id,
        "file": {"exam_context": {"name": "Step 2"}, "root_nodes": [{"name": "Renal"}]}})
    assert "different exam" not in same["preview"]["sentence"]


def test_accept_the_rest_leaves_an_unanswered_import_waiting(db):
    exam = _exam(db)
    db.create_subject_node(exam_context=exam.exam_name, name="Old root", level_type="System")
    other = _exam(db, "Step 3")
    imp = db.create_proposal("import.subjects", {"exam_context_id": exam.id,
                                                 "file": _whole(_axis("System", "sys", ["Cardio"]))})
    sub = db.create_proposal("subject.create", {"exam_context_id": other.id, "name": "Lone"},
                             batch_id=imp["batch_id"])
    outcome = db.accept_rest_of_batch(imp["batch_id"])
    assert outcome["applied"] == [sub["proposal_id"]]
    assert [w["id"] for w in outcome["waiting"]] == [imp["proposal_id"]]


# -- #1159 Wave 1: the outline's levels join the exam's list -------------------

def _levels(db, exam):
    return [lvl.level_name for lvl in db.get_hierarchy_levels(exam.id)]


def test_1159_an_import_goes_stale_when_the_level_list_changes(db):
    """The plan carries the whole list it was planned against (``levels``),
    so the digest moves with it. Kills leaving ``levels`` out of the plan."""
    exam = _exam(db)
    op = proposal_ops.get("import.subjects")
    payload = op.validate(db, {"exam_context_id": exam.id,
                               "file": {"root_nodes": [{"name": "Cardio"}]}})
    current = db.get_hierarchy_levels(exam.id)
    db.sync_hierarchy_levels(exam.id, [{"id": current[0].id, "name": "System"},
                                       {"id": None, "name": "Category"},
                                       {"id": current[1].id, "name": "Topic"}])
    with pytest.raises(Exception, match="changed since"):
        op.apply(db, payload, None)


def test_1159_the_card_names_the_levels_the_import_adds(db):
    exam = _exam(db)
    filed = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id,
        "file": {"root_nodes": [{"name": "Cardio", "children": [
            {"name": "Valves", "level_type": "Cusp"}]}]}})
    assert _fields(filed)["levels"]["value"] == "Cusp (after System)"
    assert _levels(db, exam) == ["System", "Topic"]  # filing writes nothing
    db.apply_proposals([filed["proposal_id"]])
    assert _levels(db, exam) == ["System", "Cusp", "Topic"]


def test_1159_undoing_an_import_leaves_the_levels_it_added_and_says_so(db):
    exam = _exam(db)
    filed = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id,
        "file": {"root_nodes": [{"name": "Cardio", "children": [
            {"name": "Valves", "level_type": "Cusp"}]}]}})
    db.apply_proposals([filed["proposal_id"]])
    outcome = db.undo_assistant_batch(filed["batch_id"])
    assert db.fetchone("SELECT status FROM subject_nodes WHERE name = 'Valves'")["status"] == "archived"
    assert _levels(db, exam) == ["System", "Cusp", "Topic"]
    assert "The level the import added to the exam's list stays: Cusp." in outcome["message"]


# -- #1159 Wave 2: level conflicts are the assistant's or the student's -------
#
# Owner, decision 3: a level the file only implies by position, differing from
# the one an existing subject has, is "a conflict for users/agents to address".

_TREE = {"root_nodes": [{"name": "Cardio", "id": "c", "children": [
    {"name": "Heart", "id": "h"}, {"name": "Lungs", "id": "l"}]}]}


def _conflicted(db):
    """An exam whose Heart and Lungs are at levels the file does not imply."""
    exam = _exam(db)
    db.apply_subject_import(exam.id, _TREE["root_nodes"])
    ids = {}
    for name, level in (("Heart", "Organ"), ("Lungs", "Organ")):
        ids[name] = db.fetchone("SELECT id FROM subject_nodes WHERE name = ?", (name,))["id"]
        with db.transaction():
            db.execute("UPDATE subject_nodes SET level_type = ? WHERE id = ?",
                       (level, ids[name]))
    return exam, ids


def _level(db, node_id):
    return db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                       (node_id,))["level_type"]


def _status(db, proposal_id):
    return db.fetchone("SELECT status FROM assistant_proposals WHERE id = ?",
                       (proposal_id,))["status"]


def test_1159_filing_without_level_conflicts_is_refused_listing_them(db):
    exam, ids = _conflicted(db)
    with pytest.raises(ProposalError) as refused:
        db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": _TREE})
    text = str(refused.value)
    assert text.startswith("Nothing was imported. 2 subjects already have a level")
    assert f"'Heart' (id {ids['Heart']}) is 'Organ' now, the file gives 'Topic'" in text
    assert "level_conflicts: 'keep', 'file'" in text and "'ask'" in text
    assert db.fetchone("SELECT 1 FROM assistant_proposals") is None


def test_1159_a_refusal_names_twenty_and_the_total(db):
    from database.proposal_ops_imports import _levels_refusal
    conflicts = [{"subject_id": i, "name": f"S{i}", "current": "A", "from_file": "B"}
                 for i in range(25)]
    text = _levels_refusal(conflicts)
    assert "'S19'" in text and "'S20'" not in text and "and 5 more" in text
    assert "25 subjects" in text


def test_1159_a_map_that_misses_one_or_names_a_stranger_is_refused(db):
    exam, ids = _conflicted(db)
    with pytest.raises(ProposalError, match="leaves some unanswered. 1 subject"):
        db.create_proposal("import.subjects", {
            "exam_context_id": exam.id, "file": _TREE,
            "level_conflicts": {str(ids["Heart"]): "keep"}})
    cardio = db.fetchone("SELECT id FROM subject_nodes WHERE name = 'Cardio'")["id"]
    with pytest.raises(ProposalError, match=f"names subject {cardio}, whose level"):
        db.create_proposal("import.subjects", {
            "exam_context_id": exam.id, "file": _TREE,
            "level_conflicts": {str(ids["Heart"]): "keep", str(ids["Lungs"]): "keep",
                                str(cardio): "file"}})
    with pytest.raises(ProposalError, match="must be 'keep' or 'file'"):
        db.create_proposal("import.subjects", {
            "exam_context_id": exam.id, "file": _TREE,
            "level_conflicts": {str(ids["Heart"]): "keep", str(ids["Lungs"]): "later"}})


def test_1159_keep_file_and_a_map_apply_at_once(db):
    exam, ids = _conflicted(db)
    keep = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": _TREE,
                                                  "level_conflicts": "keep"})
    assert "The assistant chose: Keep every current level" in \
        _fields(keep)["level_conflicts"]["value"]
    assert db.apply_direct(keep["proposal_id"])["status"] == "applied"
    assert (_level(db, ids["Heart"]), _level(db, ids["Lungs"])) == ("Organ", "Organ")

    mixed = db.create_proposal("import.subjects", {
        "exam_context_id": exam.id, "file": _TREE,
        "level_conflicts": {str(ids["Heart"]): "file", str(ids["Lungs"]): "keep"}})
    assert db.apply_direct(mixed["proposal_id"])["status"] == "applied"
    assert (_level(db, ids["Heart"]), _level(db, ids["Lungs"])) == ("Topic", "Organ")


def test_1159_ask_files_and_stays_pending_until_answered(db):
    """Mutation: return early from ``_ready`` and the import applies with
    nobody having answered."""
    exam, ids = _conflicted(db)
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": _TREE,
                                                   "level_conflicts": "ask"})
    fields = _fields(filed)
    everyone = fields["level_conflicts_all"]
    assert everyone["kind"] == "choice" and everyone["editable"] and everyone["value"] == ""
    one = fields[f"level_conflict.{ids['Heart']}"]
    assert one["editable"] and one["value"] == ""
    assert [o["label"] for o in one["options"]] == ["Choose...", 'Keep "Organ"', 'Take "Topic"']

    outcome = db.apply_direct(filed["proposal_id"])
    assert outcome["status"] == "pending"
    assert "keep its level or take the file's" in outcome["error"]
    assert _status(db, filed["proposal_id"]) == "pending"
    assert _level(db, ids["Heart"]) == "Organ"

    # Half answered: still waiting.
    with pytest.raises(ProposalError, match="keep its level or take the file's"):
        db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
            f"level_conflict.{ids['Heart']}": "file"}})
    assert _status(db, filed["proposal_id"]) == "pending"


def test_1159_the_students_answers_on_the_card_are_folded_and_applied(db):
    exam, ids = _conflicted(db)
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": _TREE,
                                                   "level_conflicts": "ask"})
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        f"level_conflict.{ids['Heart']}": "file",
        f"level_conflict.{ids['Lungs']}": "keep"}})
    assert (_level(db, ids["Heart"]), _level(db, ids["Lungs"])) == ("Topic", "Organ")
    assert _status(db, filed["proposal_id"]) == "applied"


def test_1159_the_card_answers_all_at_once(db):
    exam, ids = _conflicted(db)
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": _TREE,
                                                   "level_conflicts": "ask"})
    db.apply_proposals([filed["proposal_id"]], edits={filed["proposal_id"]: {
        "level_conflicts_all": "file"}})
    assert (_level(db, ids["Heart"]), _level(db, ids["Lungs"])) == ("Topic", "Topic")


def test_1159_an_import_with_no_conflict_ignores_a_spare_answer(db):
    """'ask' when unsure costs nothing on a file that raises none."""
    exam = _exam(db)
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": _TREE,
                                                   "level_conflicts": "ask"})
    assert db.apply_direct(filed["proposal_id"])["status"] == "applied"
    assert "level_conflicts" not in _fields(filed)


def test_1159_ask_into_a_proposed_exam_is_harmless_and_a_map_is_refused(db):
    """A new exam has no subjects, so nothing can conflict: the 'ask' the
    tool recommends when unsure files; a map naming subjects is refused."""
    exam = db.create_proposal("exams.create_exam", {"exam_name": "Shelf",
                                                    "hierarchy_levels": ["System", "Topic"]})
    on = {"batch_id": exam["batch_id"], "depends_on_proposal_id": exam["proposal_id"]}
    filed = db.create_proposal("import.subjects", {
        "exam_proposal_id": exam["proposal_id"], "file": _TREE,
        "level_conflicts": "ask"}, **on)
    assert filed["proposal_id"]
    with pytest.raises(ProposalError, match="no level can conflict"):
        db.create_proposal("import.subjects", {
            "exam_proposal_id": exam["proposal_id"], "file": _TREE,
            "level_conflicts": {"1": "keep"}}, **on)
    db.accept_rest_of_batch(exam["batch_id"])
    assert db.fetchone("SELECT 1 FROM subject_nodes WHERE name = 'Heart'") is not None


def test_1159_the_first_axis_question_is_unchanged_beside_level_conflicts(db):
    """The level answer is the assistant's; the first-axis one stays the
    student's, and both are asked on one card."""
    exam = _exam(db)
    db.create_subject_node(exam_context=exam.exam_name, name="Old root", level_type="System")
    file = _whole(_axis("System", "sys", ["Cardio"]))
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": file,
                                                   "level_conflicts": "keep"})
    assert _fields(filed)["first_axis_choice"]["value"] == ""
    with pytest.raises(ProposalError, match="Choose what happens"):
        db.apply_proposals([filed["proposal_id"]])
    db.apply_proposals([filed["proposal_id"]],
                       edits={filed["proposal_id"]: {"first_axis_choice": "move:0"}})
    assert db.fetchone("SELECT dimension_id FROM subject_nodes WHERE name = 'Old root'")[
        "dimension_id"] is not None
