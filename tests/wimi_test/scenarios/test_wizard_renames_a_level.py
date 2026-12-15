"""Regression: the wizard renames a level and adds one, and the tree follows (#449).

The wizard's Subject Hierarchy step drew each level as a read-only
``<span>`` while its copy promised a rename and a deeper level, and nothing
in WIMI did either. The owner (2026-11-11) asked for both, and decided that
**renaming a level renames it on the subjects already at that level**, in the
same transaction.

So this drives the step with real input -- a hit-tested click into the level's
field, a real select-all, ``Input.insertText`` -- adds a level with the step's
own button, walks the remaining steps with real clicks and saves, then opens
the tree editor and reads the level chip of a subject that existed before the
rename. Finally it opens Add Child under a subject at the renamed level and
checks the #82 suggestion still comes from the stored level: one step down
the list, which only works if the subject now carries the list's new name.

The accessible name of a level field is read through CDP's Accessibility
domain, not off its ``aria-label``.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from _helpers import a11y
from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

EXAM = "Level Rename Exam"
OTHER = "Level Rename Other Exam"

_READY = ("typeof examWizard !== 'undefined' && !!examWizard && examWizard.isEditMode"
          " && Array.isArray(examWizard.levelIds) && examWizard.levelIds.length === 5"
          " && examWizard.getCurrentStepType() === 'info'")


def _value(page: WimiPage, expression: str, *, timeout_ms: int) -> object:
    """Poll ``expression`` until truthy and return it (or the last value)."""
    waited, last = 0, None
    while waited < timeout_ms:
        try:
            last = page.eval_js(expression)
        except Exception:  # noqa: BLE001 -- the page may be mid-navigation
            last = None
        if last:
            return last
        page.wait_for_timeout(100)
        waited += 100
    return last


def _step(page: WimiPage) -> str:
    return page.eval_js("examWizard.getCurrentStepType()")


def _next(page: WimiPage, expected: str) -> None:
    page.locator(css="#btn-next").click()
    assert poll(page, f"examWizard.getCurrentStepType() === '{expected}'",
                timeout_ms=10000), (
        f"Next did not reach the {expected!r} step; still on {_step(page)!r}")


def _select_all(page: WimiPage) -> None:
    """Ctrl+A for real, through CDP, into whatever has focus."""
    page.tab.Input.dispatchKeyEvent(
        type="rawKeyDown", key="a", code="KeyA", modifiers=2,
        windowsVirtualKeyCode=65, nativeVirtualKeyCode=65,
        commands=["selectAll"])
    page.tab.Input.dispatchKeyEvent(
        type="keyUp", key="a", code="KeyA", modifiers=2,
        windowsVirtualKeyCode=65, nativeVirtualKeyCode=65)
    page.wait_for_timeout(60)


def _level_input(index: int) -> str:
    return f'#hierarchy-levels .level-name-input[data-level-index="{index}"]'


@pytest.mark.slow
@pytest.mark.regression
def test_a_renamed_level_reaches_the_subjects_already_at_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name=EXAM, exam_description="#449")
    other = db.create_exam_context(exam_name=OTHER, exam_description="#449")
    root = db.create_subject_node(EXAM, "L449 Cardiovascular", "System").id
    valves = db.create_subject_node(EXAM, "L449 Valves", "Topic", parent_id=root).id
    elsewhere = db.create_subject_node(OTHER, "L449 Elsewhere", "Topic").id
    db.conn.commit()

    page = wimi_page
    page.goto("exam-wizard", query={"edit": exam.id})
    assert poll(page, _READY, timeout_ms=20000), (
        "the wizard never opened the exam in edit mode with its five levels")

    _next(page, "hierarchy")

    # Level 3 is a text field the student can name, and assistive tech is
    # told which level it is.
    a11y.enable(page)
    node = a11y.ax_node(page, _level_input(2))
    assert node["found"] and node["role"] == "textbox", node
    assert node["name"] == "Level 3 name", node

    page.locator(css=_level_input(2)).click()
    _select_all(page)
    page.tab.Input.insertText(text="Chapter")
    page.wait_for_timeout(120)
    assert page.eval_js(f"document.querySelector('{_level_input(2)}').value") == "Chapter"

    page.locator(testid="wizard-add-level").click()
    assert poll(page, f"!!document.querySelector('{_level_input(5)}')"
                      f" && document.activeElement === document.querySelector('{_level_input(5)}')",
                timeout_ms=5000), "Add a deeper level drew no focused field for level 6"
    page.tab.Input.insertText(text="Detail")
    page.wait_for_timeout(120)

    _next(page, "length")
    _next(page, "weights")
    _next(page, "review")
    summary = page.eval_js(
        "[...document.querySelectorAll('#summary-hierarchy .hierarchy-item')]"
        ".map(e => e.textContent).join(' > ')")
    assert summary == "System > Subsystem > Chapter > Subtopic > Child > Detail", summary

    mark = page.mark_bridge_calls()
    page.locator(testid="wizard-create-button").click()
    record = page.wait_for_bridge_call("saveExamEdit", since_ts=mark, timeout_ms=15000)
    assert not record.get("error"), record
    message = _value(page, "(() => { const m = document.getElementById('success-modal');"
                         " return m && !m.classList.contains('hidden')"
                         " ? document.getElementById('success-message').textContent"
                         " : (document.getElementById('error-modal').classList"
                         ".contains('hidden') ? null : 'ERROR: ' +"
                         " document.getElementById('error-message').textContent); })()",
                   timeout_ms=10000)
    assert message == f'"{EXAM}" has been updated successfully.', message

    levels = [l.level_name for l in db.get_hierarchy_levels(exam.id)]
    assert levels == ["System", "Subsystem", "Chapter", "Subtopic", "Child", "Detail"]

    def stored(subject_id: int) -> str:
        return db.fetchone("SELECT level_type FROM subject_nodes WHERE id = ?",
                           (subject_id,))["level_type"]

    assert stored(valves) == "Chapter", "the subject at the renamed level kept the old name"
    assert stored(root) == "System"
    assert stored(elsewhere) == "Topic", "a rename reached another exam's subject"

    # The tree editor shows the new name on the subject that was already there.
    page.goto("tree-editor", query={"exam_id": exam.id})
    chip = f"[data-testid='tree-node-content-{valves}'] .tree-node-level"
    shown = _value(page, f"(() => {{ try {{ expandAll(); }} catch (e) {{}}"
                       f" const el = document.querySelector(\"{chip}\");"
                       " return el ? el.textContent.trim() : null; })()",
                 timeout_ms=20000)
    assert shown == "Chapter", f"the tree editor reads {shown!r} on L449 Valves"

    # #82 after the rename: a child of a Chapter is suggested one level down.
    page.locator(testid=f"tree-node-add-child-{valves}").click()
    assert poll(page, "document.getElementById('node-modal').classList.contains('active')",
                timeout_ms=8000), "Add Child did not open"
    suggested = page.eval_js("document.getElementById('modal-node-level').value")
    assert suggested == "Subtopic", (
        f"Add Child under a Chapter suggested {suggested!r}; the suggestion "
        "comes from the parent's stored level, one step down the exam's list (#82)")
    options = page.eval_js(
        "[...document.getElementById('modal-node-level').options].map(o => o.value)")
    assert options == ["System", "Subsystem", "Chapter", "Subtopic", "Child", "Detail"], (
        f"the Level Type list is {options}: the renamed and added levels "
        "should be offered, and nothing appended for a stale name")
