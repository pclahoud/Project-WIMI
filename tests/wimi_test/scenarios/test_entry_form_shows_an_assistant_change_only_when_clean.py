"""#1117 Wave 3: when an assistant changes the entry on screen, the form shows
it -- but only while the form holds nothing of the student's (#984 Wave 5's
rule: the page never discards their edits).

An outside client calls the REAL ``propose_entry_change`` on the in-app
server, which applies it at once and announces ``assistantEvent``
``{kind: 'applied', marks}`` (Wave 2):

* on a clean form, the Question ID changes on screen and gains its bubble;
* after one real keystroke in Your Answer (so the form is dirty), a second
  change (the correct answer) is written to the database but NOT drawn: the
  form keeps the student's typing and the old correct answer, and stays
  dirty.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import BUBBLES_JS, entry_row, seed_exam
from _helpers.screen_driving import call_tool, enable_writes, in_app_server, watch_dialogs
from _helpers.w114_form_ready import (
    centre_of, poll, real_click, real_type, wait_for_form_ready,
)


@pytest.mark.slow
@pytest.mark.regression
def test_a_change_redraws_a_clean_form_and_spares_a_dirty_one(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W3 redraw")
    own = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("entry-form", query={"session_id": seeded["session"].id,
                                        "entry": own.id})
    wait_for_form_ready(wimi_page)
    dialogs = watch_dialogs(wimi_page, wimi_session)
    try:
        with in_app_server(wimi_page) as url:
            reply = call_tool(url, "propose_entry_change",
                              {"entry_id": own.id, "question_id": "FROM-AI"})
            assert reply.get("status") == "applied", reply
            assert poll(wimi_page, "document.getElementById('question-id').value === 'FROM-AI'",
                        timeout_ms=15000)
            assert poll(wimi_page, f"{BUBBLES_JS}.question_id === true")
            assert wimi_page.eval_js("EntryState.isDirty") is False

            real_click(wimi_page, centre_of(wimi_page, "#user-answer"))
            real_type(wimi_page, "x")
            assert wimi_page.eval_js("EntryState.isDirty") is True
            reply = call_tool(url, "propose_entry_change",
                              {"entry_id": own.id, "correct_answer": "D"})
            assert reply.get("status") == "applied", reply
            assert entry_row(db, own.id)["correct_answer"] == "D"
            wimi_page.wait_for_timeout(1500)
            kept = wimi_page.eval_js("""(() => ({
                answer: document.getElementById('user-answer').value,
                correct: document.getElementById('correct-answer').value,
                dirty: EntryState.isDirty }))()""")
            assert kept == {"answer": "Ax", "correct": "C", "dirty": True}, kept
        assert dialogs == []
    finally:
        wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave(); true")
