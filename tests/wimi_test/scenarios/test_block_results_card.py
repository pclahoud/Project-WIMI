"""A block's results on the review page (#831 Wave 4).

One proposal, one table, one Accept. The table counts the rows in its
caption, names the entry a row was matched to, and gives every select an
accessible name. On the bank's first block the card shows how WIMI read the
table, with nothing to check before Accept (owner 2026-11-25, #1117). The
student chooses a subject, adds a matched row anyway and accepts: the entries
are written, and the format is remembered only once the student saves one of
them (owner: "Once I Save one"). Undo puts the format back and keeps the
saved entry. A bank category carrying ``<img onerror>`` stays text.

Mutation check: set the category cell with innerHTML in
proposal_cards_block_results.js and ``__pwned`` is set.
"""
from __future__ import annotations

from datetime import date

import pytest

from database.proposal_ops_content import register_all
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

GATE_MS = 60000
EVENT_MS = 15000
FORMAT = {"result_column": "Result", "category_columns": ["Subject"],
          "question_id_column": "ID"}
EVIL = '<img src="x" onerror="window.__pwned=1">'


def _wait(page: WimiPage, expression: str, ms: int, what: str):
    for _ in range(ms // 100):
        value = page.eval_js(expression)
        if value:
            return value
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture(autouse=True)
def _ops():
    register_all()


def _entries(db, session_id):
    return db.fetchall("SELECT question_id, is_correct FROM question_entries"
                       " WHERE review_session_id = ? ORDER BY entry_order, id",
                       (session_id,))


def _status(page: WimiPage, previous: str = "") -> str:
    return _wait(page, "(() => { const t = document.getElementById('proposals-status')"
                 f".textContent; return t && t !== {previous!r} ? t : null; }})()",
                 EVENT_MS, "the page to answer")


@pytest.mark.slow
@pytest.mark.regression
def test_the_block_card_checks_matches_confirms_accepts_and_undoes(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W4 block", exam_description="",
                                  hierarchy_levels=["System"])
    cardio = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                    level_type="System")
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System")
    bank = db.create_question_source("QBank W4", exam_ids=[exam.id])
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        question_source_id=bank.id, session_name="Block W4",
        date_encountered=date(2026, 11, 3), totals_source="logged")
    db.create_question_entry(review_session_id=session.id, user_answer="",
                             correct_answer="", question_id="1001", is_correct=True,
                             primary_subject_ids=[cardio.id])
    filed = db.create_proposal("entry.block_results", {
        "review_session_id": session.id, "bank_label": "QBank W4", "format": FORMAT,
        "rows": [
            {"position": 1, "bank_qid": "1001", "result": "correct",
             "bank_category": "Cardiology", "subject_id": cardio.id},
            {"position": 2, "bank_qid": "1002", "result": "incorrect",
             "bank_category": "Cardiology", "subject_id": cardio.id},
            {"position": 3, "bank_qid": "1003", "result": "correct",
             "bank_category": EVIL},
        ]})
    pid, batch = filed["proposal_id"], filed["batch_id"]
    wimi_page.goto("assistant-proposals")
    card_q = f'[data-proposal-id="{pid}"]'
    _wait(wimi_page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
          f" && !!document.querySelector('{card_q} .block-results-table')", GATE_MS,
          "the block card")
    wimi_page.wait_for_timeout(500)  # long enough for a failed image to fire onerror
    shape = wimi_page.eval_js(f"""(() => {{
        const c = document.querySelector('{card_q}');
        const selects = [...c.querySelectorAll('.block-results-table select')];
        return {{
          caption: c.querySelector('.block-results-table caption').textContent,
          match: c.querySelector('[data-testid="block-row-r1"] .block-match').textContent,
          action1: c.querySelector('[data-testid="block-row-r1"] .block-action').value,
          selects: selects.length,
          named: selects.filter(s => (s.getAttribute('aria-label') || '').length > 10).length,
          category3: c.querySelector('[data-testid="block-row-r3"] .block-category').textContent,
          imgs: c.querySelectorAll('img').length,
          confirm: c.querySelectorAll('input[type="checkbox"]').length,
          line: c.querySelector('[data-testid="block-format-line"]').textContent,
          heading: c.querySelector('.proposal-block-field .proposal-block-title').textContent,
        }}; }})()""")
    assert shape["caption"] == "3 questions: 1 right and 1 wrong to add, 1 skipped.", shape
    assert shape["match"] == "Matched your entry 1001, by question id.", shape
    assert shape["action1"] == "skip"
    assert shape["selects"] == 9 and shape["named"] == 9, shape
    assert shape["category3"] == EVIL and shape["imgs"] == 0, shape
    assert shape["confirm"] == 0 and "Result" in shape["line"], shape
    assert wimi_page.eval_js("window.__pwned === undefined")

    # A row with no subject does not stop Accept (owner 2026-11-21, #831); the
    # card says it will be a draft.
    needing = wimi_page.eval_js(
        f"document.querySelector('{card_q} [data-testid=\"block-results-needing\"]').textContent")
    assert needing.startswith("1 question to add has no subject. It is saved as a draft"), needing
    accept = f'{card_q} [data-action="accept"]'

    # Choose a subject for row 3 and add the matched row anyway.
    wimi_page.eval_js(f"""(() => {{
        const c = document.querySelector('{card_q}');
        const pick = (row, cls, value) => {{
          const s = c.querySelector(`[data-testid="block-row-${{row}}"] .${{cls}}`);
          s.value = String(value); s.dispatchEvent(new Event('change', {{bubbles: true}}));
        }};
        pick('r3', 'block-subject', {renal.id});
        pick('r1', 'block-action', 'log');
    }})()""")
    _wait(wimi_page, f"document.querySelector('{card_q} [data-testid=\"block-row-r3\"]"
          f" .block-subject').value === '{renal.id}'", EVENT_MS, "the subject list")
    wimi_page.locator(css=accept).click()
    _wait(wimi_page, f"document.querySelector('{card_q}') &&"
          f" document.querySelector('{card_q}').dataset.status === 'applied'",
          EVENT_MS, "the block to be accepted")
    rows = _entries(db, session.id)
    assert [(r["question_id"], r["is_correct"]) for r in rows] == [
        ("1001", 1), ("1001", 1), ("1002", 0), ("1003", 1)], rows
    assert db.get_bank_result_format(bank.id, exam.id) is None
    # The student's own Save of one of them is what remembers the format.
    saved = db.fetchone("SELECT id FROM question_entries WHERE review_session_id = ?"
                        " AND question_id = '1002'", (session.id,))["id"]
    db.finish_assistant_review(saved)
    assert db.get_bank_result_format(bank.id, exam.id)["result_column"] == "Result"

    undo = f'[data-batch-id="{batch}"] [data-action="undo-batch"]'
    _wait(wimi_page, f"!!document.querySelector('{undo}')", EVENT_MS, "Undo")
    wimi_page.locator(css=undo).click()
    _wait(wimi_page, f"document.querySelector('{card_q}') &&"
          f" document.querySelector('{card_q}').dataset.status === 'undone'",
          EVENT_MS, "the undo")
    assert [r["question_id"] for r in _entries(db, session.id)] == ["1001", "1002"]
    assert db.get_bank_result_format(bank.id, exam.id) is None
    assert wimi_page.eval_js("window.__pwned === undefined")
