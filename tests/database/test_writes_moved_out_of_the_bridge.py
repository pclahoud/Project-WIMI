"""#984 Wave 4, T4.0: writes that lived only in bridge slots now live in the
database layer, so an accepted assistant proposal and the UI share one
method (#15, #67: never a second write path).

The bridge tests for these slots pass unchanged (they were run before and
after the move); these are the database-level contracts, above all that
``set_explicit_edge_weight`` writes the edge and its ``subject_nodes``
mirror in ONE transaction.
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.domains.subject_import import read_import_request
from database.exceptions import ValidationError, WeightValidationError

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def tree(db):
    exam = db.create_exam_context(exam_name="Step 1", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Subtopic"])
    root = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                  level_type="System", exam_weight_low=10,
                                  exam_weight_high=15)
    a = db.create_subject_node(exam_context=exam.exam_name, name="HTN",
                               level_type="Topic", parent_id=root.id)
    b = db.create_subject_node(exam_context=exam.exam_name, name="CHF",
                               level_type="Topic", parent_id=root.id)
    edge_a = db.fetchone("SELECT id FROM subject_edges WHERE child_id = ?", (a.id,))["id"]
    edge_b = db.fetchone("SELECT id FROM subject_edges WHERE child_id = ?", (b.id,))["id"]
    return {"exam": exam, "root": root, "a": a, "b": b,
            "edge_a": edge_a, "edge_b": edge_b}


def _edge(db, edge_id):
    return dict(db.fetchone("SELECT * FROM subject_edges WHERE id = ?", (edge_id,)))


def test_explicit_weight_writes_edge_and_mirror(db, tree):
    result = db.set_explicit_edge_weight(tree["edge_a"], 40, "%", "typed")
    edge = _edge(db, tree["edge_a"])
    assert edge["relative_weight"] == 40 and edge["is_anchor"]
    assert edge["weight_source"] == "user_explicit"
    node = db.fetchone("SELECT relative_weight, weight_source FROM subject_nodes"
                       " WHERE id = ?", (tree["a"].id,))
    assert node["relative_weight"] == 40 and node["weight_source"] == "user_defined"
    assert result["child_id"] == tree["a"].id


def test_a_failing_mirror_rolls_the_edge_back(db, tree):
    """The slot used to commit the edge, then try the mirror and log a
    failure. Now one transaction: the edge must not survive the mirror."""
    before = _edge(db, tree["edge_a"])
    db.execute("CREATE TRIGGER refuse_mirror BEFORE UPDATE OF relative_weight"
               " ON subject_nodes BEGIN SELECT RAISE(ABORT, 'mirror refused'); END")
    with pytest.raises(Exception, match="mirror refused"):
        db.set_explicit_edge_weight(tree["edge_a"], 40, "%")
    assert _edge(db, tree["edge_a"]) == before


def test_explicit_weight_never_touches_siblings(db, tree):
    sibling = _edge(db, tree["edge_b"])
    db.set_explicit_edge_weight(tree["edge_a"], 70, "%")
    assert _edge(db, tree["edge_b"]) == sibling


def test_explicit_weight_refuses_a_bad_unit_and_range(db, tree):
    with pytest.raises(ValidationError, match="unit must be"):
        db.set_explicit_edge_weight(tree["edge_a"], 4, "points")
    with pytest.raises(WeightValidationError):
        db.set_explicit_edge_weight(tree["edge_a"], 140, "%")


def test_weight_range_writes_the_band_and_a_history_row(db, tree):
    db.set_subject_weight_range(tree["root"].id, 12, 18)
    node = db.get_subject_node(tree["root"].id)
    assert (node.exam_weight_low, node.exam_weight_high) == (12, 18)
    history = db.fetchone("SELECT edited_reason FROM subject_node_weights"
                          " WHERE subject_node_id = ? ORDER BY id DESC",
                          (tree["root"].id,))
    assert "12" in history["edited_reason"] and "18" in history["edited_reason"]


def test_weight_range_refuses_low_above_high(db, tree):
    with pytest.raises(WeightValidationError):
        db.set_subject_weight_range(tree["root"].id, 20, 10)


def test_rename_refuses_an_empty_name(db, tree):
    with pytest.raises(ValidationError, match="needs a name"):
        db.rename_subject(tree["a"].id, "   ")
    assert db.rename_subject(tree["a"].id, " Hypertension ").name == "Hypertension"


def test_child_level_is_one_below_the_parent(db, tree):
    assert db.derive_child_level_type(tree["exam"].id, tree["a"].id) == "Subtopic"
    assert db.derive_child_level_type(tree["exam"].id, None) is None


def test_set_entry_primary_parent_sets_and_clears(db, tree):
    session = db.create_review_session(exam_context_id=tree["exam"].id,
                                       total_questions=5, total_incorrect=1)
    entry = db.create_question_entry(review_session_id=session.id,
                                     user_answer="A", correct_answer="B",
                                     primary_subject_ids=[tree["a"].id])
    assert db.set_entry_primary_parent(entry.id, tree["a"].id, tree["root"].id) == 1
    row = db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings"
                      " WHERE question_entry_id = ?", (entry.id,))
    assert row["primary_parent_id"] == tree["root"].id
    db.set_entry_primary_parent(entry.id, tree["a"].id, None)
    row = db.fetchone("SELECT primary_parent_id FROM entry_subject_mappings"
                      " WHERE question_entry_id = ?", (entry.id,))
    assert row["primary_parent_id"] is None


def test_read_import_request_is_pure_and_reads_both_shapes():
    one = read_import_request('{"subjects": [{"name": "A"}], "exam_context": {"name": "X"}}')
    assert one["root_nodes"] == [{"name": "A"}] and one["file_exam_name"] == "X"
    assert not one["declares_dimensions"]
    whole = read_import_request({"dimensions": [], "root_nodes": [{"name": "B"}]})
    assert whole["declares_dimensions"] and whole["dimensions"] == []
    assert read_import_request("[1, 2]")["root_nodes"] == []
