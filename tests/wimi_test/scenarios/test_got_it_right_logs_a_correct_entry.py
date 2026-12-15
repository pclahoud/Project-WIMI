"""#831 Wave 2: Got it right logs a correct answer and opens the next slot.

The owner's flow: type the subject, pick it, press Got it right (or
Ctrl+Shift+G, from anywhere, a rich text editor included). The entry is
stored correct and never a draft, and the form is on the next open slot,
empty and clean, with focus back in the primary search for the next one.

Controls, so "nothing happened" means something:
- before any subject the button says why it cannot be pressed (aria-disabled,
  never disabled, so it keeps its Tab stop);
- after a mistake's detail is typed, the chord saves nothing, but only after
  the same chord has been seen to save twice.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.correct_entries import (dot_name, pick_primary_subject, shown, state,
                                      wait_entries)
from _helpers.entry_header import CTRL, SHIFT, entries_of, press, seed_logged_session
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type, wait_for_form_ready


def _focus_reflection(page: WimiPage) -> None:
    assert poll(page, "EntryState.reflectionEditor && EntryState.reflectionEditor.isInitialized",
                timeout_ms=20000), "the reflection editor never mounted"
    page.eval_js("(() => { EntryState.reflectionEditor.focus(); return true; })()")
    assert poll(page, "document.activeElement && document.activeElement.tagName === 'IFRAME'"
                      " && !!document.activeElement.closest('#reflection-editor')",
                timeout_ms=5000), "focus did not land in the reflection editor"


@pytest.mark.slow
@pytest.mark.regression
def test_got_it_right_by_click_and_by_chord(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 GIR")
    sid = seeded["session_id"]
    wimi_page.goto("entry-form", query={"session_id": sid})
    wait_for_form_ready(wimi_page)

    # ---- The new session's controls are there; an older one's are not ----
    assert shown(wimi_page, "entry-form-got-it-right-button")
    assert shown(wimi_page, "entry-form-result")
    assert shown(wimi_page, "entry-form-finish-session-button")
    assert not shown(wimi_page, "entry-form-add-entries-button"), (
        "+ Add Entries is for an older session; a new one has no slot count")
    assert wimi_page.eval_js(
        "document.getElementById('btn-got-it-right').getAttribute('aria-disabled')") == "true", (
        "with no subject, Got it right must say it cannot be pressed")

    # ---- Act 1: a real click --------------------------------------------
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    assert poll(wimi_page, "!document.getElementById('btn-got-it-right')"
                           ".hasAttribute('aria-disabled')", timeout_ms=5000)
    real_click(wimi_page, centre_of(wimi_page, "#btn-got-it-right"))
    got = wait_entries(wimi_page, 1)
    assert got["subjects"] == 0 and not got["dirty"], f"the next slot is not fresh: {got}"
    assert got["active"] == "primary-subject-search", (
        f"focus should be back in the primary search for the next question: {got}")
    assert dot_name(wimi_page, 0).endswith(", correct"), dot_name(wimi_page, 0)

    # ---- Act 2: Ctrl+Shift+G from a field ---------------------------------
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    press(wimi_page, "G", modifiers=CTRL | SHIFT, settle_ms=100)
    wait_entries(wimi_page, 2)

    # ---- Act 3: the chord from inside the reflection editor ----------------
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    _focus_reflection(wimi_page)
    press(wimi_page, "G", modifiers=CTRL | SHIFT, settle_ms=100)
    wait_entries(wimi_page, 3)

    # ---- Negative, after the positives: a mistake's detail blocks it -------
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    real_click(wimi_page, centre_of(wimi_page, "#user-answer"))
    real_type(wimi_page, "C")
    press(wimi_page, "G", modifiers=CTRL | SHIFT, settle_ms=800)
    after = state(wimi_page)
    assert after["entries"] == 3 and after["index"] == 3, (
        f"Got it right saved a form holding a mistake's answer: {after}")

    # ---- The database, after the page has stopped writing ------------------
    wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave();")
    rows = entries_of(db, sid)
    correct = [r for r in rows if r["is_correct"] == 1]
    assert len(correct) == 3 and all(r["is_draft"] == 0 for r in correct), rows
    session = db.get_review_session(sid)
    assert (session.totals_source, session.total_questions, session.total_incorrect) == (
        "logged", 3, 0)
