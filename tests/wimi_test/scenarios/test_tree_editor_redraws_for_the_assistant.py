"""#1295: the tree editor redraws when an assistant's change lands, on BOTH
load paths, and leaves what the student is doing alone.

An outside client calls the REAL ``propose_subject`` on the in-app server,
which applies it at once and announces ``assistantEvent`` ``applied`` with a
``subject`` mark. Parametrised over a plain exam (``loadHierarchy``) and an
exam with an axis (``selectDimension() -> loadDimensionHierarchy()``, the
common case, CLAUDE.md *Dimension code path symmetry*):

* the new subject's row appears, with the page still loaded (no navigation)
  and the page's ``AssistantRedraw`` watcher counted;
* the subject the student had selected is still selected and its details
  panel still shows it;
* while a dialog is open (Add Subject) the redraw waits, and the change is
  drawn once it closes rather than dropped.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.screen_driving import call_tool, enable_writes, in_app_server, press
from _helpers.w114_form_ready import centre_of, poll, real_click

READY = ("document.querySelectorAll('[data-page-gated][inert]').length === 0"
         " && TreeState.isPageReady === true")


def _seed(db, name: str, dimensioned: bool):
    exam = db.create_exam_context(exam_name=name, exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    axis = db.create_dimension(exam.id, "System", 1) if dimensioned else None
    kept = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                  level_type="System", dimension_id=axis)
    return exam, axis, kept


def _row(node_id: int) -> str:
    return f"!!document.getElementById('name-{node_id}')"


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("dimensioned", [False, True], ids=["plain", "dimensioned"])
def test_a_new_subject_is_drawn_and_the_selection_kept(
        wimi_session: WimiTestSession, wimi_page: WimiPage, dimensioned: bool) -> None:
    db = wimi_session.user.db
    exam, axis, kept = _seed(db, f"W1295 tree {'dim' if dimensioned else 'plain'}",
                             dimensioned)

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(wimi_page, f"{READY} && TreeState.usesDimensions === {str(dimensioned).lower()}"
                           f" && {_row(kept.id)}", timeout_ms=30000)

    real_click(wimi_page, centre_of(wimi_page, f"#name-{kept.id}"))
    assert poll(wimi_page, f"TreeState.selectedNodeId === {kept.id}"
                           " && document.getElementById('detail-name').textContent === 'Cardio'")
    wimi_page.eval_js("window.__stillHere = 1; true")

    args = {"name": "W1295 Renal", "exam_context_id": exam.id}
    if axis is not None:
        args["dimension_id"] = axis
    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_subject", args)
    assert reply.get("status") == "applied", reply
    made = db.fetchone("SELECT id FROM subject_nodes WHERE name = 'W1295 Renal'")
    assert made is not None

    assert poll(wimi_page, _row(made["id"]), timeout_ms=15000), (
        "the tree does not draw the subject the assistant made (#1295)")
    assert wimi_page.eval_js("window.__stillHere === 1"), "the page was reloaded"
    assert wimi_page.eval_js(f"TreeState.selectedNodeId === {kept.id}"
                             " && document.getElementById('detail-name').textContent"
                             " === 'Cardio'"), "the selection or its details panel was lost"
    assert wimi_page.eval_js("AssistantRedraw.counts()['tree-editor']") >= 1


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("dimensioned", [False, True], ids=["plain", "dimensioned"])
def test_an_open_dialog_holds_the_redraw_until_it_closes(
        wimi_session: WimiTestSession, wimi_page: WimiPage, dimensioned: bool) -> None:
    db = wimi_session.user.db
    exam, axis, kept = _seed(db, f"W1295 busy {'dim' if dimensioned else 'plain'}",
                             dimensioned)

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(wimi_page, f"{READY} && {_row(kept.id)}", timeout_ms=30000)

    press(wimi_page, "#btn-add-root")
    assert poll(wimi_page, "document.getElementById('node-modal').classList.contains('active')")

    args = {"name": "W1295 Pulm", "exam_context_id": exam.id}
    if axis is not None:
        args["dimension_id"] = axis
    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_subject", args)
    assert reply.get("status") == "applied", reply
    made = db.fetchone("SELECT id FROM subject_nodes WHERE name = 'W1295 Pulm'")["id"]

    # The dialog is open: nothing is redrawn under it.
    wimi_page.wait_for_timeout(2500)
    assert not wimi_page.eval_js(_row(made)), "the tree was redrawn under an open dialog"
    assert wimi_page.eval_js("document.getElementById('node-modal').classList"
                             ".contains('active')"), "the redraw closed the student's dialog"

    press(wimi_page, "#node-modal-cancel")
    assert poll(wimi_page, _row(made), timeout_ms=15000), (
        "the change was dropped instead of drawn once the dialog closed")
