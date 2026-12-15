"""#1117 Wave 3, owner's decisions 2 and 3: an entry the assistant made
opens with an "Entered by the AI assistant" bubble on each field it filled,
and a bubble goes only when the student edits THAT field.

The entry is made the way WIMI makes it (a real ``entry.create`` applied at
once, which writes its marks), and the assistant moves the screen to it with
the real ``open_entry_in_form`` tool on the in-app server. In the form:

* one bubble per marked field, each saying "Entered by the AI assistant",
  with Undo (nothing has changed since);
* a scripted value and synthetic ``input``/``change`` events on the
  Question ID (what custom-select.js and dropdown_keyboard.js dispatch) are
  not the student's and clear nothing;
* a REAL keystroke in Your Answer clears that bubble and its mark in the
  database, and no other;
* a REAL keystroke in the reflection's TinyMCE iframe clears the
  reflection's (the editor's own ``input`` event, not the load's
  setContent);
* a while later, having only been looked at, the explanation's bubble and
  mark are still there.

Mutation checks: drop ``!e.isTrusted ||`` from watchForStudentEdit and the
synthetic-event assertion fails; point the reflection editor's onInput at
nothing and the reflection assertion fails.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import (
    BUBBLES_JS, FILLED, MARKED, assistant_entry, mark_fields, seed_exam,
)
from _helpers.screen_driving import call_tool, in_app_server
from _helpers.w114_form_ready import (
    centre_of, poll, real_click, real_type, wait_for_form_ready,
)


def _wait_marks(db, entry_id, expected, page) -> list:
    waited = 0
    while mark_fields(db, entry_id) != expected and waited < 10000:
        page.wait_for_timeout(200)
        waited += 200
    return mark_fields(db, entry_id)


@pytest.mark.slow
@pytest.mark.regression
def test_each_bubble_goes_only_when_its_field_is_edited(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W3 bubbles")
    made = assistant_entry(db, seeded)
    entry_id = made["entry_id"]
    assert mark_fields(db, entry_id) == MARKED

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof AiScreen === 'object'"
                " && !document.querySelector('[data-page-gated][inert]')")
    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "open_entry_in_form", {"entry_id": entry_id})
        assert reply.get("status") == "left", reply
        assert poll(wimi_page, "window.location.pathname.endsWith('question_entry.html')",
                    timeout_ms=30000)
    wait_for_form_ready(wimi_page)
    assert wimi_page.eval_js("EntryState.currentEntry && EntryState.currentEntry.id") == entry_id
    try:
        assert poll(wimi_page, f"Object.keys({BUBBLES_JS}).length === {len(FILLED)}"), (
            wimi_page.eval_js(BUBBLES_JS))
        bubbles = wimi_page.eval_js(BUBBLES_JS)
        assert sorted(bubbles) == sorted(FILLED) and all(bubbles.values()), bubbles
        text = wimi_page.eval_js(
            "[...document.querySelectorAll('#entry-form .assistant-mark-text')]"
            ".map(t => t.textContent)")
        assert set(text) == {"Entered by the AI assistant"}, text

        # Not the student's: a script and synthetic events.
        wimi_page.eval_js(
            "(() => { const q = document.getElementById('question-id');"
            " q.value = 'scripted';"
            " q.dispatchEvent(new Event('input', {bubbles: true}));"
            " q.dispatchEvent(new Event('change', {bubbles: true})); return true; })()")
        wimi_page.wait_for_timeout(600)
        assert "question_id" in wimi_page.eval_js(BUBBLES_JS), "a synthetic event cleared it"
        assert "question_id" in mark_fields(db, entry_id)

        # A real keystroke in Your Answer: that one, and only that one.
        real_click(wimi_page, centre_of(wimi_page, "#user-answer"))
        real_type(wimi_page, "x")
        assert poll(wimi_page, f"!('user_answer' in {BUBBLES_JS})")
        left = sorted(set(MARKED) - {"user_answer"})
        assert _wait_marks(db, entry_id, left, wimi_page) == left
        assert len(wimi_page.eval_js(BUBBLES_JS)) == len(FILLED) - 1

        # A real keystroke in the reflection's editor.
        real_click(wimi_page, centre_of(wimi_page, "#reflection-editor iframe"))
        real_type(wimi_page, " mine")
        assert poll(wimi_page, f"!('reflection' in {BUBBLES_JS})"), wimi_page.eval_js(BUBBLES_JS)
        left = sorted(set(MARKED) - {"user_answer", "reflection"})
        assert _wait_marks(db, entry_id, left, wimi_page) == left

        # Only looked at: the explanation keeps its bubble and its mark.
        wimi_page.wait_for_timeout(1500)
        assert "explanation" in wimi_page.eval_js(BUBBLES_JS)
        assert "explanation" in mark_fields(db, entry_id)
    finally:
        wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave(); true")
