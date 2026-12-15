"""Settings: what the assistant remembers, edited and deleted (#1089).

Owner, 2026-11-21: the assistant keeps memories per question bank, per exam
and general in the profile; the default taken for what was left open is
that every memory is listed for the student, who can edit or delete it.
Settings, Assistant lists them grouped by scope, and each bank's "What WIMI
remembers about this bank" in Settings, Question Banks lists that bank's.
Edit, Save, Delete and Delete for good are pressed and typed with real CDP
input, and every result is read from the database. Since the owner's "yes"
to adding by hand (2026-11-21) it also adds one under the bank and one for
an exam in Settings, Assistant (the scope select is set from the page, as
the other select-driven scenarios here do). A memory's text came
from a model, so one carrying ``<img onerror>`` must stay text.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

FRESH_DOC = "typeof window.__wimiPrevDoc === 'undefined' && typeof window.api === 'object'"
EVIL = 'Results <img src="x" onerror="window.__pwned=1"> are in column three.'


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


def _groups(page: WimiPage):
    return page.eval_js("""[...document.querySelectorAll(
        '#assistant-memories [data-testid="assistant-memory-group"]')].map(g => [
          g.querySelector('h4').textContent,
          [...g.querySelectorAll('[data-testid="assistant-memory-text"]')].map(p => p.textContent)])""")


@pytest.mark.slow
@pytest.mark.regression
def test_the_assistants_memories_are_listed_edited_and_deleted(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name='Step 1')
    bank = db.create_question_source('AMBOSS', url='https://amboss.com', exam_ids=[exam.id])
    general = db.add_assistant_memory('general', 'Answer in short bullets.')
    on_exam = db.add_assistant_memory('exam', 'Blocks are 40 questions.', exam_id=exam.id)
    on_bank = db.add_assistant_memory('bank', EVIL, bank_id=bank.id)

    wimi_page.eval_js("window.__wimiPrevDoc = true")
    wimi_page.goto('settings')
    assert _poll(wimi_page, lambda: wimi_page.eval_js(FRESH_DOC), True) is True
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        "!document.querySelector('[data-page-gated][inert]')"), True), 'gate held'
    wimi_page.locator(testid='settings-nav-assistant').click()
    want = [['In general', ['Answer in short bullets.']],
            ['For the exam Step 1', ['Blocks are 40 questions.']],
            ['For the question bank AMBOSS', [EVIL]]]
    assert _poll(wimi_page, lambda: _groups(wimi_page), want) == want
    wimi_page.wait_for_timeout(500)  # long enough for a failed image to fire onerror
    assert wimi_page.eval_js(
        "window.__pwned === undefined && !document.querySelector('#assistant-memories img')"
        " && !document.querySelector('#assistant-settings [data-field]')")

    # Edit the general memory with real typing, then Save.
    row = f'[data-memory-id="{general["id"]}"]'
    wimi_page.locator(css=f'#assistant-memories {row} [data-testid="assistant-memory-edit"]').click()
    wimi_page.locator(css=f'#assistant-memories {row} [data-testid="assistant-memory-field"]').fill(
        'Answer in two sentences at most.')
    wimi_page.locator(css=f'#assistant-memories {row} [data-testid="assistant-memory-save"]').click()
    assert _poll(wimi_page, lambda: db.get_assistant_memory(general['id'])['text'],
                 'Answer in two sentences at most.') == 'Answer in two sentences at most.'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"document.querySelector('#assistant-memories {row} "
        "[data-testid=\"assistant-memory-text\"]').textContent"),
        'Answer in two sentences at most.')

    # An edit that looks like a password is refused, with a sentence, and nothing changes.
    wimi_page.locator(css=f'#assistant-memories {row} [data-testid="assistant-memory-edit"]').click()
    wimi_page.locator(css=f'#assistant-memories {row} [data-testid="assistant-memory-field"]').fill(
        'password: Tr0ub4dor&3')
    wimi_page.locator(css=f'#assistant-memories {row} [data-testid="assistant-memory-save"]').click()
    status = '[data-testid="assistant-memories-status"]'
    said = _poll(wimi_page, lambda: 'password' in (wimi_page.eval_js(
        f"document.querySelector('#assistant-memories {status}').textContent") or ''), True)
    assert said is True
    assert db.get_assistant_memory(general['id'])['text'] == 'Answer in two sentences at most.'

    # Delete the exam memory: Delete asks once, Delete for good deletes.
    exam_row = f'[data-memory-id="{on_exam["id"]}"]'
    wimi_page.locator(css=f'#assistant-memories {exam_row} [data-testid="assistant-memory-delete"]').click()
    assert db.get_assistant_memory(on_exam['id']) is not None  # not yet
    wimi_page.locator(
        css=f'#assistant-memories {exam_row} [data-testid="assistant-memory-delete-confirm"]').click()
    assert _poll(wimi_page, lambda: db.get_assistant_memory(on_exam['id']) is None, True) is True
    assert _poll(wimi_page, lambda: [g[0] for g in _groups(wimi_page)],
                 ['In general', 'For the question bank AMBOSS'])

    # The bank's own section in Question Banks lists its memory, and deletes it.
    wimi_page.locator(testid='settings-nav-question-banks').click()
    memory = f'settings-qbank-memory-{bank.id}'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"!!document.querySelector('[data-testid=\"{memory}\"]')"), True)
    wimi_page.locator(css=f'[data-testid="{memory}"] > summary').click()
    section = f'[data-testid="settings-qbank-assistant-memories-{bank.id}"]'
    assert _poll(wimi_page, lambda: wimi_page.eval_js(
        f"[...document.querySelectorAll('{section} [data-testid=\"assistant-memory-text\"]')]"
        ".map(p => p.textContent)"), [EVIL]) == [EVIL]
    bank_row = f'{section} [data-memory-id="{on_bank["id"]}"]'
    wimi_page.locator(css=f'{bank_row} [data-testid="assistant-memory-delete"]').click()
    wimi_page.locator(css=f'{bank_row} [data-testid="assistant-memory-delete-confirm"]').click()
    assert _poll(wimi_page, lambda: db.get_assistant_memory(on_bank['id']) is None, True) is True
    assert wimi_page.eval_js("window.__pwned === undefined")
    assert [m['id'] for m in db.list_assistant_memories()] == [general['id']]

    # Owner, 2026-11-21: "yes" to adding by hand. Under the bank, for that bank.
    add = f'qbank-{bank.id}-assistant-memory-add'
    wimi_page.locator(testid=f'{add}-open').click()
    wimi_page.locator(testid=f'{add}-text').fill('The block list is under My study.')
    wimi_page.locator(testid=f'{add}-save').click()
    assert _poll(wimi_page, lambda: [(m['scope'], m['question_source_id'], m['text'])
                                     for m in db.list_assistant_memories('bank')],
                 [('bank', bank.id, 'The block list is under My study.')])

    # In Settings, Assistant: one for a chosen exam, with real typing.
    wimi_page.locator(testid='settings-nav-assistant').click()
    wimi_page.locator(testid='assistant-memories-add-open').click()
    wimi_page.eval_js("""(() => {
        const s = document.querySelector('[data-testid="assistant-memories-add-scope"]');
        s.value = 'exam'; s.dispatchEvent(new Event('change', {bubbles: true})); })()""")
    assert wimi_page.eval_js(
        "!document.querySelector('[data-testid=\"assistant-memories-add-exam\"]').hidden")
    wimi_page.locator(testid='assistant-memories-add-text').fill('Blocks are timed.')
    wimi_page.locator(testid='assistant-memories-add-save').click()
    assert _poll(wimi_page, lambda: [(m['exam_context_id'], m['text'])
                                     for m in db.list_assistant_memories('exam')],
                 [(exam.id, 'Blocks are timed.')])
    assert _poll(wimi_page, lambda: [g[0] for g in _groups(wimi_page)],
                 ['In general', 'For the exam Step 1', 'For the question bank AMBOSS'])
    assert not wimi_page.eval_js("!!document.querySelector('#assistant-settings [data-field]')")
