"""Regression: Settings -> Question Banks lists each bank once with its exams (#989).

Owner decision 4: Settings is one of the places a bank is linked to more
exams. Each row carries the exams as checkboxes that save themselves through
``setQuestionSourceExams`` the moment one changes; a bank on no exam reads
*On no exam*; two banks that share a name but were kept apart carry a note.

The checkboxes are pressed with real CDP mouse input (``locator.click``) and
the result is read from the database, then from a fresh page, so a save that
only changed the DOM cannot pass.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

FRESH_DOC = "typeof window.__wimiPrevDoc === 'undefined' && typeof window.api === 'object'"


def _poll(page: WimiPage, read, want, *, timeout_ms: int = 10000):
    elapsed, last = 0, None
    while elapsed < timeout_ms:
        try:
            last = read()
        except Exception:  # context torn down mid-navigation
            last = None
        if last == want:
            return last
        page.wait_for_timeout(100)
        elapsed += 100
    return last


def _open_panel(page: WimiPage, bank_count: int) -> None:
    page.eval_js("window.__wimiPrevDoc = true")
    page.goto('settings')
    assert _poll(page, lambda: page.eval_js(FRESH_DOC), True) is True
    assert _poll(page, lambda: page.eval_js(
        "document.querySelectorAll('#questionBankList .qbank-item').length"),
        bank_count) == bank_count, 'the question bank items never rendered'
    assert _poll(page, lambda: page.eval_js(
        "!document.querySelector('[data-page-gated][inert]')"), True), 'gate held'
    page.locator(testid='settings-nav-question-banks').click()
    assert _poll(page, lambda: page.eval_js(
        "document.querySelector('.settings-panel[data-panel=\"question_banks\"]')"
        ".classList.contains('active')"), True)


def _checked(page: WimiPage, bank_id: int, exam_id: int) -> bool:
    return page.eval_js(
        f"document.querySelector('[data-testid=\"settings-qbank-exam-{bank_id}-{exam_id}\"]').checked")


def _says_no_exam(page: WimiPage, bank_id: int) -> bool:
    return page.eval_js(
        f"(() => {{ const n = document.querySelector('[data-testid=\"settings-qbank-none-{bank_id}\"]');"
        " return !!n && !n.hidden && n.getBoundingClientRect().height > 0; })()")


@pytest.mark.slow
@pytest.mark.regression
def test_exam_checkboxes_save_themselves_and_persist(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    a = db.create_exam_context(exam_name='Step 1').id
    b = db.create_exam_context(exam_name='Step 2 CK').id
    uworld = db.create_question_source('UWorld', exam_ids=[a])
    amboss = db.create_question_source('Amboss')
    # Two banks sharing a name, kept apart (the m040 conflict case).
    kap1 = db.create_question_source('Kaplan', url='https://one.example', exam_ids=[a])
    kap2 = db.create_question_source('kaplan', url='https://two.example', exam_ids=[b])
    exams_of = lambda sid: db.get_question_source(sid).exam_ids

    _open_panel(wimi_page, 4)

    # ---- the starting state is drawn
    assert _checked(wimi_page, uworld.id, a) and not _checked(wimi_page, uworld.id, b)
    assert _says_no_exam(wimi_page, amboss.id)
    assert not _says_no_exam(wimi_page, uworld.id)
    for bank in (kap1, kap2):
        assert wimi_page.eval_js(
            f"!!document.querySelector('[data-testid=\"settings-qbank-shared-name-{bank.id}\"]')")
    assert not wimi_page.eval_js(
        f"!!document.querySelector('[data-testid=\"settings-qbank-shared-name-{uworld.id}\"]')")
    # They save themselves: none may carry data-field (the flat save would
    # post an unknown key for a value another table owns).
    assert wimi_page.eval_js(
        "document.querySelectorAll('.qbank-exams [data-field]').length") == 0

    # ---- Act: list UWorld on Step 2 CK too, by a real click
    wimi_page.locator(testid=f'settings-qbank-exam-{uworld.id}-{b}').click()
    assert _poll(wimi_page, lambda: exams_of(uworld.id), [a, b]) == [a, b]

    # ---- Act: take it off Step 1
    wimi_page.locator(testid=f'settings-qbank-exam-{uworld.id}-{a}').click()
    assert _poll(wimi_page, lambda: exams_of(uworld.id), [b]) == [b]

    # Point the Anki panel at Step 1 and confirm Amboss is not in it yet, so
    # its appearance below can only come from the re-read.
    wimi_page.eval_js(
        f"(() => {{ const s = document.getElementById('anki-template-exam');"
        f" s.value = '{a}'; s.dispatchEvent(new Event('change')); }})()")
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector('#anki-template-list [data-source-id=\"{kap1.id}\"]')"
        f" && !document.querySelector('#anki-template-list [data-source-id=\"{amboss.id}\"]')"),
        True) is True

    # ---- Act: list Amboss on Step 1; "On no exam" goes
    wimi_page.locator(testid=f'settings-qbank-exam-{amboss.id}-{a}').click()
    assert _poll(wimi_page, lambda: exams_of(amboss.id), [a]) == [a]
    assert not _says_no_exam(wimi_page, amboss.id)

    # Nothing was copied.
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"] == 4

    # The Anki panel on the same page re-read its banks (#989).
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector('#anki-template-list [data-source-id=\"{amboss.id}\"]')"),
        True) is True, 'the Anki panel did not re-read its bank list'

    # ---- a fresh page draws what was saved
    _open_panel(wimi_page, 4)
    assert not _checked(wimi_page, uworld.id, a) and _checked(wimi_page, uworld.id, b)
    assert _checked(wimi_page, amboss.id, a)


@pytest.mark.slow
@pytest.mark.regression
def test_delete_names_every_exam_and_deletes_the_bank(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Owner 2026-11-12 (#989): a bank is deleted everywhere here, behind a
    dialog naming every exam it is on. Cancel first, as the control."""
    db = wimi_session.user.db
    a = db.create_exam_context(exam_name='Step 1').id
    b = db.create_exam_context(exam_name='Step 2 CK').id
    shared = db.create_question_source('UWorld', exam_ids=[a, b])
    loose = db.create_question_source('Amboss')
    session = db.create_review_session(exam_context_id=a, total_questions=5,
                                       total_incorrect=1, question_source_id=shared.id)
    db.conn.commit()
    _open_panel(wimi_page, 2)
    modal = "document.querySelector('[data-testid=\"settings-qbank-delete-modal\"]')"

    # ---- the dialog names both exams; Cancel deletes nothing
    wimi_page.locator(testid=f'settings-qbank-delete-{shared.id}').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(f"!!{modal}"), True)
    named = wimi_page.eval_js(
        "[...document.querySelectorAll('[data-testid=\"settings-qbank-delete-exams\"] li')]"
        ".map(li => li.textContent)")
    assert named == ['Step 1', 'Step 2 CK'], named
    assert 'keep their record' in wimi_page.eval_js(f"{modal}.textContent")
    assert wimi_page.eval_js(
        f"{modal}.querySelector('[data-modal-surface]').getAttribute('role')") == 'dialog'
    wimi_page.locator(testid='settings-qbank-delete-cancel').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(f"!{modal}"), True)
    assert db.get_question_source(shared.id) is not None

    # ---- a bank on no exam says so
    wimi_page.locator(testid=f'settings-qbank-delete-{loose.id}').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(f"!!{modal}"), True)
    assert 'on no exam' in wimi_page.eval_js(f"{modal}.textContent")
    wimi_page.locator(testid='settings-qbank-delete-cancel').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(f"!{modal}"), True)

    # ---- confirming deletes the bank everywhere and the list re-renders
    wimi_page.locator(testid=f'settings-qbank-delete-{shared.id}').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(f"!!{modal}"), True)
    wimi_page.locator(testid='settings-qbank-delete-confirm').click()
    assert _poll(wimi_page, lambda: db.get_question_source(shared.id), None) is None
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "document.querySelectorAll('#questionBankList .qbank-item').length"), 1) == 1
    assert db.get_question_sources(exam_context_id=a) == []
    assert db.fetchone("SELECT question_source_id FROM review_sessions WHERE id = ?",
                       (session.id,))["question_source_id"] == shared.id, \
        'the session lost its record of the bank'
    assert db.get_question_source(loose.id) is not None
