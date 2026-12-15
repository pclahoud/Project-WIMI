"""#1117 Wave 4: the tree editor draws an assistant's changes with their
"Entered by the AI assistant" bubbles, ON THE DIMENSIONED PATH, with real
presses and real typing.

The exam has an axis, so the initial load is ``selectDimension() ->
loadDimensionHierarchy()`` and ``loadHierarchy`` never runs (CLAUDE.md,
*Dimension code path symmetry*): a refresh hung off the plain path alone
would draw nothing here, which is the half this scenario exists for.

* An assistant renamed one subject (``subject.rename``) and gave another a
  published range (``weight.range``), both applied as WIMI applies them.
  Each row carries a bubble, and the renamed subject's details panel
  carries one beside its Name field.
* **An edit clears it:** the student types a new name into the Name field;
  the bubble goes from the panel and the row, and the store's mark is
  cleared. The other subject keeps its bubble -- nothing is cleared by
  looking.
* **Undo works:** the range's Undo puts the subject's own range back in the
  database and on its row, and its bubble goes.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.screen_driving import press
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type


def _bubble(key: str) -> str:
    return f'.assistant-mark[data-mark-key="{key}"]'


def _row(db, node_id: int):
    return db.fetchone("SELECT name, exam_weight_low, exam_weight_high FROM subject_nodes"
                       " WHERE id = ?", (node_id,))


@pytest.mark.slow
@pytest.mark.regression
def test_bubbles_on_the_dimensioned_path_clear_on_edit_and_undo(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1117 tree", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    axis = db.create_dimension(exam.id, "System", 1)
    renamed = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                     level_type="System", dimension_id=axis)
    ranged = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                    level_type="System", exam_weight_low=10.0,
                                    exam_weight_high=20.0, sort_order=2,
                                    dimension_id=axis)
    apply_now(db, "subject.rename", {"subject_id": renamed.id, "name": "Cardiology"})
    apply_now(db, "weight.range", {"subject_id": ranged.id, "low": 30, "high": 40})

    wimi_page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(wimi_page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                           " && TreeState.usesDimensions === true"
                           " && TreeState.currentDimensionId !== null")
    # The rows' bubbles, drawn by the dimensioned load path.
    assert poll(wimi_page, f"!!document.querySelector('{_bubble(f'tree-row-{renamed.id}')}')"
                           f" && !!document.querySelector('{_bubble(f'tree-row-{ranged.id}')}')"), \
        wimi_page.eval_js("Array.from(document.querySelectorAll('.assistant-mark'))"
                          ".map(b => b.dataset.markKey)")
    text = wimi_page.eval_js(
        f"document.querySelector('{_bubble(f'tree-row-{renamed.id}')} .assistant-mark-text').textContent")
    assert text == "Entered by the AI assistant"

    # Select the renamed subject with a real click on its row.
    real_click(wimi_page, centre_of(wimi_page, f"#name-{renamed.id}"))
    assert poll(wimi_page, f"!!document.querySelector('{_bubble('tree-detail-name')}')"), \
        "the details panel shows no bubble beside the Name field"

    # The student types a name of their own, and the field commits.
    real_click(wimi_page, centre_of(wimi_page, "#edit-name"))
    wimi_page.eval_js("document.getElementById('edit-name').select(); true")
    real_type(wimi_page, "Cardiovascular")
    real_click(wimi_page, centre_of(wimi_page, "#detail-name"))   # blur: change fires
    waited = 0
    while _row(db, renamed.id)["name"] != "Cardiovascular" and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert _row(db, renamed.id)["name"] == "Cardiovascular"
    assert poll(wimi_page, f"!document.querySelector('{_bubble('tree-detail-name')}')"
                           f" && !document.querySelector('{_bubble(f'tree-row-{renamed.id}')}')"), \
        "the student's own rename left the assistant's bubble up"
    assert db.get_assistant_marks("subject", [renamed.id]) == []
    # Looking clears nothing: the other subject still has its bubble.
    assert wimi_page.eval_js(f"!!document.querySelector('{_bubble(f'tree-row-{ranged.id}')}')")
    assert len(db.get_assistant_marks("subject", [ranged.id])) == 1

    # Undo the range from its row's bubble: the subject's own range is back.
    press(wimi_page, f"{_bubble(f'tree-row-{ranged.id}')} [data-testid=assistant-mark-undo]")
    waited = 0
    while _row(db, ranged.id)["exam_weight_low"] != 10.0 and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    row = _row(db, ranged.id)
    assert (row["exam_weight_low"], row["exam_weight_high"]) == (10.0, 20.0), dict(row)
    # The dimension cache was dropped, so the chip reads the restored range.
    assert poll(wimi_page, f"!document.querySelector('{_bubble(f'tree-row-{ranged.id}')}')"
                           f" && (document.querySelector('[data-testid=tree-node-weight-{ranged.id}]')"
                           f" || {{}}).textContent.includes('10–20%')"), json.dumps(
        wimi_page.eval_js(f"(document.querySelector('[data-testid=tree-node-weight-{ranged.id}]')"
                          " || {}).textContent"))


@pytest.mark.slow
@pytest.mark.regression
def test_a_relevel_bubble_sits_at_the_level_field_and_undo_puts_the_level_back(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """#1159 Wave 4: an assistant re-levelled a subject (``subject.set_level``).
    On the dimensioned path its details panel shows the bubble beside the
    Level field, and the bubble's Undo puts the old level back in the
    database and in the field."""
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 relevel", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Detail"])
    axis = db.create_dimension(exam.id, "System", 1)
    valves = db.create_subject_node(exam_context=exam.exam_name, name="Valves",
                                    level_type="Topic", dimension_id=axis).id
    apply_now(db, "subject.set_level", {"changes": [{"subject_id": valves,
                                                     "level_type": "Detail"}]})

    wimi_page.goto("tree-editor", query={"exam_id": exam.id})
    assert poll(wimi_page, "document.querySelectorAll('[data-page-gated][inert]').length === 0"
                           " && TreeState.usesDimensions === true"
                           f" && !!document.getElementById('name-{valves}')")
    real_click(wimi_page, centre_of(wimi_page, f"#name-{valves}"))
    level_bubble = _bubble("tree-detail-level_type")
    assert poll(wimi_page, f"!!document.querySelector('{level_bubble}')"), \
        "no bubble beside the Level field for the assistant's re-level"
    assert wimi_page.eval_js("document.getElementById('edit-level').value") == "Detail"

    press(wimi_page, f"{level_bubble} [data-testid=assistant-mark-undo]")
    waited = 0
    while db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                      (valves,))["level_type"] != "Topic" and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                       (valves,))["level_type"] == "Topic"
    assert poll(wimi_page, f"!document.querySelector('{level_bubble}')"
                           " && document.getElementById('edit-level').value === 'Topic'"), \
        "the Level field still shows the undone level"
