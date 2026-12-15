"""#1023: subjects, aliases and imports built on a proposal in the same batch.

A new exam's outline becomes one batch the student reviews at once: the exam,
its subjects (directly, or through one import file) and their aliases. Each
dependent operation keeps the apply of the form that names an existing row;
only where its ids come from differs.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _exam(db, **over):
    payload = {"exam_name": "Shelf", "hierarchy_levels": ["Discipline", "Topic", "Detail"]}
    payload.update(over)
    return db.create_proposal("exams.create_exam", payload)


def _on(db, op, payload, dep):
    return db.create_proposal(op, payload, batch_id=dep["batch_id"],
                              depends_on_proposal_id=dep["proposal_id"])


def _node(db, name):
    return db.fetchone("SELECT * FROM subject_nodes WHERE name = ?", (name,))


def _status(db, proposal):
    return db.fetchone("SELECT status FROM assistant_proposals WHERE id = ?",
                       (proposal["proposal_id"],))["status"]


# -- subjects and aliases --------------------------------------------------------

def test_a_whole_branch_on_a_new_exam_is_accepted_at_once(db):
    exam = _exam(db)
    root = _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                      "name": "Pharmacology"}, exam)
    child = _on(db, "subject.create", {"parent_proposal_id": root["proposal_id"],
                                       "name": "Beta blockers"}, root)
    alias = _on(db, "alias.create", {"subject_proposal_id": child["proposal_id"],
                                     "alias_name": "BB", "alias_type": "acronym"}, child)
    # The levels come from the proposed exam's own list (#82's rule).
    assert "Discipline" in str(root["preview"]) and "Topic" in str(child["preview"])
    assert "which this batch also proposes" in child["preview"]["sentence"]

    db.accept_rest_of_batch(exam["batch_id"])

    made_root, made_child = _node(db, "Pharmacology"), _node(db, "Beta blockers")
    assert made_root["exam_context"] == made_child["exam_context"] == "Shelf"
    assert (made_root["level_type"], made_child["level_type"]) == ("Discipline", "Topic")
    assert db.get_edges_for_child(made_child["id"])[0]["parent_id"] == made_root["id"]
    row = db.fetchone("SELECT * FROM subject_aliases WHERE alias_name = 'BB'")
    assert row["subject_node_id"] == made_child["id"] and row["alias_type"] == "acronym"
    assert {_status(db, p) for p in (exam, root, child, alias)} == {"applied"}


def test_a_proposed_exams_axis_is_named_and_kept(db):
    exam = _exam(db, dimensions=[{"name": "System"}, {"name": "Task"}])
    with pytest.raises(ProposalError, match="System, Task"):
        _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                   "name": "Renal"}, exam)
    root = _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                      "name": "Renal", "dimension_name": "task"}, exam)
    child = _on(db, "subject.create", {"parent_proposal_id": root["proposal_id"],
                                       "name": "AKI"}, root)
    db.accept_rest_of_batch(exam["batch_id"])
    axis = db.fetchone("SELECT id FROM exam_dimensions WHERE name = 'Task'")["id"]
    assert _node(db, "Renal")["dimension_id"] == axis
    assert _node(db, "AKI")["dimension_id"] == axis


def test_an_axis_name_on_an_exam_without_axes_is_refused(db):
    exam = _exam(db)
    with pytest.raises(ProposalError, match="no axes"):
        _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                   "name": "X", "dimension_name": "System"}, exam)


def test_a_subject_says_where_it_goes_exactly_once(db):
    exam = _exam(db)
    with pytest.raises(ProposalError, match="exactly one"):
        db.create_proposal("subject.create", {"name": "X"})
    with pytest.raises(ProposalError, match="exactly one"):
        db.create_proposal("subject.create", {"name": "X", "exam_context_id": 1,
                                              "exam_proposal_id": exam["proposal_id"]})
    with pytest.raises(ProposalError, match="takes its place from that proposal"):
        _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                   "name": "X", "parent_id": 1}, exam)


def test_building_on_the_wrong_kind_of_proposal_is_refused(db):
    exam = _exam(db)
    with pytest.raises(ProposalError, match="not a proposed subject"):
        _on(db, "subject.create", {"parent_proposal_id": exam["proposal_id"],
                                   "name": "X"}, exam)
    with pytest.raises(ProposalError, match="not a proposed subject"):
        _on(db, "alias.create", {"subject_proposal_id": exam["proposal_id"],
                                 "alias_name": "Y"}, exam)


def test_an_alias_names_its_subject_exactly_once(db):
    with pytest.raises(ProposalError, match="exactly one"):
        db.create_proposal("alias.create", {"alias_name": "Y"})


def test_rejecting_the_exam_fails_everything_built_on_it(db):
    exam = _exam(db)
    root = _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                      "name": "Anatomy"}, exam)
    child = _on(db, "subject.create", {"parent_proposal_id": root["proposal_id"],
                                       "name": "Heart"}, root)
    db.reject_proposal(exam["proposal_id"])
    assert _status(db, root) == "failed" and _status(db, child) == "failed"
    assert _node(db, "Anatomy") is None


def test_a_child_cannot_be_accepted_before_its_parent(db):
    exam = _exam(db)
    root = _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                      "name": "Anatomy"}, exam)
    with pytest.raises(ProposalError, match="first"):
        db.apply_proposals([root["proposal_id"]])
    assert _node(db, "Anatomy") is None


def test_accepting_one_at_a_time_works_too(db):
    exam = _exam(db)
    root = _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                      "name": "Anatomy"}, exam)
    db.apply_proposals([exam["proposal_id"]])
    db.apply_proposals([root["proposal_id"]])
    assert _node(db, "Anatomy")["level_type"] == "Discipline"


def test_a_child_of_a_proposed_subject_on_an_existing_exam(db):
    real = db.create_exam_context(exam_name="Step 1", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    parent = db.create_proposal("subject.create", {"exam_context_id": real.id,
                                                   "name": "Cardio"})
    child = _on(db, "subject.create", {"parent_proposal_id": parent["proposal_id"],
                                       "name": "HTN"}, parent)
    db.accept_rest_of_batch(parent["batch_id"])
    assert _node(db, "HTN")["level_type"] == "Topic"
    assert _node(db, "HTN")["exam_context"] == "Step 1"


def test_undo_archives_what_the_batch_added(db):
    exam = _exam(db)
    root = _on(db, "subject.create", {"exam_proposal_id": exam["proposal_id"],
                                      "name": "Anatomy"}, exam)
    alias = _on(db, "alias.create", {"subject_proposal_id": root["proposal_id"],
                                     "alias_name": "Anat"}, root)
    db.accept_rest_of_batch(exam["batch_id"])
    db.undo_assistant_batch(exam["batch_id"])
    assert _node(db, "Anatomy")["status"] == "archived"
    assert db.fetchone("SELECT 1 FROM subject_aliases WHERE alias_name = 'Anat'") is None
    assert _status(db, alias) == "undone"


# -- an import into a proposed exam -----------------------------------------------

TREE = {"exam_context": "Shelf", "root_nodes": [
    {"name": "Cardiology", "weight": {"low": 20, "high": 25},
     "aliases": [{"name": "Cardio", "type": "colloquial"}], "children": [{"name": "Heart failure"}]},
    {"name": "Renal", "weight": 10},
]}


def test_an_outline_file_fills_a_new_exam_in_one_batch(db):
    exam = _exam(db)
    imp = _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                      "file": TREE}, exam)
    fields = {f["key"]: f["value"] for f in imp["preview"]["fields"]}
    assert fields["added"] == 3
    assert fields["risk"] == "Nothing: the exam is new."
    db.accept_rest_of_batch(exam["batch_id"])
    cardio = _node(db, "Cardiology")
    assert (cardio["exam_weight_low"], cardio["exam_weight_high"]) == (20, 25)
    assert db.get_edges_for_child(_node(db, "Heart failure")["id"])[0]["parent_id"] == cardio["id"]
    assert db.fetchone("SELECT 1 FROM subject_aliases WHERE alias_name = 'Cardio'")


def test_once_the_exam_is_made_the_card_shows_wimis_own_plan(db):
    exam = _exam(db)
    imp = _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                      "file": TREE}, exam)
    db.apply_proposals([exam["proposal_id"]])
    card = next(c for c in db.pending_proposal_cards(["import.subjects"])
                if c["id"] == imp["proposal_id"])
    labels = {f["label"] for f in card["fields"]}
    assert "Subjects added" in labels and "Subjects archived" in labels


def test_an_import_that_would_archive_the_students_own_subject_is_refused(db):
    """Mutation check: drop the additive-only check in the apply and the
    student's own subject, added between the two accepts, is archived."""
    exam = _exam(db)
    imp = _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                      "file": TREE}, exam)
    db.apply_proposals([exam["proposal_id"]])
    db.create_subject_node(exam_context="Shelf", name="Mine", level_type="Discipline")
    with pytest.raises(ProposalError, match="Nothing was imported"):
        db.apply_proposals([imp["proposal_id"]])
    assert _node(db, "Mine")["status"] == "active"
    assert _node(db, "Cardiology") is None


def test_a_whole_exam_file_must_list_every_proposed_axis(db):
    exam = _exam(db, dimensions=[{"name": "System"}, {"name": "Task"}])
    one_axis = {"dimensions": [{"name": "System", "root_nodes": [{"name": "Renal"}]}]}
    with pytest.raises(ProposalError, match="Missing: Task"):
        _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                    "file": one_axis}, exam)
    with pytest.raises(ProposalError, match="whole-exam form"):
        _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                    "file": TREE}, exam)
    both = {"dimensions": [{"name": "System", "root_nodes": [{"name": "Renal"}]},
                           {"name": "Task", "root_nodes": [{"name": "Diagnosis"}]}]}
    imp = _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                      "file": both}, exam)
    db.accept_rest_of_batch(exam["batch_id"])
    assert _status(db, imp) == "applied"
    task = db.fetchone("SELECT id FROM exam_dimensions WHERE name = 'Task'"
                       " AND status = 'active'")["id"]
    assert _node(db, "Diagnosis")["dimension_id"] == task
    # The proposed exam's axes were matched by name, not made twice.
    assert db.fetchone("SELECT COUNT(*) AS n FROM exam_dimensions WHERE status = 'active'")["n"] == 2


def test_an_empty_file_is_refused(db):
    exam = _exam(db)
    with pytest.raises(ProposalError, match="no subjects"):
        _on(db, "import.subjects", {"exam_proposal_id": exam["proposal_id"],
                                    "file": {"root_nodes": []}}, exam)
