"""#831 Wave 2: the Result control, by keyboard, and what it changes.

A radiogroup named "Result" in a new session's Question ID row: one Tab
stop, the arrow keys choose. Correct makes the subject the only required
field (Save & Next opens with a subject alone), takes the asterisks off the
five mistake fields and asks the reflection as an optional question, and
hides Save as Draft. Switching a saved correct answer back to Incorrect
makes it a draft again, because a mistake with no reflection is one.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers import a11y
from _helpers.correct_entries import pick_primary_subject, shown
from _helpers.entry_header import entries_of, press, seed_logged_session
from _helpers.w114_form_ready import centre_of, poll, real_click, wait_for_form_ready

LOOK = ("JSON.stringify({correct: EntryState.formData.isCorrect === true,"
        " label: document.getElementById('reflection-editor-label').textContent,"
        " stars: [...document.querySelectorAll('[data-mistake-only]')]"
        ".filter(s => s.getClientRects().length > 0).length,"
        " saveNext: document.getElementById('btn-save-next').disabled,"
        " active: document.activeElement && document.activeElement.id})")


def _look(page: WimiPage) -> dict:
    return json.loads(page.eval_js(LOOK))


@pytest.mark.slow
@pytest.mark.regression
def test_the_result_control_by_keyboard(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Result")
    sid = seeded["session_id"]
    wimi_page.goto("entry-form", query={"session_id": sid})
    wait_for_form_ready(wimi_page)

    # ---- The accessibility tree: one radiogroup named Result ---------------
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, "#entry-result")
    assert node["found"] and node["role"] == "radiogroup" and node["name"] == "Result", (
        a11y.describe(node))

    # ---- Positive control: a mistake asks for the five fields --------------
    before = _look(wimi_page)
    assert not before["correct"] and before["stars"] == 4, before
    assert before["label"] == "Why did you get this wrong?", before

    # ---- Tab from Question ID lands on the group; ArrowRight is Correct ----
    real_click(wimi_page, centre_of(wimi_page, "#question-id"))
    press(wimi_page, "Tab")
    assert _look(wimi_page)["active"] == "entry-result-incorrect", _look(wimi_page)
    press(wimi_page, "ArrowRight")
    after = _look(wimi_page)
    assert after["correct"] and after["active"] == "entry-result-correct", after
    assert after["stars"] == 0, f"a correct answer still marks mistake fields required: {after}"
    assert after["label"] == "Anything worth noting? (optional)", after
    assert not shown(wimi_page, "entry-form-save-draft-button"), (
        "a correct answer is never kept as a draft, so Save as Draft has no job")
    assert not shown(wimi_page, "entry-form-got-it-right-button"), (
        "with Result on Correct, Save & Next does Got it right's job")
    assert after["saveNext"], "Save & Next must still wait for a subject"

    # ---- A subject alone completes it --------------------------------------
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    assert poll(wimi_page, "document.getElementById('btn-save-next').disabled === false",
                timeout_ms=5000), f"a subject should complete a correct answer: {_look(wimi_page)}"
    assert wimi_page.eval_js(
        "document.getElementById('draft-indicator').classList.contains('hidden')") is True
    real_click(wimi_page, centre_of(wimi_page, "#btn-save-next"))
    assert poll(wimi_page, "(EntryState.entries || []).length === 1"
                           " && EntryState.currentEntryIndex === 1 && !EntryState.isNavigating",
                timeout_ms=15000), "Save & Next did not move on to the open slot"
    rows = entries_of(db, sid)
    assert [(r["is_correct"], r["is_draft"]) for r in rows] == [(1, 0)], rows

    # ---- Back to it, and Incorrect: now a mistake with no reflection --------
    real_click(wimi_page, centre_of(wimi_page, "[data-testid='entry-form-nav-dot-0']"))
    assert poll(wimi_page, "EntryState.currentEntryIndex === 0 && !EntryState.isNavigating"
                           " && EntryState.formData.isCorrect === true", timeout_ms=10000)
    real_click(wimi_page, centre_of(wimi_page, "label:has(#entry-result-incorrect)"))
    assert _look(wimi_page)["correct"] is False
    real_click(wimi_page, centre_of(wimi_page, "#btn-save-draft"))
    assert poll(wimi_page, "EntryState.isDirty === false && (EntryState.entries || [])"
                           ".some(e => e.is_draft)", timeout_ms=10000), "the switch was not saved"
    wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave();")
    rows = entries_of(db, sid)
    assert [(r["is_correct"], r["is_draft"]) for r in rows] == [(0, 1)], rows
