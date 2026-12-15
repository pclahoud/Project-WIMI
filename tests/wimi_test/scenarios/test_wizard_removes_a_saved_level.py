"""#1159 Wave 3: the exam wizard removes a saved level and asks where its
subjects go.

Owner, #1159 comment 15411, answer 2: **"Yes, same question."** The
Subject Hierarchy step gets Remove on saved levels; when subjects (archived
ones included) are at the level it asks which level they move to, and Save
stays disabled until that is answered. The save removes the level in the
same transaction as the rest of the edit.

Driven with real presses; the move-to choice is a real keyboard step on the
focused select.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.screen_driving import press
from _helpers.w114_form_ready import poll

EXAM = "W1159 wizard removal"

_READY = ("typeof examWizard !== 'undefined' && !!examWizard && examWizard.isEditMode"
          " && Array.isArray(examWizard.levelIds) && examWizard.levelIds.length === 5"
          " && examWizard.getCurrentStepType() === 'info'")


def _next(page: WimiPage, expected: str) -> None:
    press(page, "#btn-next")
    assert poll(page, f"examWizard.getCurrentStepType() === '{expected}'", timeout_ms=10000), (
        f"Next did not reach {expected!r}: "
        + str(page.eval_js("document.getElementById('hierarchy-levels-error').textContent")))


@pytest.mark.slow
@pytest.mark.regression
def test_a_removed_level_asks_where_its_subjects_go(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name=EXAM, exam_description="#1159")
    live = db.create_subject_node(EXAM, "W1159 Live", "Subtopic").id
    gone = db.create_subject_node(EXAM, "W1159 Gone", "Subtopic").id
    db.delete_subject_subtree(gone)
    db.conn.commit()

    page = wimi_page
    page.goto("exam-wizard", query={"edit": exam.id})
    assert poll(page, _READY, timeout_ms=20000)
    _next(page, "hierarchy")

    # Level 4 is Subtopic, with two subjects (one archived).
    press(page, "[data-testid=wizard-remove-level-3]")
    assert poll(page, "!!document.querySelector('[data-testid=wizard-removed-level-move-0]')"), \
        "removing a level in use did not ask where its subjects go"
    label = page.eval_js("document.querySelector('[data-testid=wizard-removed-level-0] label')"
                         ".textContent")
    assert label == "Its 2 subjects move to", label
    names = page.eval_js("[...document.querySelectorAll('#hierarchy-levels .level-name-input')]"
                         ".map(i => i.value)")
    assert names == ["System", "Subsystem", "Topic", "Child"], names

    # Unanswered: the step refuses to move on and says why.
    press(page, "#btn-next")
    page.wait_for_timeout(300)
    assert page.eval_js("examWizard.getCurrentStepType()") == "hierarchy"
    error = page.eval_js("document.getElementById('hierarchy-levels-error').textContent")
    assert error == 'Choose which level the 2 subjects at "Subtopic" move to.', error

    # Answer it from the keyboard: the third option is Topic.
    page.eval_js("document.querySelector('[data-testid=wizard-removed-level-move-0]').focus(); true")
    for _ in range(3):
        for kind in ("rawKeyDown", "keyUp"):
            page.tab.Input.dispatchKeyEvent(type=kind, key="ArrowDown", code="ArrowDown",
                                            windowsVirtualKeyCode=40, nativeVirtualKeyCode=40)
        page.wait_for_timeout(80)
    chosen = page.eval_js("(() => { const s = document.querySelector("
                          "'[data-testid=wizard-removed-level-move-0]');"
                          " return s.options[s.selectedIndex].textContent; })()")
    assert chosen == "Topic", chosen

    _next(page, "length")
    _next(page, "weights")
    _next(page, "review")
    assert page.eval_js("document.getElementById('btn-create').disabled") is False

    mark = page.mark_bridge_calls()
    press(page, "[data-testid=wizard-create-button]")
    record = page.wait_for_bridge_call("saveExamEdit", since_ts=mark, timeout_ms=15000)
    assert not record.get("error"), record

    waited = 0
    while len(db.get_hierarchy_levels(exam.id)) != 4 and waited < 10000:
        page.wait_for_timeout(200)
        waited += 200
    assert [l.level_name for l in db.get_hierarchy_levels(exam.id)] == [
        "System", "Subsystem", "Topic", "Child"]
    for sid in (live, gone):
        assert db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                           (sid,))["level_type"] == "Topic"
