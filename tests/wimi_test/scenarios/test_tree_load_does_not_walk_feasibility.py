"""Regression: loading the tree editor does not walk feasibility (#205).

Stage 7 had ``enrichNodesWithFeasibility`` call ``getAllFeasibilityReports``
on EVERY tree load, on both load paths, to stamp a status for a warning dot
on the row. #664 (owner 2026-10-10) removed the dot and made
``validate_hierarchy_feasibility`` report ``'ok'`` for every arrangement, and
nothing read the stamp afterwards -- so each load paid a whole-tree walk
through the Hamilton allocator to write a constant.

Both load paths are driven, because the tree editor has two
(``loadHierarchy`` and ``loadDimensionHierarchy``) and a dimensioned exam
-- the common case -- never takes the first one on its initial load.

Three things make the absence mean something, and each is a control:

1. **The load really ran its enrichment.** ``getEffectiveQuestionCounts`` is
   called on both paths immediately before the old feasibility call, so its
   presence in the same window proves the bridge log was recording that
   load. A page that never loaded would otherwise pass.
2. **The old call would have finished before the rows drew.** The old code
   ``await``-ed the feasibility call before ``renderTree()``, and
   ``@instrumented_slot`` records a call after the slot returns. So once a
   row is on screen, a call made by the load is already in the log -- the
   window is closed, not merely waited on.
3. **The slot is still observable when it IS called.** The page calls
   ``api.getAllFeasibilityReports`` itself at the end and the log must show
   it, so the absence above is not an instrument that cannot see this slot.
   The slot stays registered: deleting a registered bridge slot is a
   breaking change.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.tree_details import open_tree_editor, wait_for

SLOT = "getAllFeasibilityReports"


def _seed(db, *, dimensioned: bool) -> int:
    exam = db.create_exam_context(exam_name="W205 Feasibility", exam_description="")
    db.update_exam_length(exam.id, kind="fixed", min=100, max=100, typical=100)
    dim = None
    if dimensioned:
        dim = db.create_dimension(exam_id=exam.id, name="System", display_order=1)
    root = db.create_subject_node(exam_context=exam.exam_name, name="Cardiology",
                                  level_type="System", dimension_id=dim)
    for name in ("Valvular", "Arrhythmia"):
        db.create_subject_node(exam_context=exam.exam_name, name=name,
                               level_type="Topic", parent_id=root.id,
                               dimension_id=dim)
    db.conn.commit()
    assert db.exam_uses_dimensions(exam.id) == dimensioned, "seed drifted"
    return exam.id


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("dimensioned", [True, False],
                         ids=["loadDimensionHierarchy", "loadHierarchy"])
def test_a_tree_load_does_not_call_getAllFeasibilityReports(
    wimi_session: WimiTestSession, wimi_page: WimiPage, dimensioned: bool,
) -> None:
    exam_id = _seed(wimi_session.user.db, dimensioned=dimensioned)

    mark = wimi_page.mark_bridge_calls()
    open_tree_editor(wimi_page, exam_id)
    assert wimi_page.eval_js("TreeState.usesDimensions") == dimensioned
    # Control 2: the root row is drawn, so renderTree() has run and anything
    # the load awaited before it has already been recorded.
    wait_for(wimi_page, "document.querySelectorAll('.tree-node').length >= 1",
             what="the tree to draw its root row")

    calls = [c["method"] for c in wimi_page.get_bridge_calls(since_ts=mark)]

    # Control 1: this load's enrichment is in the window we are reading.
    assert "getEffectiveQuestionCounts" in calls, (
        f"the load's question-count enrichment is not in the bridge log, so "
        f"the log cannot speak for this load; recorded: {sorted(set(calls))}")

    assert SLOT not in calls, (
        f"#205: the tree load called {SLOT} {calls.count(SLOT)} time(s). "
        f"Every status it returns is 'ok' since #664 and nothing reads it, "
        f"so it is a whole-tree walk paid on every load for nothing.")

    # Control 3: the instrument sees this slot when it really is called.
    probe = wimi_page.mark_bridge_calls()
    wimi_page.eval_js(
        f"window.api.{SLOT}({exam_id}).then(() => true)", await_promise=True)
    record = wimi_page.wait_for_bridge_call(SLOT, since_ts=probe)
    assert not record.get("error"), f"the slot is still registered: {record}"
