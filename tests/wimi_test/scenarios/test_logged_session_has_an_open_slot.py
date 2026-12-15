"""#831 Wave 2: a new session has an open slot and finishes only when asked.

A new (logged) session has no typed number of mistakes to reach, so:
- its dots are its entries plus one open slot, and Save & Next never reads
  Complete Review;
- + Add Entries is absent, wide or compact, and Finish session takes its
  place in the header (and in the More menu);
- Finish session is refused while a draft remains and opens it (#714);
- finishing a session whose every question is a mistake asks whether the
  rest were right, and Add takes the student to the open slot unfinished.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.correct_entries import shown
from _helpers.entry_header import (is_compact, press_header_action, seed_logged_session,
                                   set_viewport)
from _helpers.w114_form_ready import centre_of, poll, real_click, wait_for_form_ready


def _open(page: WimiPage, sid: int) -> None:
    page.goto("entry-form", query={"session_id": sid})
    wait_for_form_ready(page)


def _status(db, sid: int) -> str:
    return db.conn.execute("SELECT session_status FROM review_sessions WHERE id = ?",
                           (sid,)).fetchone()[0]


def _modal_open(page: WimiPage, modal_id: str) -> bool:
    """Open AND settled: the backdrop's opacity and the dialog's slide-in
    (session.css) have finished. Reopened right after it closed, the dialog
    is mid-transition, and a click aimed then missed its button in four runs
    of six (#117's class), so a click waits for this."""
    return poll(page, f"(() => {{ const b = document.getElementById('{modal_id}');"
                      " if (!b.classList.contains('active')) return false;"
                      " const m = b.querySelector('.modal');"
                      " return getComputedStyle(b).opacity === '1'"
                      " && new DOMMatrix(getComputedStyle(m).transform).m42 === 0; })()",
                timeout_ms=8000)


@pytest.mark.slow
@pytest.mark.regression
def test_the_open_slot_and_finish_with_a_draft(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Slot", mistakes=1, correct=1, drafts=1)
    sid = seeded["session_id"]
    _open(wimi_page, sid)

    # Continue opens the first unfinished entry, the draft in slot 3.
    assert poll(wimi_page, "EntryState.currentEntryIndex === 2", timeout_ms=5000)
    assert wimi_page.eval_js("document.querySelectorAll('#entry-dots .entry-dot').length") == 4
    counter = wimi_page.eval_js("document.getElementById('entry-counter').textContent")
    assert "1 right, 2 wrong" in counter, counter
    assert not shown(wimi_page, "entry-form-add-entries-button")
    assert shown(wimi_page, "entry-form-finish-session-button") or is_compact(wimi_page)

    # The open slot is the last dot, and it is not "Complete Review".
    real_click(wimi_page, centre_of(wimi_page, "[data-testid='entry-form-nav-dot-3']"))
    assert poll(wimi_page, "EntryState.currentEntryIndex === 3 && !EntryState.isNavigating",
                timeout_ms=10000)
    label = wimi_page.eval_js("document.getElementById('btn-save-next').textContent")
    assert "Complete Review" not in label, label

    # Compact: + Add Entries is not among More's items, Finish session is.
    set_viewport(wimi_page, 600, 700)
    assert is_compact(wimi_page), "arrange is void: 600x700 should be the compact header"
    items = json.loads(wimi_page.eval_js(
        "JSON.stringify([...document.querySelectorAll('#entry-header-actions button')]"
        ".filter(b => !b.hidden).map(b => b.id))"))
    assert "btn-finish-session" in items and "btn-add-entries" not in items, items

    # Finish with a draft is refused and opens it.
    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert poll(wimi_page, "EntryState.currentEntryIndex === 2 && !EntryState.isNavigating",
                timeout_ms=10000), "Finish session did not open the draft"
    assert _status(db, sid) != "completed", "a session with a draft was finished"


@pytest.mark.slow
@pytest.mark.regression
def test_finish_completes_and_counts(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Done", mistakes=1, correct=2)
    sid = seeded["session_id"]
    _open(wimi_page, sid)
    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert _modal_open(wimi_page, "complete-modal"), "Finish session showed no Session Complete"
    message = wimi_page.eval_js("document.getElementById('complete-message').textContent")
    assert message.strip() == "You logged 3 questions: 2 right, 1 wrong.", message
    assert _status(db, sid) == "completed"


@pytest.mark.slow
@pytest.mark.regression
def test_finishing_only_mistakes_asks_about_the_rest(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 AllWrong", mistakes=2)
    sid = seeded["session_id"]
    _open(wimi_page, sid)

    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert _modal_open(wimi_page, "all-wrong-modal"), "no question about the rest"
    text = wimi_page.eval_js("document.getElementById('all-wrong-modal-message').textContent")
    assert "You logged only wrong answers. Did you get the rest right?" in " ".join(text.split())
    # The locator waits for the dialog to stop animating (#117), then clicks
    # for real; a centre measured mid-animation lands beside the button.
    wimi_page.locator(css="#all-wrong-add").click()
    assert poll(wimi_page, "!document.getElementById('all-wrong-modal').classList.contains('active')"
                           " && EntryState.currentEntryIndex === 2 && !EntryState.isNavigating",
                timeout_ms=10000), ("Add did not open the open slot: " + wimi_page.eval_js(
                    "JSON.stringify({i: EntryState.currentEntryIndex, n: EntryState.isNavigating,"
                    " m: document.getElementById('all-wrong-modal').className,"
                    " d: EntryState.isDirty})"))
    assert wimi_page.eval_js("document.activeElement && document.activeElement.id") == (
        "primary-subject-search")
    assert _status(db, sid) != "completed", "Add the ones I got right finished the session"

    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert _modal_open(wimi_page, "all-wrong-modal")
    wimi_page.locator(css="#all-wrong-finish").click()
    assert _modal_open(wimi_page, "complete-modal"), wimi_page.eval_js(
        "JSON.stringify({aw: document.getElementById('all-wrong-modal').className,"
        " i: EntryState.currentEntryIndex, n: EntryState.isNavigating, d: EntryState.isDirty,"
        " toasts: [...document.querySelectorAll('.toast')].map(t => t.innerText)})")
    assert _status(db, sid) == "completed"


@pytest.mark.slow
@pytest.mark.regression
def test_finish_with_nothing_logged_is_refused(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Owner, on #1069: refused the way a draft is, with a sentence, and the
    session is not completed. Then one entry is logged and Finish works."""
    from _helpers.correct_entries import pick_primary_subject
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Empty")
    sid = seeded["session_id"]
    _open(wimi_page, sid)

    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert poll(wimi_page, "[...document.querySelectorAll('.toast')].some(t =>"
                           " t.innerText.includes('Nothing is logged in this session yet'))",
                timeout_ms=5000), "Finish with nothing logged said nothing"
    wimi_page.wait_for_timeout(500)
    assert not wimi_page.eval_js(
        "document.getElementById('complete-modal').classList.contains('active')")
    assert not wimi_page.eval_js(
        "document.getElementById('all-wrong-modal').classList.contains('active')")
    assert _status(db, sid) != "completed", "an empty session was finished"

    # Positive control: one question logged, and Finish completes it.
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    real_click(wimi_page, centre_of(wimi_page, "#btn-got-it-right"))
    assert poll(wimi_page, "(EntryState.entries || []).length === 1 && !EntryState.isNavigating"
                           " && !EntryState.gotItRightBusy", timeout_ms=15000)
    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert _modal_open(wimi_page, "complete-modal"), "Finish did not complete a session with an entry"
    assert _status(db, sid) == "completed"
