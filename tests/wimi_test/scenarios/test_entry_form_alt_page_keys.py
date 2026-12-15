"""#1030: Alt+PageDown / Alt+PageUp move between entries from anywhere.

Owner's decision 2. "Anywhere" is the hard part: a keydown inside a TinyMCE
iframe never reaches the page's document, so the chord has to be forwarded by
rich_editor.js the way Ctrl+Shift+N is (#848 Wave 2a). The press is a real
CDP key event, delivered to the frame that holds focus, so the first case
really does arrive inside the reflection editor's iframe.

Controls, so that "did not move" means something:

- a plain PageDown inside the editor (no Alt) moves nothing, so the chord is
  being checked;
- Alt+PageUp on the first entry stays put (clamped, no wrap) only after the
  same chord has been seen to move;
- a timer hotkey the student bound to Alt+PageDown keeps it: the chord steps
  aside there, and Alt+PageUp, which is not bound, still moves.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.entry_header import ALT, active, current, press, seed_session, wait_index
from _helpers.w114_form_ready import poll, wait_for_form_ready


def _focus_reflection(page: WimiPage) -> None:
    assert poll(page, "EntryState.reflectionEditor && EntryState.reflectionEditor.isInitialized",
                timeout_ms=20000), "the reflection editor never mounted"
    page.eval_js("(() => { EntryState.reflectionEditor.focus(); return true; })()")
    assert poll(page, "document.activeElement && document.activeElement.tagName === 'IFRAME'"
                      " && !!document.activeElement.closest('#reflection-editor')",
                timeout_ms=5000), f"focus did not land in the reflection editor: {active(page)}"


def _open_on_first(page: WimiPage, session_id: int) -> None:
    page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(page)
    # Every slot is complete, so the form opens on the first.
    got = wait_index(page, 0)
    assert got["answer"] == "FIRST" and not got["dirty"], got


@pytest.mark.slow
@pytest.mark.regression
def test_alt_page_down_moves_from_inside_the_reflection_editor(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    session_id = seed_session(wimi_session.user.db, name="W1030 Page",
                              answers=["FIRST", "SECOND", "THIRD"], slots=3)
    _open_on_first(wimi_page, session_id)

    # ---- Act: the chord from inside the iframe ----------------------------
    # Held the way a hand holds it: both keys go down, the next entry loads,
    # and only then are they released. Released inside the editor after the
    # load, the keys used to mark the new entry dirty, so the next step
    # stopped at the unsaved-changes question.
    _focus_reflection(wimi_page)
    tab = wimi_page.tab
    tab.Input.dispatchKeyEvent(type="rawKeyDown", key="Alt", code="AltLeft",
                               windowsVirtualKeyCode=18, nativeVirtualKeyCode=18, modifiers=ALT)
    tab.Input.dispatchKeyEvent(type="rawKeyDown", key="PageDown", code="PageDown",
                               windowsVirtualKeyCode=34, nativeVirtualKeyCode=34, modifiers=ALT)
    got = wait_index(wimi_page, 1)
    tab.Input.dispatchKeyEvent(type="keyUp", key="PageDown", code="PageDown",
                               windowsVirtualKeyCode=34, nativeVirtualKeyCode=34, modifiers=ALT)
    tab.Input.dispatchKeyEvent(type="keyUp", key="Alt", code="AltLeft",
                               windowsVirtualKeyCode=18, nativeVirtualKeyCode=18, modifiers=0)
    wimi_page.wait_for_timeout(200)
    assert got["index"] == 1 and got["answer"] == "SECOND", (
        f"#1030: Alt+PageDown inside the reflection editor did not open the next entry: {got}")
    assert active(wimi_page)["inReflection"], "arrange is void: the keys were not released in the editor"
    assert current(wimi_page)["dirty"] is False, (
        "#1030: releasing Alt+PageDown in the editor marked the entry it opened dirty")

    # From a plain field, and onward to the last entry.
    wimi_page.eval_js("document.getElementById('question-id').focus()")
    press(wimi_page, "PageDown", modifiers=ALT, settle_ms=100)
    assert wait_index(wimi_page, 2)["answer"] == "THIRD"
    press(wimi_page, "PageDown", modifiers=ALT, settle_ms=400)
    assert current(wimi_page)["index"] == 2, "Alt+PageDown at the last entry must not wrap"

    # Back up, from the page body, to the first, and no further.
    wimi_page.eval_js("document.activeElement && document.activeElement.blur()")
    press(wimi_page, "PageUp", modifiers=ALT, settle_ms=100)
    assert wait_index(wimi_page, 1)["answer"] == "SECOND"
    press(wimi_page, "PageUp", modifiers=ALT, settle_ms=100)
    assert wait_index(wimi_page, 0)["answer"] == "FIRST"
    press(wimi_page, "PageUp", modifiers=ALT, settle_ms=400)
    assert current(wimi_page)["index"] == 0, "Alt+PageUp at the first entry must not wrap"

    # ---- Control: PageDown alone, inside the editor, moves nothing --------
    # Last, because any key released in an editor marks the form dirty (its
    # keyup handler), and a dirty form would make the moves above stop at the
    # unsaved-changes question.
    _focus_reflection(wimi_page)
    press(wimi_page, "PageDown", settle_ms=400)
    assert current(wimi_page)["index"] == 0, "a bare PageDown moved the form"


@pytest.mark.slow
@pytest.mark.regression
def test_a_timer_hotkey_on_the_same_chord_keeps_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    db.update_preferences(hotkey_timer_pause_resume="Alt+PageDown")
    db.conn.commit()
    session_id = seed_session(db, name="W1030 Clash", answers=["FIRST", "SECOND", "THIRD"],
                              slots=3, duration_minutes=30)
    _open_on_first(wimi_page, session_id)
    assert poll(wimi_page, "EntryState.timerHotkeyCombos instanceof Set"
                           " && EntryState.timerHotkeyCombos.has('Alt+PageDown')",
                timeout_ms=10000), "arrange is void: the timer hotkey was not loaded"

    wimi_page.eval_js("document.activeElement && document.activeElement.blur()")
    paused_before = wimi_page.eval_js("EntryState.timerPaused === true")
    press(wimi_page, "PageDown", modifiers=ALT, settle_ms=600)
    assert current(wimi_page)["index"] == 0, (
        "#1030: the entry chord took Alt+PageDown from the student's own timer hotkey")
    assert poll(wimi_page, f"(EntryState.timerPaused === true) !== {str(paused_before).lower()}",
                timeout_ms=3000), "the timer hotkey did not fire either, so nothing had the key"

    # Positive control: the unbound half of the pair still moves. Arrange it
    # on the second entry through the form's own navigation, then press.
    wimi_page.eval_js("navigateToEntry(1)")
    assert wait_index(wimi_page, 1)["answer"] == "SECOND"
    press(wimi_page, "PageUp", modifiers=ALT, settle_ms=100)
    assert wait_index(wimi_page, 0)["answer"] == "FIRST", (
        "Alt+PageUp, which no timer hotkey holds, must still move")
