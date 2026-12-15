"""#831 Wave 2: Session setup asks for no totals, and starts a new session.

A new session counts its questions from the entries logged in it, so the
form has no Total Questions or Questions Incorrect, and Start, pressed for
real, creates a logged session at 0 questions. Its card counts Questions,
Right and Wrong from its entries, with no percentage to show; an older
session's card beside it keeps Total / Incorrect / Logged and its bar.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.entry_header import seed_logged_session
from _helpers.plan_start import SETUP_READY, choose_bank, press_start
from _helpers.w114_form_ready import poll


def _card_text(page: WimiPage, session_id: int) -> str:
    return page.eval_js(
        f"document.querySelector('[data-testid=\"session-card-{session_id}\"]')?.innerText || ''")


@pytest.mark.slow
@pytest.mark.regression
def test_start_needs_no_totals_and_makes_a_logged_session(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W831 Setup", exam_description="")
    db.create_question_source(source_name="W831 Bank", exam_ids=[exam.id])
    db.conn.commit()

    wimi_page.goto("session-setup", query={"exam_id": exam.id})
    assert poll(wimi_page, SETUP_READY + " && !!SessionState.sourceSelect", timeout_ms=30000)
    assert wimi_page.eval_js(
        "!document.getElementById('session-total-questions')"
        " && !document.getElementById('session-total-incorrect')"), (
        "a new session is counted from its entries; the form must not ask for totals")

    choose_bank(wimi_page, "W831 Bank")
    press_start(wimi_page)
    assert poll(wimi_page, "window.location.href.includes('question_entry.html')",
                timeout_ms=15000), "Start did not leave Session setup"
    row = db.fetchone("SELECT id, totals_source FROM review_sessions WHERE exam_context_id = ?",
                      (exam.id,))
    assert row is not None and row["totals_source"] == "logged", row
    session = db.get_review_session(row["id"])
    assert (session.total_questions, session.total_incorrect) == (0, 0)


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_session_card_counts_right_and_wrong(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Card", mistakes=2, correct=3)
    typed = db.create_review_session(
        exam_context_id=seeded["exam_id"], total_questions=20, total_incorrect=4,
        session_name="W831 typed", date_encountered=date.today())
    db.conn.commit()

    wimi_page.goto("session-setup", query={"exam_id": seeded["exam_id"]})
    assert poll(wimi_page, SETUP_READY, timeout_ms=30000)
    assert poll(wimi_page, f"!!document.querySelector('[data-testid=\"session-card-{seeded['session_id']}\"]')",
                timeout_ms=10000)
    logged = _card_text(wimi_page, seeded["session_id"])
    stats = json.loads(wimi_page.eval_js(
        f"JSON.stringify([...document.querySelectorAll('[data-testid=\"session-card-{seeded['session_id']}\"]"
        " .prev-session-stat')].map(s => s.innerText.replace(/\\s+/g, ' ').trim()))"))
    assert stats == ["Questions 5", "Right 3", "Wrong 2"], stats
    assert "% complete" not in logged, f"a new session has no percentage to show: {logged!r}"

    # Positive control for the absence above: the older card keeps its bar.
    older = _card_text(wimi_page, typed.id)
    assert "Logged" in older and "% complete" in older, older
