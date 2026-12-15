"""#831 Wave 2: the entry browser's Result filter and the Correct marker.

Result is Mistakes by default and remembered (owner). Chosen by keyboard on
its native select: Correct shows the correct answers only, each card saying
Correct in words with no wrong-answer row; the choice survives a reload; the
chip takes it back to Mistakes. A link carrying ``is_correct`` (what a
mistake card sends) lands on it without replacing the remembered choice.
And the #702 empty state: an exam whose entries are all correct shows
nothing on Mistakes and says a filter did it, not that there are no entries.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.entry_header import seed_logged_session
from _helpers.plan_start import choose_by_typing
from _helpers.w114_form_ready import centre_of, poll, real_click

SETTLED = ("typeof entryBrowser !== 'undefined' && entryBrowser.isPageReady"
           " && document.getElementById('loadingState').style.display === 'none'")
SELECT = '[data-testid="browser-filter-result"]'


def _total(page: WimiPage, expected: int) -> int:
    poll(page, f"{SETTLED} && entryBrowser.totalEntries === {expected}", timeout_ms=10000)
    return page.eval_js("entryBrowser.totalEntries")


def _cards(page: WimiPage) -> list[dict]:
    return json.loads(page.eval_js(
        "JSON.stringify([...document.querySelectorAll('.entry-card')].map(c => ({"
        " text: c.innerText,"
        " wrongRow: !!c.querySelector('.answer-row.wrong:not([hidden])')})))"))


def _open(page: WimiPage, query: dict) -> None:
    page.eval_js("window.__previousDocument = true")
    page.goto("entry-browser", query=query)
    assert poll(page, "window.__previousDocument !== true", timeout_ms=10000)
    assert poll(page, SETTLED, timeout_ms=20000), "the entry browser never settled"


@pytest.mark.slow
@pytest.mark.regression
def test_the_result_filter_by_keyboard_and_remembered(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Browse", mistakes=2, correct=1)
    exam = seeded["exam_id"]
    _open(wimi_page, {"exam": exam})

    # Mistakes by default: the two mistakes, no Correct marker.
    assert wimi_page.eval_js(f"document.querySelector('{SELECT}').value") == "mistakes"
    assert _total(wimi_page, 2) == 2
    assert all("Correct\n" not in c["text"] and c["wrongRow"] for c in _cards(wimi_page))
    assert wimi_page.eval_js("document.getElementById('correctCount').textContent") == "1"

    choose_by_typing(wimi_page, SELECT, "Correct")
    assert _total(wimi_page, 1) == 1
    [card] = _cards(wimi_page)
    assert "✓ Correct" in card["text"], card
    assert not card["wrongRow"], "a correct card still shows a wrong answer"
    assert "No reflection added" not in card["text"], card
    chip = wimi_page.eval_js(
        "(() => { const c = document.querySelector('[data-testid=\"browser-filter-chip-result\"]');"
        " return c ? c.firstChild.textContent.trim() : null; })()")
    assert chip == "Result: Correct", chip

    # Remembered across a reload.
    _open(wimi_page, {"exam": exam})
    assert wimi_page.eval_js(f"document.querySelector('{SELECT}').value") == "correct"
    assert _total(wimi_page, 1) == 1

    # The chip takes it back to the default, and that is remembered too.
    real_click(wimi_page, centre_of(wimi_page, '[data-testid="browser-filter-chip-result-remove"]'))
    assert _total(wimi_page, 2) == 2
    assert wimi_page.eval_js(f"document.querySelector('{SELECT}').value") == "mistakes"
    assert db.get_entry_browser_result() == "mistakes"

    # A link's is_correct lands without replacing the remembered choice.
    _open(wimi_page, {"exam": exam, "is_correct": "all"})
    assert _total(wimi_page, 3) == 3
    assert db.get_entry_browser_result() == "mistakes", (
        "a link's Result replaced the one the student chose")


@pytest.mark.slow
@pytest.mark.regression
def test_only_correct_answers_is_a_filter_not_an_empty_exam(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 OnlyRight", correct=2)
    _open(wimi_page, {"exam": seeded["exam_id"]})
    assert _total(wimi_page, 0) == 0
    title = wimi_page.eval_js("document.getElementById('emptyTitle').textContent")
    assert title == "No entries match your filters", title
    # Positive control: an exam with nothing at all still says so.
    empty = db.create_exam_context(exam_name="W831 Nothing", exam_description="")
    db.conn.commit()
    _open(wimi_page, {"exam": empty.id})
    assert poll(wimi_page, "document.getElementById('emptyTitle').textContent === 'No entries yet'",
                timeout_ms=10000), wimi_page.eval_js(
                    "document.getElementById('emptyTitle').textContent")
