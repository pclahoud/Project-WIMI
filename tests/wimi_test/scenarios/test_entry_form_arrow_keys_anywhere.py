"""Plain Left and Right move between entries from anywhere that is not a field.

#1030 gave the keyboard two ways between entries: the arrow keys once the dot
row has focus, and Alt+PageUp/PageDown from anywhere. Students still pressed
the arrows with the page in front of them and nothing happened, because focus
was on the page, not on the dots. Owner 2026-11-27: Left and Right step
between entries anywhere on the entry form EXCEPT where the arrows already
mean something: a text box, a written field (the rich editors), and a widget
that uses them itself, such as Result's radio group.

Real key presses through CDP (#114, #304), delivered to whatever holds focus.
Each "nothing happened" is asserted only beside a control that shows the same
press arriving: the caret moves in the text box, and the editor's selection
moves in the reflection field.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.entry_header import active, current, press, seed_session, wait_index
from _helpers.w114_form_ready import poll, real_click, wait_for_form_ready


def _click_empty_page(page: WimiPage) -> None:
    """Click the page's own margin, so focus is on nothing in particular."""
    real_click(page, {"x": 8, "y": 400})
    page.wait_for_timeout(100)
    assert active(page)["tag"] == "BODY", (
        f"the click did not leave focus on the page: {active(page)}")


def _open(page: WimiPage, db) -> None:
    session_id = seed_session(db, name="Arrows Anywhere",
                              answers=["FIRST", "SECOND", "THIRD"], slots=4)
    page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(page)
    # Every slot but the last is complete, so the form opens on the last.
    start = wait_index(page, 3)
    assert start["answer"] == "" and not start["dirty"], start


@pytest.mark.slow
@pytest.mark.regression
def test_left_and_right_move_between_entries_from_the_page(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    _open(wimi_page, wimi_session.user.db)
    _click_empty_page(wimi_page)

    press(wimi_page, "ArrowLeft")
    got = wait_index(wimi_page, 2)
    assert got["answer"] == "THIRD", f"Left from the page did not open entry 3: {got}"
    press(wimi_page, "ArrowLeft")
    assert wait_index(wimi_page, 1)["answer"] == "SECOND"
    press(wimi_page, "ArrowRight")
    assert wait_index(wimi_page, 2)["answer"] == "THIRD"

    # Clamped, no wrap: Left at the first entry stays there.
    press(wimi_page, "ArrowLeft")
    press(wimi_page, "ArrowLeft")
    assert wait_index(wimi_page, 0)["answer"] == "FIRST"
    press(wimi_page, "ArrowLeft", settle_ms=400)
    assert current(wimi_page)["index"] == 0, "Left at the first entry must not wrap"

    # Up and Down are untouched: they still belong to scrolling.
    press(wimi_page, "ArrowDown", settle_ms=300)
    assert current(wimi_page)["index"] == 0


@pytest.mark.slow
@pytest.mark.regression
def test_the_arrows_stay_in_a_field_that_uses_them(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    _open(wimi_page, wimi_session.user.db)
    press_back = "document.querySelector('#entry-dots [data-index=\"1\"]').click()"
    wimi_page.eval_js(press_back)
    assert wait_index(wimi_page, 1)["answer"] == "SECOND"

    # A text box: the caret moves (the control), the entry does not.
    wimi_page.eval_js("(() => { const f = document.getElementById('question-id');"
                      " f.focus(); f.setSelectionRange(f.value.length, f.value.length); })()")
    before = wimi_page.eval_js("document.getElementById('question-id').selectionStart")
    assert before and before > 0, "sanity: the seeded Question ID is not empty"
    press(wimi_page, "ArrowLeft", settle_ms=400)
    assert wimi_page.eval_js(
        "document.getElementById('question-id').selectionStart") == before - 1, (
        "the Left press never reached the text box, so its staying put proves nothing")
    assert current(wimi_page)["index"] == 1, "Left in a text box changed the entry"

    # The reflection editor (its own document): the selection moves, the entry does not.
    assert poll(wimi_page, "EntryState.reflectionEditor && EntryState.reflectionEditor.isInitialized",
                timeout_ms=20000), "the reflection editor never mounted"
    wimi_page.eval_js("(() => { const w = EntryState.reflectionEditor; w.focus();"
                      " const ed = w.editor; ed.selection.select(ed.getBody(), true);"
                      " ed.selection.collapse(false); return true; })()")
    assert poll(wimi_page, "document.activeElement && document.activeElement.tagName === 'IFRAME'"
                           " && !!document.activeElement.closest('#reflection-editor')",
                timeout_ms=5000), f"focus did not land in the reflection editor: {active(wimi_page)}"
    offset = "EntryState.reflectionEditor.editor.selection.getRng().startOffset"
    before = wimi_page.eval_js(offset)
    press(wimi_page, "ArrowLeft", settle_ms=400)
    assert wimi_page.eval_js(offset) != before, (
        "the Left press never reached the reflection editor")
    assert current(wimi_page)["index"] == 1, "Left in the reflection editor changed the entry"
    # Moving the caret is not an edit: the entry must still be clean, or the
    # next arrow on the page would stop at the unsaved-changes question.
    assert wimi_page.eval_js("EntryState.isDirty") is False, (
        "moving the caret in the reflection editor marked the entry unsaved")

    # Back on the page, the same key moves again.
    _click_empty_page(wimi_page)
    press(wimi_page, "ArrowRight")
    assert wait_index(wimi_page, 2)["answer"] == "THIRD"


@pytest.mark.slow
@pytest.mark.regression
def test_a_dirty_form_asks_before_the_arrow_leaves(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    _open(wimi_page, wimi_session.user.db)
    wimi_page.eval_js("document.getElementById('question-id').focus()")
    wimi_page.tab.Input.insertText(text="edited")
    assert poll(wimi_page, "EntryState.isDirty === true", timeout_ms=3000), (
        "typing did not dirty the form")
    _click_empty_page(wimi_page)

    press(wimi_page, "ArrowLeft", settle_ms=300)
    assert poll(wimi_page, "window.ModalDialog && ModalDialog.openSurfaces().length > 0",
                timeout_ms=4000), "Left on a dirty form did not ask about unsaved changes"
    wimi_page.locator(testid="entry-form-unsaved-cancel-button").click()
    assert poll(wimi_page, "!EntryState.isNavigating", timeout_ms=4000)
    got = current(wimi_page)
    assert got["index"] == 3 and got["dirty"], (
        f"cancelling must leave the form where it was, unsaved edit and all: {got}")
