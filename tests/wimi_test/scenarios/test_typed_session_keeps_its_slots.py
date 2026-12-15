"""#831 Wave 2, decision 4's guard: an older (typed) session is left as it was.

Its dots are its typed number missed, it has no Result control and no Got it
right, Finish session is absent and + Add Entries still raises the slots.
Ctrl+Shift+G does nothing here; the same chord saving an entry in a new
session is test_got_it_right_logs_a_correct_entry.py, the positive half.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.correct_entries import shown
from _helpers.entry_header import CTRL, SHIFT, press, press_header_action, seed_session
from _helpers.w114_form_ready import poll, wait_for_form_ready

DOTS = "document.querySelectorAll('#entry-dots .entry-dot').length"


@pytest.mark.slow
@pytest.mark.regression
def test_a_typed_session_keeps_its_slots_and_has_no_result(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    sid = seed_session(db, name="W831 Typed", answers=["FIRST"], slots=3)
    wimi_page.goto("entry-form", query={"session_id": sid})
    wait_for_form_ready(wimi_page)

    assert wimi_page.eval_js(DOTS) == 3, "a typed session's slots are its typed number missed"
    assert not shown(wimi_page, "entry-form-result")
    assert not shown(wimi_page, "entry-form-got-it-right-button")
    assert not shown(wimi_page, "entry-form-finish-session-button")
    assert shown(wimi_page, "entry-form-add-entries-button")
    assert shown(wimi_page, "entry-form-save-draft-button")
    assert wimi_page.eval_js(
        "[...document.querySelectorAll('[data-mistake-only]')]"
        ".filter(s => s.getClientRects().length > 0).length") == 4

    count_before = db.conn.execute(
        "SELECT COUNT(*) FROM question_entries WHERE review_session_id = ?", (sid,)).fetchone()[0]
    press(wimi_page, "G", modifiers=CTRL | SHIFT, settle_ms=600)
    count_after = db.conn.execute(
        "SELECT COUNT(*) FROM question_entries WHERE review_session_id = ?", (sid,)).fetchone()[0]
    assert count_after == count_before, "Ctrl+Shift+G saved an entry in a typed session"

    # + Add Entries still raises the session's slots.
    press_header_action(wimi_page, "entry-form-add-entries-button")
    assert poll(wimi_page, "document.getElementById('add-entries-popover').style.display === 'block'",
                timeout_ms=5000), "the + Add Entries popover did not open"
    wimi_page.locator(css="#add-entries-confirm").click()
    assert poll(wimi_page, f"{DOTS} === 4", timeout_ms=8000), "+ Add Entries added no slot"
    total = db.conn.execute("SELECT total_incorrect, totals_source FROM review_sessions"
                            " WHERE id = ?", (sid,)).fetchone()
    assert tuple(total) == (4, "typed"), tuple(total)
