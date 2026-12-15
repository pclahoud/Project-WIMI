"""Regression: the dashboard exam card's "N logged" always read 0 (#686).

``getExamContextStats`` took ``question_count`` from
``len(get_recent_questions(...))``, which reads ``question_analyses`` -- a
table nothing in the application writes -- with ``limit=50``. Entries live
in ``question_entries``, so on every profile WIMI created the card said
"0 logged" however many entries the exam had.

The seed is 55 entries: more than the old cap of 50, so a read that counts
the right table but keeps the limit fails too. Most are drafts, which count
(#12). A second exam's entries are logged as well, so a count that ignored
the exam would read 59 rather than 55.
"""

from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


_ENTRIES_ON_EXAM = 55
_ENTRIES_ON_OTHER_EXAM = 4


def _log(db, exam_id: int, n: int) -> None:
    session = db.create_review_session(
        exam_context_id=exam_id, total_questions=n, total_incorrect=n
    )
    for _ in range(n):
        db.create_question_entry(
            review_session_id=session.id, user_answer="A", correct_answer="B"
        )


def _read_logged(page: WimiPage, exam_id: int) -> str:
    """Poll the stat until the async stats read has filled it in."""
    locator = page.locator(testid=f"dashboard-exam-{exam_id}-logged-count")
    text = ""
    for _ in range(40):
        try:
            text = locator.text().strip()
        except Exception:
            text = ""
        if text:
            return text
        page.wait_for_timeout(250)
    return text


@pytest.mark.slow
@pytest.mark.regression
def test_the_exam_card_counts_the_entries_logged_on_that_exam(
    wimi_session: WimiTestSession,
    wimi_page: WimiPage,
) -> None:
    # ---- Arrange -----------------------------------------------------
    db = wimi_session.user.db
    exam = db.create_exam_context(
        exam_name="Issue 686 Logged Count",
        exam_description="Regression scenario for Forgejo issue #686",
    )
    other = db.create_exam_context(
        exam_name="Issue 686 Other Exam",
        exam_description="Its entries must not reach the first card",
    )
    _log(db, exam.id, _ENTRIES_ON_EXAM)
    _log(db, other.id, _ENTRIES_ON_OTHER_EXAM)

    # Positive control on the seed: the entries really are there.
    seeded = db.fetchone(
        "SELECT COUNT(*) AS n FROM question_entries qe "
        "JOIN review_sessions rs ON rs.id = qe.review_session_id "
        "WHERE rs.exam_context_id = ?",
        (exam.id,),
    )["n"]
    assert seeded == _ENTRIES_ON_EXAM

    # ---- Act ---------------------------------------------------------
    wimi_page.goto("dashboard")
    text = _read_logged(wimi_page, exam.id)
    other_text = _read_logged(wimi_page, other.id)

    # ---- Assert ------------------------------------------------------
    assert text == f"{_ENTRIES_ON_EXAM} logged", (
        f"Exam card reads {text!r}; expected '{_ENTRIES_ON_EXAM} logged'. "
        "'0 logged' is the dead question_analyses read; '50 logged' is its "
        f"limit; '{_ENTRIES_ON_EXAM + _ENTRIES_ON_OTHER_EXAM} logged' would "
        "be a count that ignores the exam (#686)."
    )
    assert other_text == f"{_ENTRIES_ON_OTHER_EXAM} logged", other_text


@pytest.mark.slow
@pytest.mark.regression
def test_a_failed_stats_read_leaves_the_counts_blank_not_zero(
    wimi_session: WimiTestSession,
    wimi_page: WimiPage,
) -> None:
    """A failed read used to paint "0 subjects" / "0 logged" (#686, #289).

    The bridge now reports a failure instead of swallowing it, and the card
    must not turn that into a zero it does not know.
    """
    db = wimi_session.user.db
    exam = db.create_exam_context(
        exam_name="Issue 686 Failed Read",
        exam_description="Stats read made to fail",
    )
    _log(db, exam.id, 3)

    wimi_page.goto("dashboard")
    # Positive control: the card fills in normally first.
    assert _read_logged(wimi_page, exam.id) == "3 logged"

    wimi_page.eval_js(
        "(async () => {"
        "  api.getExamContextStats = async () => { throw new Error('stats failed'); };"
        "  await loadExams();"
        "})()",
        await_promise=True,
    )
    subject = wimi_page.locator(
        testid=f"dashboard-exam-{exam.id}-subject-count"
    ).text().strip()
    logged = wimi_page.locator(
        testid=f"dashboard-exam-{exam.id}-logged-count"
    ).text().strip()
    assert (subject, logged) == ("", ""), (
        f"A failed stats read painted {subject!r} / {logged!r}; the card "
        "must leave both blank rather than claim zero (#686)."
    )
