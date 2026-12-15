"""#1117 Wave 3: Undo from an "Entered by the AI assistant" bubble takes the
change back (``undoAssistantProposal``), with real presses.

* **A change to the student's own entry** (``entry.update``, the
  reflection): the bubble's Undo puts the student's reflection back in the
  database and on the form, and the bubble goes.
* **An entry the assistant made** (``entry.create``): Undo removes the
  whole entry, so it asks once in the bubble -- the status line says so and
  the button reads "Remove the entry", with "Keep it" beside it. The first
  press removes nothing; the second does.

(That Undo is offered only while the change is as the assistant left it is
the store's ``can_undo``, pinned in tests/database.)
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import (
    BUBBLES_JS, apply_now, assistant_entry, entry_row, seed_exam,
)
from _helpers.screen_driving import press, watch_dialogs
from _helpers.w114_form_ready import poll, wait_for_form_ready

MINE = "I mixed up the two curves."


def _bubble(field: str) -> str:
    return f"#entry-form .assistant-mark[data-mark-field={field}]"


def _open(page, session_id, entry_id) -> None:
    # A second goto to the same page returns before the new document
    # commits: mark this one and wait for it to go.
    try:
        page.eval_js("window.__w3old = 1; true")
    except Exception:  # noqa: BLE001 - no page yet
        pass
    page.goto("entry-form", query={"session_id": session_id, "entry": entry_id})
    assert poll(page, "typeof window.__w3old === 'undefined'")
    wait_for_form_ready(page)


@pytest.mark.slow
@pytest.mark.regression
def test_undo_puts_back_a_change_and_asks_before_removing_an_entry(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W3 undo")
    sid = seeded["session"].id
    own = db.create_question_entry(
        review_session_id=sid, question_id="OWN", user_answer="A", correct_answer="C",
        reflection=MINE, explanation="Because.", primary_subject_ids=[seeded["subject"].id])
    apply_now(db, "entry.update", {"entry_id": own.id, "reflection": "The assistant's words.",
                                   "words": "unverified"})
    dialogs = watch_dialogs(wimi_page, wimi_session)

    _open(wimi_page, sid, own.id)
    try:
        assert poll(wimi_page, f"{BUBBLES_JS}.reflection === true"), wimi_page.eval_js(BUBBLES_JS)
        press(wimi_page, f"{_bubble('reflection')} [data-testid=assistant-mark-undo]")
        waited = 0
        while entry_row(db, own.id)["reflection"] != MINE and waited < 10000:
            wimi_page.wait_for_timeout(200)
            waited += 200
        assert entry_row(db, own.id)["reflection"] == MINE
        assert poll(wimi_page, f"EntryState.reflectionEditor.getContent().html.includes({MINE!r})"
                    f" && !('reflection' in {BUBBLES_JS})")
    finally:
        wimi_page.eval_js("EntryState.isDirty = false; true")

    made = assistant_entry(db, seeded, question_id="AI-1")
    _open(wimi_page, sid, made["entry_id"])
    try:
        undo = f"{_bubble('explanation')} [data-testid=assistant-mark-undo]"
        assert poll(wimi_page, f"!!document.querySelector('{undo}')")
        press(wimi_page, undo)
        asked = wimi_page.eval_js(f"""(() => {{
            const b = document.querySelector('{_bubble("explanation")}');
            return {{ status: b.querySelector('[data-testid=assistant-mark-status]').textContent,
                      button: b.querySelector('[data-testid=assistant-mark-undo]').textContent,
                      keep: !b.querySelector('[data-testid=assistant-mark-keep]').hidden }};
        }})()""")
        assert asked == {"status": "Undo removes this whole entry, which the assistant made.",
                         "button": "Remove the entry", "keep": True}, asked
        wimi_page.wait_for_timeout(500)
        assert entry_row(db, made["entry_id"]) is not None, "the first press removed it"
        press(wimi_page, undo)
        waited = 0
        while entry_row(db, made["entry_id"]) is not None and waited < 10000:
            wimi_page.wait_for_timeout(200)
            waited += 200
        assert entry_row(db, made["entry_id"]) is None, "Undo did not remove the entry"
        assert poll(wimi_page, "EntryState.currentEntry === null"
                    " || EntryState.currentEntry.id !== %d" % made["entry_id"])
        assert dialogs == []
    finally:
        wimi_page.eval_js("EntryState.isDirty = false; true")
