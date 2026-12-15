"""*Export IDs* on a session card has a Mistakes only / All questions switch
(#831, owner comment 14474).

The switch is in the export dialog itself, shown every time a session card
exports, starting on *Mistakes only*. It replaced a question asked
beforehand, and only when the session had a correct answer.

Seeded: one exam with two sessions.

* A **logged** session with two mistakes (``M-1``, ``M-2``) and one correct
  answer (``C-1``): the dialog opens on ``M-1, M-2``; switching to *All
  questions* shows all three, and back again shows two.
* An older (**typed**) session with one mistake (``T-1``): the switch is
  there too, and both choices hold the same one ID.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

EXPORT = '#export-ids-modal'
SWITCH = '[data-testid="export-ids-scope"]'
OUTPUT = "(document.querySelector('#export-ids-modal .export-output')?.value ?? null)"
META = "document.querySelector('[data-testid=\"export-ids-meta\"]').textContent"


def _seed(db) -> tuple:
    exam = db.create_exam_context(exam_name="Export Scope Exam", exam_description="#831")
    subject = db.create_subject_node(exam_context=exam.exam_name, name="ES Subject",
                                     level_type="System")
    logged = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=0,
        session_name="Logged block", date_encountered=date.today(),
        totals_source="logged")
    for qid in ("M-1", "M-2"):
        db.create_question_entry(logged.id, "A", "B", question_id=qid, reflection="r",
                                 explanation="e", primary_subject_ids=[subject.id])
    db.create_question_entry(logged.id, "", "", question_id="C-1",
                             primary_subject_ids=[subject.id], is_correct=True)
    typed = db.create_review_session(
        exam_context_id=exam.id, total_questions=10, total_incorrect=1,
        session_name="Typed block", date_encountered=date.today())
    db.create_question_entry(typed.id, "A", "B", question_id="T-1", reflection="r",
                             explanation="e", primary_subject_ids=[subject.id])
    db.conn.commit()
    return exam.id, logged.id, typed.id


def _export_button(session_id: int) -> str:
    return ('[data-testid="session-card-%d"] '
            '[data-tour-anchor="session-card-export-ids"]' % session_id)


def _open_export(page: WimiPage, session_id: int) -> None:
    page.locator(css=_export_button(session_id)).click()
    assert poll(page, "%s !== null" % OUTPUT, timeout_ms=8000), "no export dialog"


def _close_export(page: WimiPage) -> None:
    page.locator(css='#export-ids-modal .modal-actions .btn-secondary').click()
    assert poll(page, "!document.querySelector(%r)" % EXPORT, timeout_ms=4000)


@pytest.mark.slow
@pytest.mark.regression
def test_the_export_dialog_switches_between_mistakes_and_all_questions(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    exam_id, logged, typed = _seed(wimi_session.user.db)
    wimi_page.goto("session-setup", query={"exam_id": exam_id})
    assert poll(wimi_page, "!!document.querySelector(%r) && !!document.querySelector(%r)"
                " && !document.querySelector('[data-page-gated][inert]')"
                % (_export_button(logged), _export_button(typed)), timeout_ms=20000)

    _open_export(wimi_page, logged)
    assert wimi_page.eval_js("!!document.querySelector(%r)" % SWITCH) is True
    assert wimi_page.eval_js(
        "document.querySelector('[data-testid=\"export-ids-scope-mistakes\"]').checked") is True
    assert wimi_page.eval_js(OUTPUT) == "M-1\nM-2"
    assert wimi_page.eval_js(META) == "2 question IDs"
    labels = wimi_page.eval_js("document.querySelector(%r).textContent" % SWITCH)
    assert "Mistakes only (2)" in labels and "All questions (3)" in labels, labels

    wimi_page.locator(css='[data-testid="export-ids-scope-all"]').click()
    assert poll(wimi_page, "%s === 'M-1\\nM-2\\nC-1'" % OUTPUT, timeout_ms=4000), (
        wimi_page.eval_js(OUTPUT))
    assert wimi_page.eval_js(META) == "3 question IDs"
    wimi_page.locator(css='[data-testid="export-ids-scope-mistakes"]').click()
    assert poll(wimi_page, "%s === 'M-1\\nM-2'" % OUTPUT, timeout_ms=4000)
    _close_export(wimi_page)

    # Every time: the older session's dialog carries the switch too.
    _open_export(wimi_page, typed)
    assert wimi_page.eval_js("!!document.querySelector(%r)" % SWITCH) is True
    assert wimi_page.eval_js(OUTPUT) == "T-1"
    wimi_page.locator(css='[data-testid="export-ids-scope-all"]').click()
    assert wimi_page.eval_js(OUTPUT) == "T-1"
    _close_export(wimi_page)
