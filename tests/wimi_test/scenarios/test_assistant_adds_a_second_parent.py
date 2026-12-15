"""#1162 Wave 1: the assistant adds a second parent, in the running app, and
the tree editor shows it ON THE DIMENSIONED PATH.

The exam has an axis, so the tree editor's initial load is
``selectDimension() -> loadDimensionHierarchy()`` and ``loadHierarchy``
never runs (CLAUDE.md, *Dimension code path symmetry*).

* The model in the panel calls a real ``propose_subject_add_parent``. Nothing
  is removed, so no dialog opens: the link is made at once, with no weight,
  and the subject's first parent stays its main one.
* The tree editor, already open, redraws from the ``applied`` event: CHF now
  appears under Renal as well, its row carries the bubble, and selecting it
  by a real click shows the bubble on the Parents section.
* The row bubble's Undo, pressed by a hit-tested click, removes the link.

The "model" is :class:`FakeModelServer` on 127.0.0.1 in this process.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes, press
from _helpers.w114_form_ready import centre_of, poll, real_click


def _bubble(key: str) -> str:
    return f'.assistant-mark[data-mark-key="{key}"]'


def _appearances(node_id: int) -> str:
    return f"document.querySelectorAll('#tree-container .tree-node[data-id=\"{node_id}\"]').length"


def _edge(db, parent_id: int, child_id: int):
    return db.fetchone("SELECT * FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                       (parent_id, child_id))


@pytest.mark.slow
@pytest.mark.regression
def test_the_assistants_second_parent_shows_with_its_bubble_and_undoes(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1162 parents", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    axis = db.create_dimension(exam.id, "System", 1)
    cardio = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                    level_type="System", dimension_id=axis)
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System", sort_order=2, dimension_id=axis)
    chf = db.create_subject_node(exam_context=exam.exam_name, name="CHF",
                                 level_type="Topic", parent_id=cardio.id,
                                 dimension_id=axis)

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(wimi_page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                           " && TreeState.usesDimensions === true"
                           " && TreeState.currentDimensionId !== null")
    # Only expanded subjects' children are drawn.
    press(wimi_page, "#btn-expand-all")
    assert poll(wimi_page, f"{_appearances(chf.id)} === 1")
    wimi_page.eval_js("window.__stillHere = 1; true")

    with FakeModelServer([
        tool_call_reply("call_1", "propose_subject_add_parent",
                        {"subject_id": chf.id, "parent_id": renal.id}),
        text_reply("CHF is under Renal as well now."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Put CHF under Renal too, keep Cardio.")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('CHF is under Renal as well now.')",
                                timeout_ms=30000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        reply = json.loads(model.requests[1]["body"]["messages"][-1]["content"])
        assert reply["status"] == "applied", reply
        assert "asked_first" not in reply or reply["asked_first"] is not True, reply

    # Made at once: a second, weightless, non-main link.
    added = _edge(db, renal.id, chf.id)
    assert (added["is_primary"], added["relative_weight"]) == (0, None), dict(added)
    assert _edge(db, cardio.id, chf.id)["is_primary"] == 1

    # The open tree editor redrew from the event, on the dimensioned path.
    assert wimi_page.eval_js("window.__stillHere === 1"), "the tree editor was reloaded by hand"
    assert poll(wimi_page, f"TreeMarks.marksFor({chf.id}).length === 2", timeout_ms=15000), \
        "the tree editor did not read the assistant's marks after the change"
    press(wimi_page, "#btn-expand-all")   # Renal had no children before
    assert poll(wimi_page, f"{_appearances(chf.id)} === 2"
                           f" && !!document.querySelector('{_bubble(f'tree-row-{chf.id}')}')",
                timeout_ms=15000), json.dumps(wimi_page.eval_js(
        "Array.from(document.querySelectorAll('#tree-container .tree-node'))"
        ".map(r => r.dataset.id)"))

    # Selecting CHF by a real click shows the bubble on its Parents section.
    real_click(wimi_page, centre_of(wimi_page, f"#name-{chf.id}"))
    assert poll(wimi_page, f"TreeState.selectedNodeId === {chf.id}"
                           f" && !!document.querySelector('{_bubble('tree-detail-parent')}')"), \
        "the Parents section shows no bubble"

    # The row bubble's Undo removes the link the assistant made.
    press(wimi_page, f"{_bubble(f'tree-row-{chf.id}')} [data-testid=assistant-mark-undo]")
    waited = 0
    while _edge(db, renal.id, chf.id) is not None and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _edge(db, renal.id, chf.id) is None, "Undo left the assistant's link"
    assert _edge(db, cardio.id, chf.id)["is_primary"] == 1
    assert poll(wimi_page, f"{_appearances(chf.id)} === 1"
                           f" && !document.querySelector('{_bubble(f'tree-row-{chf.id}')}')"), \
        "the tree still shows CHF under Renal after Undo"
