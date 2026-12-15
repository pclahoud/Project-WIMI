"""Settings -> Question Banks: what WIMI remembers about a bank (#831 Wave 4).

Owner 2026-11-19: a bank's remembered category -> subject mappings can be
corrected here (as well as on the next block's card and on an assistant
proposal). The results format is per (bank, exam) (owner, #831 comment
14474): here it is edited, copied to another exam (the format only, never a
category's subject) and forgotten so the next block asks again. The section is collapsed and read when opened; each change saves
itself through its own slot (no data-field). The bank's category text stays
text: a category carrying ``<img onerror>`` never runs.

Opened, Forget, Copy, Edit and Save are pressed and typed with real CDP
input; the subject and copy-to selects are set from the page and its change event dispatched, as
the other select-driven scenarios here do. Every result is read from the
database.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

FRESH_DOC = "typeof window.__wimiPrevDoc === 'undefined' && typeof window.api === 'object'"
EVIL = '<img src="x" onerror="window.__pwned=1">'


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
def test_a_banks_memory_is_listed_corrected_and_forgotten(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name='Step 1')
    second = db.create_exam_context(exam_name='Step 2')
    cardio = db.create_subject_node(exam_context=exam.exam_name, name='Cardio',
                                    level_type='System')
    renal = db.create_subject_node(exam_context=exam.exam_name, name='Renal',
                                   level_type='System')
    bank = db.create_question_source('UWorld', exam_ids=[exam.id])
    db.set_bank_category_subjects(bank.id, exam.id, [
        {'category': 'Cardiology', 'subject_id': cardio.id},
        {'category': EVIL, 'subject_id': renal.id}])
    db.set_bank_result_format(bank.id, exam.id, {'result_column': 'Result',
                                        'category_columns': ['Subject']})

    wimi_page.eval_js("window.__wimiPrevDoc = true")
    wimi_page.goto('settings')
    assert _poll(wimi_page, lambda: wimi_page.eval_js(FRESH_DOC), True) is True
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "!document.querySelector('[data-page-gated][inert]') &&"
        " !!document.querySelector('#questionBankList .qbank-item')"), True), 'gate held'
    wimi_page.locator(testid='settings-nav-question-banks').click()
    memory = f'settings-qbank-memory-{bank.id}'
    assert wimi_page.eval_js(f"!document.querySelector('[data-testid=\"{memory}\"]').open")
    wimi_page.locator(css=f'[data-testid="{memory}"] > summary').click()
    table = f'settings-qbank-mappings-{bank.id}-{exam.id}'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"document.querySelectorAll('[data-testid=\"{table}\"] tbody tr').length"), 2) == 2
    wimi_page.wait_for_timeout(500)  # long enough for a failed image to fire onerror
    shape = wimi_page.eval_js(f"""(() => {{
        const t = document.querySelector('[data-testid="{table}"]');
        const fmt = document.querySelector('[data-testid="settings-qbank-format-{bank.id}"]');
        return {{
          caption: t.querySelector('caption').textContent,
          categories: [...t.querySelectorAll('tbody th')].map(th => th.textContent),
          imgs: t.querySelectorAll('img').length,
          named: [...t.querySelectorAll('select')].every(s => s.getAttribute('aria-label')),
          format: fmt.textContent,
          fields: t.querySelectorAll('[data-field]').length,
        }}; }})()""")
    assert shape['caption'] == 'Step 1'
    assert sorted(shape['categories']) == sorted(['Cardiology', EVIL]), shape
    assert shape['imgs'] == 0 and shape['named'] and shape['fields'] == 0, shape
    assert 'column “Result”' in shape['format'], shape
    assert wimi_page.eval_js("window.__pwned === undefined")

    # Point Cardiology at Renal.
    wimi_page.eval_js(f"""(() => {{
        const row = [...document.querySelectorAll('[data-testid="{table}"] tbody tr')]
            .find(tr => tr.querySelector('th').textContent === 'Cardiology');
        const s = row.querySelector('select');
        s.value = '{renal.id}'; s.dispatchEvent(new Event('change', {{bubbles: true}}));
    }})()""")
    by_label = lambda: {m['category_label']: m['subject_id']
                        for m in db.get_bank_category_subjects(bank.id)}
    assert _poll(wimi_page, lambda: by_label().get('Cardiology'), renal.id) == renal.id

    # Forget the other category, with a real press.
    # The key carries quotes, so the row is found by its text and its button
    # given an id to press; the press itself is real input.
    assert wimi_page.eval_js(f"""(() => {{
        const row = [...document.querySelectorAll('[data-testid="{table}"] tbody tr')]
            .find(tr => tr.querySelector('th').textContent !== 'Cardiology');
        row.querySelector('button').id = 'forget-the-other';
        return true; }})()""")
    wimi_page.locator(css='#forget-the-other').click()
    assert _poll(wimi_page, lambda: sorted(by_label()), ['Cardiology']) == ['Cardiology']

    # Copy the format to Step 2: the format only, never a category's subject.
    key = f'{bank.id}-{exam.id}'
    wimi_page.eval_js(f"""(() => {{
        const s = document.querySelector('[data-testid="settings-qbank-format-copy-to-{key}"]');
        s.value = '{second.id}'; s.dispatchEvent(new Event('change', {{bubbles: true}})); }})()""")
    wimi_page.locator(testid=f'settings-qbank-format-copy-{key}').click()
    assert _poll(wimi_page, lambda: (db.get_bank_result_format(bank.id, second.id) or {})
                 .get('result_column'), 'Result') == 'Result'
    assert db.get_bank_category_subjects(bank.id, second.id) == []
    item2 = f'settings-qbank-format-item-{bank.id}-{second.id}'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector('[data-testid=\"{item2}\"]')"), True)

    # Edit Step 2's format; Step 1's is untouched.
    wimi_page.locator(testid=f'settings-qbank-format-edit-{bank.id}-{second.id}').click()
    wimi_page.locator(testid=f'settings-qbank-format-result-{bank.id}-{second.id}').fill('Status')
    wimi_page.locator(testid=f'settings-qbank-format-save-{bank.id}-{second.id}').click()
    assert _poll(wimi_page, lambda: db.get_bank_result_format(bank.id, second.id)
                 ['result_column'], 'Status') == 'Status'
    assert db.get_bank_result_format(bank.id, exam.id)['result_column'] == 'Result'

    # Forget Step 1's format.
    wimi_page.locator(testid=f'settings-qbank-format-forget-{key}').click()
    assert _poll(wimi_page, lambda: db.get_bank_result_format(bank.id, exam.id), None) is None
    assert db.get_bank_result_format(bank.id, second.id) is not None
    status = wimi_page.eval_js(
        f"document.querySelector('[data-testid=\"settings-qbank-memory-status-{bank.id}\"]')"
        ".textContent")
    assert 'remembered once you save one of its entries' in status, status
