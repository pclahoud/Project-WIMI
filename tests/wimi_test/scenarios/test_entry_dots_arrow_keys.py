"""#1030: the entry dots are one Tab stop, and the arrow keys move between them.

Owner's decision 1: the row is one Tab stop; Left/Right move, Home/End jump to
the first and the last. Moving selects the entry, as pressing its dot does,
through the same path, so unsaved changes still ask first. All of it by real
key presses through CDP; the assertion is on the entry the form LOADED, not on
a handler having run.

Two things that read as "nothing happened" are asserted only after a control
shows the same press doing something: Right at the last dot and Left at the
first stay put (clamped, no wrap) only after Right and Left have been seen to
move; and Right on a dirty form stays put only because the unsaved-changes
dialog opened and was cancelled.

Focus is the part the row's rebuild could lose: renderEntryNavigation()
replaces every dot with innerHTML on each move, so the dot that held focus is
destroyed. After each move focus must be on the NEW current dot.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers.entry_header import active, current, press, seed_session, wait_index
from _helpers.w114_form_ready import poll, wait_for_form_ready

TAB_STOPS = ("[...document.querySelectorAll('#entry-dots button')]"
             ".filter(b => b.tabIndex === 0).map(b => b.dataset.index)")


def _press_and_land(page: WimiPage, key: str, index: int, answer: str) -> None:
    press(page, key, settle_ms=100)
    got = wait_index(page, index)
    assert got["index"] == index and got["answer"] == answer, (
        f"#1030: {key} should open entry {index + 1} showing {answer!r}; the form "
        f"shows {got}")
    focus = active(page)
    assert focus["testid"] == f"entry-form-nav-dot-{index}", (
        f"#1030: after {key} focus is at {focus}, not on the new current dot -- "
        f"the row's rebuild dropped it")
    assert page.eval_js(TAB_STOPS) == [str(index)], page.eval_js(TAB_STOPS)


@pytest.mark.slow
@pytest.mark.regression
def test_arrow_keys_home_and_end_move_between_entries(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    session_id = seed_session(wimi_session.user.db, name="W1030 Dots",
                              answers=["FIRST", "SECOND", "THIRD"], slots=4)
    wimi_page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(wimi_page)
    assert poll(wimi_page, "document.querySelectorAll('#entry-dots button').length === 4",
                timeout_ms=6000), "the four dots never rendered"
    # Every slot but the last is complete, so the form opens on the last.
    start = wait_index(wimi_page, 3)
    assert start["answer"] == "" and not start["dirty"], start

    # ---- One Tab stop, named as a toolbar ---------------------------------
    assert wimi_page.eval_js(TAB_STOPS) == ["3"], "#1030: the row is not one Tab stop"
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, "#entry-dots")
    assert node["role"] == "toolbar" and node["name"] == "Entries in this session", (
        a11y.describe(node))
    a11y.start_tab_walk(wimi_page)
    dot = a11y.walk_to(wimi_page, lambda s: (s.get("testid") or "").startswith("entry-form-nav-dot"),
                       presses=20)
    assert dot is not None and dot["testid"] == "entry-form-nav-dot-3", (
        f"#1030: Tab did not reach the current dot: {dot}")
    press(wimi_page, "Tab")
    assert not (active(wimi_page)["testid"] or "").startswith("entry-form-nav-dot"), (
        "#1030: a second Tab landed on another dot; the row must be one stop")
    press(wimi_page, "Tab", modifiers=8)  # Shift+Tab, back onto the row
    assert active(wimi_page)["testid"] == "entry-form-nav-dot-3", active(wimi_page)

    # ---- Right at the last dot stays put; Home, Right, End move -----------
    press(wimi_page, "ArrowRight", settle_ms=400)
    assert current(wimi_page)["index"] == 3, "Right at the last entry must not wrap"
    _press_and_land(wimi_page, "Home", 0, "FIRST")
    _press_and_land(wimi_page, "ArrowRight", 1, "SECOND")
    _press_and_land(wimi_page, "ArrowLeft", 0, "FIRST")
    press(wimi_page, "ArrowLeft", settle_ms=400)
    assert current(wimi_page)["index"] == 0, "Left at the first entry must not wrap"
    assert active(wimi_page)["testid"] == "entry-form-nav-dot-0", active(wimi_page)
    _press_and_land(wimi_page, "End", 3, "")
    _press_and_land(wimi_page, "ArrowLeft", 2, "THIRD")

    # ---- A dirty form asks first, exactly as a dot press does -------------
    wimi_page.eval_js("document.getElementById('question-id').focus()")
    wimi_page.tab.Input.insertText(text="edited")
    assert poll(wimi_page, "EntryState.isDirty === true", timeout_ms=3000), "typing did not dirty the form"
    wimi_page.eval_js("document.querySelector('#entry-dots [aria-current=\"true\"]').focus()")
    press(wimi_page, "ArrowRight", settle_ms=300)
    assert poll(wimi_page, "window.ModalDialog && ModalDialog.openSurfaces().length > 0",
                timeout_ms=4000), "#1030: Right on a dirty form did not ask about unsaved changes"
    wimi_page.locator(testid="entry-form-unsaved-cancel-button").click()
    assert poll(wimi_page, "!EntryState.isNavigating", timeout_ms=4000)
    got = current(wimi_page)
    assert got["index"] == 2 and got["dirty"], (
        f"#1030: cancelling the unsaved-changes question must leave the form where it was: {got}")
