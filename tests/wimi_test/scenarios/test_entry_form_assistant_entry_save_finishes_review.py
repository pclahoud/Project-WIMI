"""#1117 Wave 3, owner's decisions 4 and 5: an entry the assistant made is a
draft until the student's own Save; an autosave writes their typing and
leaves it a draft.

The entry is complete (every required field filled) and still a draft,
because ``assistant_review`` is 1. With the autosave quickened, one real
keystroke and a tick write the typing to the database -- and the entry is
still ``assistant_review = 1`` and ``is_draft = 1``. Then a hit-tested
press of Save & Next: ``assistant_review = 0``, and the entry is finished
(``is_draft = 0``), because nothing is missing.

Mutation checks: pass ``studentSave: true`` from the autosave tick and the
"autosave does not" assertion fails; drop the ``finishAssistantReview``
call from saveEntryAsDraftNow and the Save & Next assertion fails.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import assistant_entry, entry_row, seed_exam
from _helpers.screen_driving import press, watch_dialogs
from _helpers.w114_form_ready import (
    centre_of, poll, real_click, real_type, wait_for_form_ready,
)

TICK_MS = 1200


@pytest.mark.slow
@pytest.mark.regression
def test_an_autosave_keeps_the_review_and_save_and_next_finishes_it(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W3 save")
    entry_id = assistant_entry(db, seeded)["entry_id"]
    row = entry_row(db, entry_id)
    assert (row["assistant_review"], row["is_draft"]) == (1, 1)

    wimi_page.goto("entry-form", query={"session_id": seeded["session"].id,
                                        "entry": entry_id})
    wait_for_form_ready(wimi_page)
    dialogs = watch_dialogs(wimi_page, wimi_session)
    try:
        assert wimi_page.eval_js("EntryState.currentEntry.assistant_review") is True
        # The autosave, quickened, AFTER the form is up (#117's rule).
        wimi_page.eval_js(f"EntryState.autoSaveInterval = {TICK_MS}; startAutoSave(); true")
        real_click(wimi_page, centre_of(wimi_page, "#question-id"))
        real_type(wimi_page, "a")
        waited = 0
        while entry_row(db, entry_id)["question_id"] != "Q-W3a" and waited < 15000:
            wimi_page.wait_for_timeout(200)
            waited += 200
        row = entry_row(db, entry_id)
        assert row["question_id"] == "Q-W3a", "the autosave never wrote the typing"
        assert (row["assistant_review"], row["is_draft"]) == (1, 1), (
            "an autosave ended the assistant's review")
        assert poll(wimi_page, "!EntryState.isDirty")

        # The student's own Save & Next, a real press.
        assert poll(wimi_page, "!document.getElementById('btn-save-next').disabled")
        press(wimi_page, "#btn-save-next")
        waited = 0
        while entry_row(db, entry_id)["assistant_review"] != 0 and waited < 15000:
            wimi_page.wait_for_timeout(200)
            waited += 200
        row = entry_row(db, entry_id)
        assert (row["assistant_review"], row["is_draft"]) == (0, 0), dict(row)
        assert db.count_assistant_review_entries(None)["count"] == 0
        assert dialogs == []
    finally:
        wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave(); true")
