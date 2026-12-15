"""Wave 4's proposal cards in the running review page (#984).

An entry proposal from an outside client carries the student's-words label
beside its explanation and reflection (decision 14), shows the session
first (decision 17), and renders the assistant's text inert: an
``<img onerror>`` in the explanation never runs. An import proposal that
gives an exam its first axis asks the #605 question on the card as a
choice the student answers; Accept is refused until they do.

Mutation check: render a rich field with innerHTML in proposal_cards.js
and the first scenario's ``__pwned`` flag is set.
"""
from __future__ import annotations

from datetime import date

import pytest

from database.proposal_ops_content import STUDENT_WORDS_LABEL, register_all
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

GATE_MS = 60000
EVENT_MS = 15000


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


def _open(page: WimiPage, pid: int):
    page.goto("assistant-proposals")
    _wait(page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
          f" && !!document.querySelector('[data-proposal-id=\"{pid}\"]')", GATE_MS,
          "the review page")


@pytest.mark.slow
@pytest.mark.regression
def test_an_entry_card_labels_the_words_and_renders_the_text_inert(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W4 cards", exam_description="",
                                  hierarchy_levels=["System"])
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                     level_type="System")
    session = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                       total_incorrect=1, session_name="Block W4",
                                       date_encountered=date(2026, 11, 3))
    filed = db.create_proposal("entry.create", {
        "review_session_id": session.id, "user_answer": "A", "correct_answer": "B",
        "explanation": '<b>Bold</b><img src="x" onerror="window.__pwned=1">',
        "reflection": "I rushed.", "primary_subject_ids": [subject.id],
        "words": "unverified"})
    pid = filed["proposal_id"]
    _open(wimi_page, pid)
    wimi_page.wait_for_timeout(500)  # long enough for a failed image to fire onerror
    card = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('[data-proposal-id=\"{pid}\"]');"
        " const labels = [...c.querySelectorAll('dt')].map(d => d.textContent);"
        " return { labels, first: labels[0], bold: c.querySelectorAll('b').length,"
        "  handlers: c.querySelectorAll('[onerror]').length,"
        "  text: c.textContent }; })()")
    assert card["first"] == "Session", card
    assert sum(STUDENT_WORDS_LABEL in label for label in card["labels"]) == 2, card["labels"]
    # The explanation is drawn twice: as text to edit, and rendered "as it
    # will look" through rich_html.js -- the path the mutation targets.
    assert card["bold"] >= 1, card
    assert card["handlers"] == 0
    assert wimi_page.eval_js("window.__pwned === undefined")
    assert "Block W4" in card["text"]


@pytest.mark.slow
@pytest.mark.regression
def test_the_first_axis_question_is_the_students_to_answer(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W4 axes", exam_description="",
                                  hierarchy_levels=["System"])
    old = db.create_subject_node(exam_context=exam.exam_name, name="Old root",
                                 level_type="System")
    filed = db.create_proposal("import.subjects", {"exam_context_id": exam.id, "file": {
        "dimensions": [{"name": "System", "id": "sys",
                        "root_nodes": [{"name": "Cardio", "id": "sys-c"}]}]}})
    pid = filed["proposal_id"]
    _open(wimi_page, pid)
    select = f"#proposal-{pid}-first_axis_choice"
    shape = wimi_page.eval_js(
        f"(() => {{ const s = document.querySelector('{select}');"
        " return s && { tag: s.tagName, value: s.value,"
        "  options: [...s.options].map(o => o.value) }; })()")
    assert shape == {"tag": "SELECT", "value": "",
                     "options": ["", "aside", "move:0"]}, shape
    accept = f'[data-proposal-id="{pid}"] [data-action="accept"]'
    wimi_page.locator(css=accept).click()
    message = _wait(wimi_page, "(() => { const t = document.getElementById("
                    "'proposals-status').textContent; return t || null; })()",
                    EVENT_MS, "the refusal")
    assert "Choose what happens" in message, message
    assert db.fetchone("SELECT dimension_id FROM subject_nodes WHERE id = ?",
                       (old.id,))["dimension_id"] is None

    state = wimi_page.eval_js(
        f"(() => {{ const c = document.querySelector('[data-proposal-id=\"{pid}\"]');"
        f" return {{ status: c && c.dataset.status, has: !!document.querySelector('{select}') }}; }})()")
    assert state == {"status": "pending", "has": True}, state
    chosen = wimi_page.eval_js(f"(() => {{ const s = document.querySelector('{select}');"
                               " s.value = 'move:0'; s.dispatchEvent(new Event('input'));"
                               " return s.value; })()")
    assert chosen == "move:0"
    wimi_page.locator(css=accept).click()
    _wait(wimi_page, f"document.querySelector('[data-proposal-id=\"{pid}\"]')"
          ".dataset.status === 'applied'", EVENT_MS, "the import to be accepted")
    assert db.fetchone("SELECT dimension_id FROM subject_nodes WHERE id = ?",
                       (old.id,))["dimension_id"] is not None
