"""Regression: session setup lists a bank from another exam, and the Add
Source modal takes a web address and exams (#989, owner decision 4).

* *Add from your other exams* offers the banks listed on other exams only,
  and picking one lists it on this exam with ``addQuestionSourceToExam``. It
  never copies the bank: the row count is the same afterwards.
* The Add Source modal (the owner's own words: *"should have the ability to
  define the source link and the exams"*) saves the address, normalised as
  Settings does, and the checked exams, with this exam checked to start.

Clicks are real CDP mouse input and text is typed with ``Input.insertText``
after a real click into the field; results are read from the database.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


def _poll(page: WimiPage, read, want, *, timeout_ms: int = 15000):
    elapsed, last = 0, None
    while elapsed < timeout_ms:
        try:
            last = read()
        except Exception:
            last = None
        if last == want:
            return last
        page.wait_for_timeout(100)
        elapsed += 100
    return last


def _open(page: WimiPage, exam_id: int) -> None:
    page.goto('session-setup', query={'exam_id': exam_id})
    assert _poll(page, lambda: page.eval_js(
        "!document.querySelector('[data-page-gated][inert]')"
        " && typeof SessionState !== 'undefined' && SessionState.isLoading === false"),
        True, timeout_ms=30000), 'session setup never became ready'


def _type(page: WimiPage, testid_or_css: dict, text: str) -> None:
    page.locator(**testid_or_css).click()
    page.tab._tab.Input.insertText(text=text)


def _settled(page: WimiPage, modal_id: str) -> None:
    """Wait until a session-setup dialog is open and has finished sliding in.

    ``.modal`` enters with ``translateY(-1.25rem)`` -> 0 while the backdrop
    fades, so a click aimed at a row of a dialog still moving can land where
    the row was and press nothing (#117's class). Measured while moving to
    Qt 6.11 (#993): the Manage Sources -> Edit step lost its click 3 runs in
    4 on Qt 6.9 too, with Manage Sources still active and Edit never opened.
    """
    assert _poll(page, lambda: page.eval_js(
        f"(() => {{ const b = document.getElementById('{modal_id}');"
        " if (!b || !b.classList.contains('active')) return false;"
        " const m = b.querySelector('.modal');"
        " const t = getComputedStyle(m).transform;"
        " return getComputedStyle(b).opacity === '1'"
        " && (t === 'none' || t === 'matrix(1, 0, 0, 1, 0, 0)'); })()"),
        True), f'{modal_id} never finished opening'


def _visible(page: WimiPage, testid: str) -> bool:
    return page.eval_js(
        f"(() => {{ const n = document.querySelector('[data-testid=\"{testid}\"]');"
        " return !!n && !n.hidden && n.getBoundingClientRect().height > 0; })()")


@pytest.mark.slow
@pytest.mark.regression
def test_add_from_your_other_exams_lists_a_bank_without_copying_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    here = db.create_exam_context(exam_name='Step 1').id
    there = db.create_exam_context(exam_name='Step 2 CK').id
    mine = db.create_question_source('UWorld', exam_ids=[here])
    other = db.create_question_source('Amboss', exam_ids=[there])
    rows_before = db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"]

    _open(wimi_page, here)
    assert _poll(wimi_page, lambda: _visible(wimi_page, 'session-source-other-exams'), True), \
        'the "Add from your other exams" choice is not offered'

    wimi_page.locator(testid='session-source-other-exams').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "document.getElementById('other-exam-sources-modal').classList.contains('active')"), True)
    offered = wimi_page.eval_js(
        "[...document.querySelectorAll('#other-exam-sources-list [data-testid]')]"
        ".map(n => n.getAttribute('data-testid'))")
    assert offered == [f'session-source-other-{other.id}'], \
        f'only banks NOT on this exam are offered: {offered}'

    _settled(wimi_page, 'other-exam-sources-modal')
    wimi_page.locator(testid=f'session-source-other-{other.id}').click()

    assert _poll(wimi_page, lambda: db.get_question_source(other.id).exam_ids,
                 [here, there]) == [here, there]
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"] == rows_before, \
        'a bank from another exam was copied instead of listed'
    assert db.get_question_source(mine.id).exam_ids == [here]
    # The picker now offers and selects it, and nothing is left to add.
    assert _poll(wimi_page, lambda: wimi_page.eval_js("SessionState.selectedSourceId"),
                 other.id) == other.id
    assert _poll(wimi_page, lambda: _visible(wimi_page, 'session-source-other-exams'), False) \
        is False


@pytest.mark.slow
@pytest.mark.regression
def test_remove_from_this_exam_keeps_the_bank_on_its_other_exams(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """Owner 2026-11-12 (#989): Manage Sources' button only takes the bank
    off this exam. The dialog names the exams it stays on; afterwards the
    picker drops it and "Add from your other exams" offers it back."""
    db = wimi_session.user.db
    here = db.create_exam_context(exam_name='Step 1').id
    there = db.create_exam_context(exam_name='Step 2 CK').id
    shared = db.create_question_source('UWorld', exam_ids=[here, there])
    session = db.create_review_session(exam_context_id=here, total_questions=5,
                                       total_incorrect=1, question_source_id=shared.id)
    db.conn.commit()

    _open(wimi_page, here)
    assert _poll(wimi_page, lambda: _visible(wimi_page, 'session-source-other-exams'), False) \
        is False, 'nothing to add while the only bank is already here'

    wimi_page.locator(css='#btn-manage-sources').click()
    _settled(wimi_page, 'manage-sources-modal')
    wimi_page.locator(css=f'[data-testid="source-item-{shared.id}"] button').click()
    _settled(wimi_page, 'edit-source-modal')
    wimi_page.locator(testid='session-source-remove').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "document.getElementById('delete-source-modal').classList.contains('active')"), True)
    said = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"session-source-remove-elsewhere\"]').textContent")
    assert 'Step 2 CK' in said and 'Step 1' not in said, said

    _settled(wimi_page, 'delete-source-modal')
    wimi_page.locator(testid='session-source-remove-confirm').click()

    assert _poll(wimi_page, lambda: db.get_question_source(shared.id).exam_ids,
                 [there]) == [there]
    assert db.get_question_source(shared.id) is not None, 'the bank was deleted, not removed'
    assert db.fetchone("SELECT question_source_id FROM review_sessions WHERE id = ?",
                       (session.id,))["question_source_id"] == shared.id
    # The picker refreshed: the bank is gone from it and offered back.
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "SessionState.sources.map(s => s.id)"), []) == []
    assert _poll(wimi_page, lambda: _visible(wimi_page, 'session-source-other-exams'), True) \
        is True


@pytest.mark.slow
@pytest.mark.regression
def test_the_add_source_modal_saves_the_address_and_the_exams(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    here = db.create_exam_context(exam_name='Step 1').id
    there = db.create_exam_context(exam_name='Step 2 CK').id
    db.create_exam_context(exam_name='Shelf')

    _open(wimi_page, here)
    wimi_page.locator(testid='session-add-source').click()
    _settled(wimi_page, 'add-source-modal')
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "document.getElementById('add-source-modal').classList.contains('active')"
        " && document.querySelectorAll('#new-source-exam-list input').length === 3"), True)

    # This exam starts checked, the others not.
    checked = lambda: wimi_page.eval_js(
        "[...document.querySelectorAll('#new-source-exam-list input:checked')].map(i => +i.value)")
    assert checked() == [here]

    _type(wimi_page, {'css': '#new-source-name'}, 'NBME Forms')
    _type(wimi_page, {'testid': 'session-new-source-url'}, 'nbme.example')
    wimi_page.locator(testid=f'session-new-source-exam-{there}').click()
    assert sorted(checked()) == sorted([here, there])
    wimi_page.locator(css='#add-source-save').click()

    read = lambda: [(s.source_name, s.url, s.exam_ids)
                    for s in db.get_question_sources() if s.source_name == 'NBME Forms']
    want = [('NBME Forms', 'https://nbme.example', sorted([here, there]))]
    assert _poll(wimi_page, read, want) == want
    # It is on this exam, so the picker selected it.
    created = db.get_question_sources(exam_context_id=there)[0].id
    assert _poll(wimi_page, lambda: wimi_page.eval_js("SessionState.selectedSourceId"),
                 created) == created
