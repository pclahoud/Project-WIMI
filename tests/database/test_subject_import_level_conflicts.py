"""#1159 Wave 2: an implied level that differs is a conflict, never a re-level.

Owner, #1159 decision 3, on re-importing a file with no ``level_type``:
*"Bring it up as a conflict for users/agents to address."* A subject the
exam already has, whose level the file only implies by its position, and
which differs from the level it has now, is neither silently re-levelled
(what the importer did until this wave) nor silently kept. It is listed in
``plan['level_conflicts']`` and **the database apply refuses until each is
answered** ``keep`` or ``file``, so the tree editor's import cannot settle
it quietly (the plan's contradiction 7).

A level the file writes out is not a conflict and still updates the
subject, as before.
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.exceptions import ValidationError

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def exam(db):
    return db.create_exam_context(exam_name="Step 1", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Detail"])


def _tree():
    """Implied levels: Cardio System, Heart Topic, Valves Detail."""
    return [{"name": "Cardio", "id": "c", "children": [
        {"name": "Heart", "id": "h", "children": [
            {"name": "Valves", "id": "v"}]}]}]


def _id(db, name):
    return db.fetchone("SELECT id FROM subject_nodes WHERE name = ? AND status = 'active'",
                       (name,))["id"]


def _level(db, name):
    return db.fetchone("SELECT level_type FROM subject_nodes WHERE name = ? "
                       "AND status = 'active'", (name,))["level_type"]


def _relevel(db, name, level):
    with db.transaction():
        db.execute("UPDATE subject_nodes SET level_type = ? WHERE id = ?",
                   (level, _id(db, name)))


def _seeded(db, exam):
    db.apply_subject_import(exam.id, _tree())
    _relevel(db, "Heart", "Subtopic")
    _relevel(db, "Valves", "Valve")


# -- what counts as a conflict ------------------------------------------------

def test_an_implied_level_that_differs_is_a_conflict_not_a_change(db, exam):
    _seeded(db, exam)

    plan = db.plan_subject_import(exam.id, _tree())

    assert [(c["name"], c["current"], c["from_file"])
            for c in plan["level_conflicts"]] == [
        ("Heart", "Subtopic", "Topic"), ("Valves", "Valve", "Detail")]
    conflict = plan["level_conflicts"][0]
    assert conflict["subject_id"] == _id(db, "Heart")
    assert conflict["path"] == ["Cardio", "Heart"]
    assert conflict["axis"] is None
    assert plan["counts"]["level_conflicts"] == 2
    # Not a change: the subjects are otherwise as the file says.
    assert plan["counts"]["updated"] == 0
    assert all("level_type" not in u["changes"] for u in plan["updated"])


def test_a_level_the_file_writes_still_updates_silently(db, exam):
    _seeded(db, exam)
    tree = _tree()
    tree[0]["children"][0]["level_type"] = "Topic"

    plan = db.plan_subject_import(exam.id, tree)

    assert [c["name"] for c in plan["level_conflicts"]] == ["Valves"]
    updated = {u["name"]: u["changes"] for u in plan["updated"]}
    assert updated["Heart"]["level_type"] == ["Subtopic", "Topic"]


def test_equal_levels_case_aside_make_no_conflict(db, exam):
    db.apply_subject_import(exam.id, _tree())
    _relevel(db, "Heart", "topic")

    plan = db.plan_subject_import(exam.id, _tree())

    assert plan["level_conflicts"] == []
    assert plan["counts"]["level_conflicts"] == 0


def test_a_new_subject_is_never_a_conflict(db, exam):
    plan = db.plan_subject_import(exam.id, _tree())
    assert plan["level_conflicts"] == []


# -- the apply ----------------------------------------------------------------

def test_the_apply_refuses_unanswered_conflicts_with_nothing_written(db, exam):
    """Mutation: let the apply run without answers (a silent keep) and the
    renamed subject below is written."""
    _seeded(db, exam)
    tree = _tree()
    tree[0]["name"] = "Cardiology"

    with pytest.raises(ValidationError, match="2 subjects' levels differ"):
        db.apply_subject_import(exam.id, tree)

    assert db.fetchone("SELECT 1 FROM subject_nodes WHERE name = 'Cardiology'") is None
    assert _level(db, "Heart") == "Subtopic"


def test_a_partial_answer_is_refused_naming_the_count(db, exam):
    _seeded(db, exam)
    with pytest.raises(ValidationError, match="1 subject's level differs"):
        db.apply_subject_import(exam.id, _tree(),
                                level_resolutions={_id(db, "Heart"): "keep"})
    assert _level(db, "Heart") == "Subtopic"


def test_file_relevels_and_keep_does_not(db, exam):
    """Mutation: write every conflict regardless of its answer (a silent
    overwrite) and the kept subject below moves."""
    _seeded(db, exam)
    heart, valves = _id(db, "Heart"), _id(db, "Valves")

    result = db.apply_subject_import(
        exam.id, _tree(), level_resolutions={str(heart): "file", valves: "keep"})

    assert _level(db, "Heart") == "Topic"
    assert _level(db, "Valves") == "Valve"
    assert heart in result["updated_ids"] and valves not in result["updated_ids"]


def test_answering_all_one_way(db, exam):
    _seeded(db, exam)
    db.apply_subject_import(exam.id, _tree(), level_resolutions={
        _id(db, "Heart"): "file", _id(db, "Valves"): "file"})
    assert (_level(db, "Heart"), _level(db, "Valves")) == ("Topic", "Detail")
    # Answered and applied: a second import has nothing left to ask.
    assert db.plan_subject_import(exam.id, _tree())["level_conflicts"] == []


def test_a_bad_answer_or_a_stray_subject_is_refused(db, exam):
    _seeded(db, exam)
    heart, valves = _id(db, "Heart"), _id(db, "Valves")
    cardio = _id(db, "Cardio")
    with pytest.raises(ValidationError, match='must be "keep" or "file"'):
        db.apply_subject_import(exam.id, _tree(),
                                level_resolutions={heart: "maybe", valves: "keep"})
    with pytest.raises(ValidationError, match="does not change"):
        db.apply_subject_import(exam.id, _tree(), level_resolutions={
            heart: "keep", valves: "keep", cardio: "file"})
    assert _level(db, "Heart") == "Subtopic"


def test_answers_are_not_part_of_the_plan(db, exam):
    """The plan (and so an assistant proposal's digest) is the same whatever
    the answers; they ride beside it, never inside it."""
    from database.proposal_ops import digest
    _seeded(db, exam)
    first = db.plan_subject_import(exam.id, _tree())
    second = db.plan_subject_import(exam.id, _tree())
    assert digest(first) == digest(second)
    assert "level_resolutions" not in first


# -- whole exam ---------------------------------------------------------------

def _whole():
    return {"dimensions": [
        {"name": "System", "id": "sys", "root_nodes": [
            {"name": "Cardio", "id": "s-c", "children": [{"name": "Heart", "id": "s-h"}]}]},
        {"name": "Task", "id": "task", "root_nodes": [
            {"name": "Diagnosis", "id": "t-d", "children": [{"name": "Ddx", "id": "t-x"}]}]},
    ]}


def test_whole_exam_conflicts_pool_across_axes(db, exam):
    db.apply_whole_exam_import(exam.id, _whole()["dimensions"])
    _relevel(db, "Heart", "Organ")
    _relevel(db, "Ddx", "Step")

    plan = db.plan_whole_exam_import(exam.id, _whole()["dimensions"])

    assert sorted((c["axis"], c["name"]) for c in plan["level_conflicts"]) == [
        ("System", "Heart"), ("Task", "Ddx")]
    assert plan["counts"]["level_conflicts"] == 2

    with pytest.raises(ValidationError, match="2 subjects' levels differ"):
        db.apply_whole_exam_import(exam.id, _whole()["dimensions"])
    assert _level(db, "Heart") == "Organ"

    db.apply_whole_exam_import(exam.id, _whole()["dimensions"], level_resolutions={
        _id(db, "Heart"): "file", _id(db, "Ddx"): "keep"})
    assert (_level(db, "Heart"), _level(db, "Ddx")) == ("Topic", "Step")
