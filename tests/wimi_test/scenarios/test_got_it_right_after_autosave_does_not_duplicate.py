"""#831 Wave 2: Got it right never makes a second entry beside an autosave's.

Picking a subject marks the form dirty, so the autosave creates an incorrect
draft for it. Two orders, and neither may leave two entries:

- the autosave has finished: Got it right updates that entry to correct;
- the autosave's createQuestionEntry is still in flight: before the
  save-in-flight guard, Got it right also saw "no entry yet" and created a
  second one. The same race existed for Save & Next; this is its guard.

The in-flight case is held open by delaying createQuestionEntry in the page,
and the probe asserts the call really was in flight when the button was
pressed, so a pass cannot come from the race simply not happening.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.correct_entries import pick_primary_subject, wait_entries
from _helpers.entry_header import entries_of, seed_logged_session
from _helpers.w114_form_ready import centre_of, poll, real_click, wait_for_form_ready

AUTOSAVE_MS = 600
CREATE_DELAY_MS = 2500

HOLD_CREATE = """
(() => {
  const real = window.api.createQuestionEntry;
  window.__g831 = {started: 0, done: 0};
  window.api.createQuestionEntry = function (data) {
    window.__g831.started += 1;
    return new Promise((resolve, reject) => setTimeout(() => {
      Promise.resolve(real.call(window.api, data)).then(
        (v) => { window.__g831.done += 1; resolve(v); },
        (e) => { window.__g831.done += 1; reject(e); });
    }, %d));
  };
  return true;
})()
""" % CREATE_DELAY_MS

QUICKEN = ("(() => { EntryState.autoSaveInterval = %d; startAutoSave();"
           " return EntryState.autoSaveTimer !== null; })()" % AUTOSAVE_MS)


def _open(page: WimiPage, sid: int) -> None:
    page.goto("entry-form", query={"session_id": sid})
    wait_for_form_ready(page)


@pytest.mark.slow
@pytest.mark.regression
def test_after_the_autosave_has_created_the_entry(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 After")
    _open(wimi_page, seeded["session_id"])
    assert wimi_page.eval_js(QUICKEN) is True
    mark = wimi_page.mark_bridge_calls()
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    wimi_page.wait_for_bridge_call("createQuestionEntry", since_ts=mark, timeout_ms=15000)
    assert poll(wimi_page, "!!(EntryState.currentEntry && EntryState.currentEntry.id)",
                timeout_ms=10000), "arrange is void: the autosave made no entry"

    real_click(wimi_page, centre_of(wimi_page, "#btn-got-it-right"))
    wait_entries(wimi_page, 1)
    wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave();")
    rows = entries_of(db, seeded["session_id"])
    assert len(rows) == 1, f"Got it right made a second entry beside the autosave's: {rows}"
    assert rows[0]["is_correct"] == 1 and rows[0]["is_draft"] == 0, rows


@pytest.mark.slow
@pytest.mark.regression
def test_while_the_autosave_create_is_in_flight(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 During")
    _open(wimi_page, seeded["session_id"])
    assert wimi_page.eval_js(HOLD_CREATE) is True
    assert wimi_page.eval_js(QUICKEN) is True
    pick_primary_subject(wimi_page, seeded["subject"], seeded["subject_id"])
    assert poll(wimi_page, "window.__g831.started === 1", timeout_ms=10000), (
        "arrange is void: the autosave never called createQuestionEntry")

    real_click(wimi_page, centre_of(wimi_page, "#btn-got-it-right"))
    # The positive control: the press landed while the create was held.
    assert wimi_page.eval_js("window.__g831.done") == 0, (
        "arrange is void: the autosave's create had already finished, so this "
        "measured the other order")
    wait_entries(wimi_page, 1, timeout_ms=CREATE_DELAY_MS + 15000)
    wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave();")
    assert wimi_page.eval_js("window.__g831.started") == 1, (
        "Got it right called createQuestionEntry a second time while the first was in flight")
    rows = entries_of(db, seeded["session_id"])
    assert len(rows) == 1, f"two entries from one question: {rows}"
    assert rows[0]["is_correct"] == 1 and rows[0]["is_draft"] == 0, rows
