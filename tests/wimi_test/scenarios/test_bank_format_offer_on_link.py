"""Listing a bank on another exam offers its results format (#831 Wave 4).

Owner, #831 comment 14474: a bank's results format is per (bank, exam).
When a bank that already has a confirmed format on one exam is listed on
another with none, WIMI offers to copy it -- opt-in, "Don't copy" chosen,
the format only and never which subjects the categories go to, and the
dialog says so. Driven through Settings -> Question Banks' exam checkboxes
with real CDP input; a second link with "Don't copy" left chosen copies
nothing, and a bank with no format anywhere offers nothing.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

FRESH_DOC = "typeof window.__wimiPrevDoc === 'undefined' && typeof window.api === 'object'"
OFFER = "!!document.querySelector('[data-testid=\"bank-format-offer\"]')"

#: How the offer is drawn: a fixed, full-window backdrop holding a visible
#: dialog inside the window (review of PR #1076, finding 5: Settings and the
#: Calendar have no shared .modal-backdrop rule, and it was unstyled there).
DRAWN = """(() => {
    const b = document.querySelector('[data-testid="bank-format-offer"]');
    const d = b && b.querySelector('[data-modal-surface]');
    if (!d) return null;
    const cs = getComputedStyle(b), r = d.getBoundingClientRect();
    return {position: cs.position, visible: cs.visibility === 'visible' && cs.display !== 'none',
            // clientWidth, not innerWidth: a classic Windows scrollbar takes
            // 12 px, and a fixed backdrop stops at it (machine B, 1118 of 1130).
            covers: b.getBoundingClientRect().width >= document.documentElement.clientWidth - 1,
            inside: r.width > 0 && r.height > 0 && r.left >= 0 && r.top >= 0
                    && r.right <= document.documentElement.clientWidth && r.bottom <= innerHeight,
            background: getComputedStyle(d).backgroundColor};
})()"""


def _assert_drawn(page: WimiPage) -> None:
    drawn = page.eval_js(DRAWN)
    assert drawn and drawn["position"] == "fixed" and drawn["visible"], drawn
    assert drawn["covers"] and drawn["inside"], drawn
    assert drawn["background"] not in ("rgba(0, 0, 0, 0)", "transparent"), drawn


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


@pytest.mark.slow
@pytest.mark.regression
def test_listing_a_bank_offers_to_copy_its_format_and_only_its_format(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    step1 = db.create_exam_context(exam_name='Step 1')
    step2 = db.create_exam_context(exam_name='Step 2')
    step3 = db.create_exam_context(exam_name='Step 3')
    cardio = db.create_subject_node(exam_context='Step 1', name='Cardio', level_type='System')
    bank = db.create_question_source('UWorld', exam_ids=[step1.id])
    plain = db.create_question_source('Amboss', exam_ids=[step1.id])
    db.set_bank_result_format(bank.id, step1.id, {'result_column': 'Result',
                                                  'category_columns': ['Subject']})
    db.set_bank_category_subjects(bank.id, step1.id,
                                  [{'category': 'Cardiology', 'subject_id': cardio.id}])

    wimi_page.eval_js("window.__wimiPrevDoc = true")
    wimi_page.goto('settings')
    assert _poll(wimi_page, lambda: wimi_page.eval_js(FRESH_DOC), True) is True
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "!document.querySelector('[data-page-gated][inert]') &&"
        " document.querySelectorAll('#questionBankList .qbank-item').length === 2"), True)
    wimi_page.locator(testid='settings-nav-question-banks').click()

    # The bank with a format on Step 1, listed on Step 2: offered.
    wimi_page.locator(testid=f'settings-qbank-exam-{bank.id}-{step2.id}').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(OFFER), True) is True
    text = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"bank-format-offer\"]').textContent")
    assert 'Copy a results format to Step 2?' in text, text
    _assert_drawn(wimi_page)
    assert 'is not copied' in text and 'From Step 1: result from' in text, text
    assert wimi_page.eval_js(
        "document.querySelector('[data-testid=\"bank-format-offer-none\"]').checked") is True
    wimi_page.locator(testid=f'bank-format-offer-{step1.id}').click()
    wimi_page.locator(testid='bank-format-offer-done').click()
    assert _poll(wimi_page, lambda: (db.get_bank_result_format(bank.id, step2.id) or {})
                 .get('result_column'), 'Result') == 'Result'
    assert db.get_bank_category_subjects(bank.id, step2.id) == []
    assert wimi_page.eval_js(OFFER) is False

    # A bank with no format anywhere offers nothing (the dialog above is the
    # positive control: the same press on a bank with a format opened it).
    wimi_page.locator(testid=f'settings-qbank-exam-{plain.id}-{step2.id}').click()
    assert _poll(wimi_page, lambda: step2.id in db.get_question_source(plain.id).exam_ids,
                 True) is True
    wimi_page.wait_for_timeout(800)
    assert wimi_page.eval_js(OFFER) is False

    # Listed on Step 3, "Don't copy" left chosen: nothing is copied.
    wimi_page.locator(testid=f'settings-qbank-exam-{bank.id}-{step3.id}').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(OFFER), True) is True
    wimi_page.locator(testid='bank-format-offer-done').click()
    assert _poll(wimi_page, lambda: wimi_page.eval_js(OFFER), False) is False
    assert step3.id in db.get_question_source(bank.id).exam_ids
    assert db.get_bank_result_format(bank.id, step3.id) is None



@pytest.mark.slow
@pytest.mark.regression
def test_the_offer_is_drawn_as_a_dialog_on_the_calendar(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """The Calendar lists a bank on a plan's exam (its bank From your other
    exams) and shows the same offer; drawn there through the page's own
    copy of bank_format_offer.js, its styles must be the module's."""
    db = wimi_session.user.db
    step1 = db.create_exam_context(exam_name='Cal Step 1')
    step2 = db.create_exam_context(exam_name='Cal Step 2')
    bank = db.create_question_source('Cal UWorld', exam_ids=[step1.id])
    db.set_bank_result_format(bank.id, step1.id, {'result_column': 'Result',
                                                  'category_columns': []})
    wimi_page.goto('calendar')
    assert poll_true(wimi_page, "typeof BankFormatOffer === 'object'"
                     " && !document.querySelector('[data-page-gated][inert]')")
    wimi_page.eval_js(f"window.__offer = BankFormatOffer.afterLink({bank.id}, {step2.id},"
                      " 'Cal UWorld', 'Cal Step 2').then(r => { window.__offerDone = r; })")
    assert poll_true(wimi_page, OFFER), "the Calendar drew no offer"
    _assert_drawn(wimi_page)
    wimi_page.locator(testid=f'bank-format-offer-{step1.id}').click()
    wimi_page.locator(testid='bank-format-offer-done').click()
    assert poll_true(wimi_page, "window.__offerDone && window.__offerDone.copied === true")
    assert db.get_bank_result_format(bank.id, step2.id)['result_column'] == 'Result'


def poll_true(page: WimiPage, expression: str, timeout_ms: int = 15000) -> bool:
    return _poll(page, lambda: page.eval_js(expression) is True, True,
                 timeout_ms=timeout_ms) is True
