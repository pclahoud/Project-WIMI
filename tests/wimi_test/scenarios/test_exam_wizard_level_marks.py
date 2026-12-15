"""#1159 Wave 4: the exam wizard draws the assistant's bubble on a level it
added, and the student's own typing clears it.

An assistant added ``Category`` after ``System`` (``levels.add``, applied
as WIMI applies it). The wizard's Subject Hierarchy step shows the
*Entered by the AI assistant* bubble beside that row and no other. Real
typing over the level's name is the student's edit: the bubble goes and the
store's mark is cleared (#1117 decision 3). Looking clears nothing.

A second exam's added level is undone from its bubble: the level leaves the
list in the database, and the step reads the list again, so a later save is
not refused as stale.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.screen_driving import press
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type

_READY = ("typeof examWizard !== 'undefined' && !!examWizard && examWizard.isEditMode"
          " && Array.isArray(examWizard.levelIds) && examWizard.levelIds.length === {n}"
          " && examWizard.getCurrentStepType() === 'info'")


def _bubble(level_id: int) -> str:
    return f'.assistant-mark[data-mark-key="wizard-level-mark-{level_id}"]'


def _open_levels(page: WimiPage, exam_id: int, count: int) -> None:
    page.goto("exam-wizard", query={"edit": exam_id})
    assert poll(page, _READY.format(n=count), timeout_ms=20000)
    press(page, "#btn-next")
    assert poll(page, "examWizard.getCurrentStepType() === 'hierarchy'", timeout_ms=10000)


def _added(db, exam_id: int, name: str) -> int:
    return {lvl.level_name: lvl.id for lvl in db.get_hierarchy_levels(exam_id)}[name]


@pytest.mark.slow
@pytest.mark.regression
def test_a_level_the_assistant_added_carries_a_bubble_that_typing_clears(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 wizard marks", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    apply_now(db, "levels.add", {"exam_context_id": exam.id,
                                 "levels": [{"name": "Category", "after": "System"}]})
    category = _added(db, exam.id, "Category")
    db.conn.commit()

    page = wimi_page
    _open_levels(page, exam.id, 3)
    assert poll(page, f"!!document.querySelector('{_bubble(category)}')"), \
        "no bubble beside the level the assistant added"
    assert page.eval_js("document.querySelectorAll('#hierarchy-levels .assistant-mark').length") == 1
    # The bubble sits under the Category row, the second.
    row_of = page.eval_js(
        f"document.querySelector('{_bubble(category)}').previousElementSibling.dataset.levelId")
    assert row_of == str(category)
    assert len(db.get_assistant_marks("hierarchy_level", [category])) == 1

    # The student types over the name: their edit clears the mark.
    selector = "#hierarchy-levels .level-name-input[data-level-index='1']"
    real_click(page, centre_of(page, selector))
    page.eval_js(f"(() => {{ const i = document.querySelector(\"{selector}\");"
                 " i.setSelectionRange(i.value.length, i.value.length); return true; })()")
    real_type(page, " area")
    assert page.eval_js(f"document.querySelector(\"{selector}\").value") == "Category area"
    assert poll(page, f"!document.querySelector('{_bubble(category)}')"), \
        "the student's own typing left the assistant's bubble up"
    waited = 0
    while db.get_assistant_marks("hierarchy_level", [category]) and waited < 10000:
        page.wait_for_timeout(200)
        waited += 200
    assert db.get_assistant_marks("hierarchy_level", [category]) == []


@pytest.mark.slow
@pytest.mark.regression
def test_undo_from_the_bubble_takes_the_level_out_and_rereads_the_list(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W1159 wizard undo", exam_description="",
                                  hierarchy_levels=["System", "Topic"])
    apply_now(db, "levels.add", {"exam_context_id": exam.id, "levels": [{"name": "Detail"}]})
    detail = _added(db, exam.id, "Detail")
    db.conn.commit()

    page = wimi_page
    _open_levels(page, exam.id, 3)
    assert poll(page, f"!!document.querySelector('{_bubble(detail)}')")
    undo = f"{_bubble(detail)} [data-testid=assistant-mark-undo]"
    press(page, undo)   # arms: Undo removes the levels, so it asks once
    assert poll(page, f"document.querySelector('{undo}').textContent === 'Remove the levels'")
    press(page, undo)
    waited = 0
    while len(db.get_hierarchy_levels(exam.id)) != 2 and waited < 10000:
        page.wait_for_timeout(200)
        waited += 200
    assert [lvl.level_name for lvl in db.get_hierarchy_levels(exam.id)] == ["System", "Topic"]
    assert poll(page, "examWizard.levelIds.length === 2"
                      " && document.querySelectorAll('#hierarchy-levels .level-name-input')"
                      ".length === 2"), "the step still shows the level that was undone"
