"""#984 Wave 4: weight proposals (design items 5, 6; #64, #447).

A single weight leaves its siblings alone; Rebalance siblings is refused on
a top-level subject; a weight batch shows the coverage band an equivalent
import shows, is refused whole by one invalid item, and applies all or
none. Nothing is ever rescaled. A source check keeps every MCP tool off the
node-weight writer and the legacy lock.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from database import UserDatabase
from database.exceptions import ProposalError
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]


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


def _edge(db, child, parent):
    return dict(db.fetchone("SELECT * FROM subject_edges WHERE child_id = ? AND parent_id = ?",
                            (child, parent)))


def _fields(filed):
    return {f["key"]: f for f in filed["preview"]["fields"]}


def test_a_weight_applies_through_the_explicit_writer_and_leaves_siblings(db, s):
    sibling = _edge(db, s["htn"].id, s["cardio"].id)
    filed = db.create_proposal("weight.set", {"subject_id": s["chf"].id,
                                              "parent_id": s["cardio"].id, "value": 30})
    db.apply_proposals([filed["proposal_id"]])
    edge = _edge(db, s["chf"].id, s["cardio"].id)
    assert edge["relative_weight"] == 30 and edge["is_anchor"]
    assert edge["weight_source"] == "user_explicit"
    assert _edge(db, s["htn"].id, s["cardio"].id) == sibling
    db.undo_assistant_batch(filed["batch_id"])
    back = _edge(db, s["chf"].id, s["cardio"].id)
    assert not back["is_anchor"] and back["relative_weight"] in (None, 0)


def test_a_subject_with_two_parents_must_say_which(db, s):
    with pytest.raises(ProposalError, match="several parents"):
        db.create_proposal("weight.set", {"subject_id": s["htn"].id, "value": 20})


def test_a_weight_range_and_its_undo(db, s):
    filed = db.create_proposal("weight.range", {"subject_id": s["cardio"].id,
                                                "low": 20, "high": 25})
    db.apply_proposals([filed["proposal_id"]])
    node = db.get_subject_node(s["cardio"].id)
    assert (node.exam_weight_low, node.exam_weight_high) == (20, 25)
    db.undo_assistant_batch(filed["batch_id"])
    node = db.get_subject_node(s["cardio"].id)
    assert (node.exam_weight_low, node.exam_weight_high) == (10, 15)


def test_rebalance_is_refused_on_a_root(db, s):
    with pytest.raises(ProposalError, match="Root nodes have no parent to rebalance under"):
        db.create_proposal("weight.rebalance", {"subject_id": s["cardio"].id})


def test_rebalance_shares_out_and_undo_puts_it_back(db, s):
    db.set_explicit_edge_weight(_edge(db, s["htn"].id, s["cardio"].id)["id"], 30)
    filed = db.create_proposal("weight.rebalance", {"subject_id": s["chf"].id})
    db.apply_proposals([filed["proposal_id"]])
    assert _edge(db, s["chf"].id, s["cardio"].id)["relative_weight"] == pytest.approx(70)
    assert _edge(db, s["htn"].id, s["cardio"].id)["relative_weight"] == 30  # anchored
    db.undo_assistant_batch(filed["batch_id"])
    assert _edge(db, s["chf"].id, s["cardio"].id)["relative_weight"] in (None, 0)


def test_a_batch_shows_the_coverage_band_an_equivalent_import_shows(db, s):
    batch = db.create_proposal("weight.batch", {"items": [
        {"kind": "range", "subject_id": s["cardio"].id, "low": 30, "high": 40},
        {"kind": "range", "subject_id": s["renal"].id, "low": 20, "high": 25}]})
    fields = _fields(batch)
    band = fields["coverage_axis_None"]["value"]
    file_roots = [{"name": "Cardio", "weight": {"low": 30, "high": 40}},
                  {"name": "Renal", "weight": {"low": 20, "high": 25}}]
    plan = db.plan_subject_import(s["exam"].id, file_roots)
    assert band.startswith(f"{plan['coverage']['low']:g}–{plan['coverage']['high']:g}%")
    import_warning = [w for w in plan["warnings"] if "does not span 100%" in w]
    assert import_warning and fields["coverage_warning_None"]["value"] == import_warning[0]
    assert "rescal" in import_warning[0]


def test_one_invalid_item_refuses_the_whole_batch(db, s):
    with pytest.raises(ProposalError, match="Item 2 cannot be proposed, so nothing"):
        db.create_proposal("weight.batch", {"items": [
            {"kind": "range", "subject_id": s["cardio"].id, "low": 30, "high": 40},
            {"kind": "range", "subject_id": s["renal"].id, "low": 50, "high": 20}]})
    assert db.count_pending_proposals() == 0


def test_a_batch_applies_every_item_or_none(db, s):
    filed = db.create_proposal("weight.batch", {"items": [
        {"kind": "weight", "subject_id": s["chf"].id, "parent_id": s["cardio"].id, "value": 40},
        {"kind": "range", "subject_id": s["renal"].id, "low": 7, "high": 9}]})
    db.execute(f"CREATE TRIGGER refuse_renal BEFORE UPDATE OF exam_weight_low ON subject_nodes"
               f" WHEN NEW.id = {s['renal'].id} BEGIN SELECT RAISE(ABORT, 'refused'); END")
    with pytest.raises(ProposalError, match="could not be applied"):
        db.apply_proposals([filed["proposal_id"]])
    assert _edge(db, s["chf"].id, s["cardio"].id)["relative_weight"] in (None, 0)


def test_a_batch_applies_and_undoes_and_never_rescales(db, s):
    filed = db.create_proposal("weight.batch", {"items": [
        {"kind": "weight", "subject_id": s["chf"].id, "parent_id": s["cardio"].id, "value": 90},
        {"kind": "weight", "subject_id": s["htn"].id, "parent_id": s["cardio"].id, "value": 90}]})
    assert "180% across 2 subjects (not rescaled)" in _fields(filed)[
        f"coverage_parent_{s['cardio'].id}"]["value"]
    db.apply_proposals([filed["proposal_id"]])
    assert _edge(db, s["chf"].id, s["cardio"].id)["relative_weight"] == 90
    assert _edge(db, s["htn"].id, s["cardio"].id)["relative_weight"] == 90
    db.undo_assistant_batch(filed["batch_id"])
    assert _edge(db, s["chf"].id, s["cardio"].id)["relative_weight"] in (None, 0)


def test_undo_reports_what_it_skipped(db, s):
    a = db.create_proposal("weight.range", {"subject_id": s["cardio"].id, "low": 20, "high": 25})
    b = db.create_proposal("weight.range", {"subject_id": s["renal"].id, "low": 6, "high": 8},
                           batch_id=a["batch_id"])
    db.accept_rest_of_batch(a["batch_id"])
    db.set_subject_weight_range(s["renal"].id, 1, 2)
    outcome = db.undo_assistant_batch(a["batch_id"])
    assert outcome["undone"] == [a["proposal_id"]]
    assert "changed after being accepted" in outcome["message"]
    assert db.get_subject_node(s["renal"].id).exam_weight_low == 1


def test_no_mcp_tool_reaches_the_node_weight_writer_or_the_lock():
    """#961/#968: the tools write weights only through the edge writer and
    the range writer. Neither src/mcp_server.py nor anything in
    src/mcp_tools/ may name the node-weight writer or the legacy lock."""
    files = [REPO / "src/mcp_server.py", *sorted((REPO / "src/mcp_tools").glob("*.py"))]
    banned = ("update_subject_node_weight", "weight_locked")
    hits = [(f.name, word) for f in files for word in banned
            if word in f.read_text(encoding="utf-8")]
    assert hits == []
    assert len(files) > 10  # the sweep found the modules


def _node_weight(db, sid):
    return db.fetchone("SELECT relative_weight FROM subject_nodes WHERE id = ?",
                       (sid,))["relative_weight"]


def test_undoing_a_rebalance_puts_the_node_copy_back_too(db, s):
    """The rebalance writes subject_nodes.relative_weight as well as the
    edge; an undo that restored only the edge left the two disagreeing."""
    for child in (s["htn"], s["chf"]):
        edge_id = _edge(db, child.id, s["cardio"].id)["id"]
        db.set_explicit_edge_weight(edge_id, 10)
        db.set_edge_anchor(edge_id, False)
    filed = db.create_proposal("weight.rebalance", {"subject_id": s["chf"].id})
    db.apply_proposals([filed["proposal_id"]])
    assert _node_weight(db, s["chf"].id) == pytest.approx(50)
    db.undo_assistant_batch(filed["batch_id"])
    for child in (s["htn"], s["chf"]):
        assert _edge(db, child.id, s["cardio"].id)["relative_weight"] == pytest.approx(10)
        assert _node_weight(db, child.id) == pytest.approx(10)


def test_a_question_count_above_the_parents_budget_is_refused_when_filed(db, s):
    with db.transaction():
        db.execute("UPDATE exam_contexts SET length_kind = 'fixed', length_typical = 40"
                   " WHERE id = ?", (s["exam"].id,))
    with pytest.raises(ProposalError, match="more than this subject's parent holds"):
        db.create_proposal("weight.set", {"subject_id": s["chf"].id,
                                          "parent_id": s["cardio"].id,
                                          "value": 500, "unit": "Q"})


def test_undoing_a_range_on_a_subject_that_had_none_says_it_is_0(db, s):
    assert db.fetchone("SELECT exam_weight_low FROM subject_nodes WHERE id = ?",
                       (s["htn"].id,))["exam_weight_low"] is None
    filed = db.create_proposal("weight.range", {"subject_id": s["htn"].id,
                                                "low": 5, "high": 8})
    db.apply_proposals([filed["proposal_id"]])
    outcome = db.undo_assistant_batch(filed["batch_id"])
    assert "no published range before" in outcome["message"]
