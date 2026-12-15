"""Finish session names the draft it refuses on, and the draft can be found.

Reported 2026-11-27 with screenshots: on the empty open slot after 50
logged questions, Finish session said only "1 entry is still a draft", the
footer of that empty slot showed a Draft badge, and the student could not tell
which entry was meant. The draft was entry 39, marked Correct with no primary
subject (a row block results let in). Its dot was a green ring with a check,
the same as every finished correct answer.

Asserted here, through the real page:
- the empty, untouched open slot shows no Draft badge, and it comes back once
  that slot is typed into (the control);
- a correct draft's dot keeps its check and is marked as a draft, by class
  and by name;
- Finish names the entry, its question id and the missing field, and opens it;
- Edit Session says what the draft needs.
"""
from __future__ import annotations

from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.entry_header import press, press_header_action
from _helpers.plan_start import SETUP_READY
from _helpers.w114_form_ready import centre_of, poll, real_click, wait_for_form_ready

BADGE_SHOWN = "!document.getElementById('draft-indicator').classList.contains('hidden')"


def _seed(db) -> dict:
    exam = db.create_exam_context(exam_name="Finish Draft Exam", exam_description="")
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Finish Subject",
                                     level_type="System")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        totals_source="logged", session_name="Finish draft session",
        date_encountered=date.today())
    db.create_question_entry(
        review_session_id=session.id, user_answer="A", correct_answer="B",
        question_id="FIN_Q1", reflection="<p>R</p>", explanation="<p>E</p>",
        primary_subject_ids=[subject.id])
    # The reported shape: right, and no primary subject.
    draft = db.create_question_entry(
        review_session_id=session.id, user_answer="", correct_answer="",
        question_id="FIN_Q2", is_correct=True, primary_subject_ids=[])
    db.create_question_entry(
        review_session_id=session.id, user_answer="", correct_answer="",
        question_id="FIN_Q3", is_correct=True, primary_subject_ids=[subject.id])
    db.conn.commit()
    return {"exam_id": exam.id, "session_id": session.id, "draft_id": draft.id}


def _toast_text(page: WimiPage) -> str:
    return page.eval_js(
        "[...document.querySelectorAll('.toast')].map(t => t.textContent).join(' | ')") or ""


@pytest.mark.slow
@pytest.mark.regression
def test_finish_names_the_draft_and_the_open_slot_is_not_one(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    ids = _seed(db)
    sanity = db.conn.execute("SELECT is_draft FROM question_entries WHERE id = ?",
                             (ids["draft_id"],)).fetchone()[0]
    assert sanity == 1, "arrange is void: a correct entry with no subject should be a draft"

    wimi_page.goto("entry-form", query={"session_id": ids["session_id"]})
    wait_for_form_ready(wimi_page)
    # Continue opens the draft (slot 2): its badge is shown, it is saved.
    assert poll(wimi_page, "EntryState.currentEntryIndex === 1", timeout_ms=5000)
    assert poll(wimi_page, BADGE_SHOWN, timeout_ms=3000), "a saved draft shows no Draft badge"

    # The open slot, untouched: nothing is saved there, so no badge.
    real_click(wimi_page, centre_of(wimi_page, "[data-testid='entry-form-nav-dot-3']"))
    assert poll(wimi_page, "EntryState.currentEntryIndex === 3 && !EntryState.isNavigating",
                timeout_ms=10000)
    wimi_page.wait_for_timeout(300)
    assert not wimi_page.eval_js(BADGE_SHOWN), "the untouched empty slot shows a Draft badge"

    # The draft's dot, seen from elsewhere: a check, and marked a draft.
    dot = wimi_page.eval_js(
        "(() => { const b = document.querySelector('[data-testid=\"entry-form-nav-dot-1\"]');"
        " const s = b.querySelector('.entry-dot');"
        " return {cls: s.className, name: b.getAttribute('aria-label')}; })()")
    assert "correct" in dot["cls"] and "draft" in dot["cls"], dot
    assert dot["name"].endswith("correct, draft"), dot
    finished = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"entry-form-nav-dot-2\"] .entry-dot').className")
    assert "draft" not in finished, f"a finished correct answer is marked a draft: {finished}"

    # Finish: names entry 2, its id and what it lacks, and opens it.
    press_header_action(wimi_page, "entry-form-finish-session-button")
    assert poll(wimi_page, "EntryState.currentEntryIndex === 1 && !EntryState.isNavigating",
                timeout_ms=10000), "Finish session did not open the draft"
    assert poll(wimi_page, "[...document.querySelectorAll('.toast')]"
                           ".some(t => t.textContent.includes('Entry 2'))", timeout_ms=5000), (
        f"Finish did not name the draft: {_toast_text(wimi_page)!r}")
    text = _toast_text(wimi_page)
    assert "Entry 2 (FIN_Q2) needs a primary subject" in text, text

    # Control for the badge rule: typing into the open slot brings it back.
    real_click(wimi_page, centre_of(wimi_page, "[data-testid='entry-form-nav-dot-3']"))
    assert poll(wimi_page, "EntryState.currentEntryIndex === 3 && !EntryState.isNavigating",
                timeout_ms=10000)
    wimi_page.eval_js("document.getElementById('question-id').focus()")
    wimi_page.tab.Input.insertText(text="NEW")
    press(wimi_page, "End")
    assert poll(wimi_page, BADGE_SHOWN, timeout_ms=3000), (
        "a started, incomplete entry no longer shows the Draft badge")


@pytest.mark.slow
@pytest.mark.regression
def test_edit_session_says_what_a_draft_needs(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    ids = _seed(db)
    wimi_page.goto("session-setup", query={"exam_id": ids["exam_id"]})
    assert poll(wimi_page, SETUP_READY, timeout_ms=30000)
    selector = (f"[data-testid='session-card-{ids['session_id']}'] .prev-session-actions"
                " [onclick^='editSession']")
    assert poll(wimi_page, f"!!document.querySelector({selector!r})", timeout_ms=10000)
    real_click(wimi_page, centre_of(wimi_page, selector))
    reason = f"[data-testid='session-edit-entry-draft-reason-{ids['draft_id']}']"
    assert poll(wimi_page, f"!!document.querySelector({reason!r})", timeout_ms=10000), (
        "Edit Session does not say what the draft needs")
    assert wimi_page.eval_js(f"document.querySelector({reason!r}).textContent") == (
        "Needs a primary subject")
    reasons = wimi_page.eval_js(
        "document.querySelectorAll('#edit-session-entry-list .entry-picker-draft-reason').length")
    assert reasons == 1, f"only the one draft should carry a reason, found {reasons}"
