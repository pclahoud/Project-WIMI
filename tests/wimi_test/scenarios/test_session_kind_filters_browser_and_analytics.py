"""The entry browser and the analytics dashboard filter by session kind
(#998, owner 2026-11-17).

Seeded: 1 entry from a practice session, 2 from a practice exam, 3 from a
session with no kind. Each select is chosen by typing its label on the
focused, closed select (type-ahead, #995: it fires ``change`` on every
platform without opening the popup).

* Entry browser: Practice exam shows 2 and a chip saying so; Unspecified 3;
  removing the chip returns to all 6.
* Analytics: Total Entries reads 6 unfiltered, and the positive control is
  that same 6 before any choice. Practice exams makes it 2 and shows the note
  naming which cards follow the filter; All sessions puts the 6 back and
  hides the note, so unfiltered is unchanged by the filter's existence.

Before #998 neither page has the select, so each test fails at its first
choice.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.analytics_ready import goto_analytics
from _helpers.plan_start import choose_by_typing
from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

SETTLED = ("typeof entryBrowser !== 'undefined' && entryBrowser.isPageReady"
           " && document.getElementById('loadingState').style.display === 'none'")


def _seed(db) -> int:
    exam = db.create_exam_context(exam_name="Kind Filter Exam", exam_description="#998")
    for kind, n in (("practice", 1), ("practice_exam", 2), (None, 3)):
        s = db.create_review_session(
            exam_context_id=exam.id, total_questions=10, total_incorrect=n,
            session_name=f"{kind or 'old'} session", date_encountered=date.today(),
            session_kind=kind)
        for _ in range(n):
            db.create_question_entry(s.id, "A", "B", reflection="r", explanation="e")
    db.conn.commit()
    return exam.id


def _browser_total(page: WimiPage, expected: int) -> int:
    poll(page, f"{SETTLED} && entryBrowser.totalEntries === {expected}", timeout_ms=8000)
    return page.eval_js("entryBrowser.totalEntries")


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_browser_filters_by_kind(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    exam_id = _seed(wimi_session.user.db)
    wimi_page.goto("entry-browser", query={"exam": exam_id})
    assert poll(wimi_page, SETTLED, timeout_ms=20000), "the entry browser never settled"
    assert _browser_total(wimi_page, 6) == 6

    choose_by_typing(wimi_page, '[data-testid="browser-filter-session-kind"]', "Practice exam")
    assert _browser_total(wimi_page, 2) == 2
    chip = wimi_page.eval_js(
        "(() => { const c = document.querySelector('[data-testid=\"browser-filter-chip-kind\"]');"
        " return c ? c.firstChild.textContent.trim() : null; })()")
    assert chip == "Kind: Practice exam"

    choose_by_typing(wimi_page, '[data-testid="browser-filter-session-kind"]', "Unspecified")
    assert _browser_total(wimi_page, 3) == 3

    real_click(wimi_page, centre_of(wimi_page, '[data-testid="browser-filter-chip-kind-remove"]'))
    assert _browser_total(wimi_page, 6) == 6
    assert wimi_page.eval_js("document.getElementById('sessionKindFilter').value") == "all"


def _total_entries(page: WimiPage, expected: str) -> str:
    poll(page, "document.getElementById('totalEntries').textContent.trim() === %r" % expected,
         timeout_ms=8000)
    return page.eval_js("document.getElementById('totalEntries').textContent.trim()")


@pytest.mark.slow
@pytest.mark.regression
def test_the_analytics_dashboard_filters_by_kind(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    exam_id = _seed(wimi_session.user.db)
    goto_analytics(wimi_page, query={"exam": exam_id})
    assert _total_entries(wimi_page, "6") == "6"
    assert wimi_page.eval_js("document.getElementById('sessionKindNote').hidden") is True

    choose_by_typing(wimi_page, '[data-testid="analytics-session-kind-filter"]', "Practice exams")
    assert _total_entries(wimi_page, "2") == "2"
    note = wimi_page.eval_js(
        "(() => { const n = document.getElementById('sessionKindNote');"
        " return n.hidden ? null : n.textContent; })()")
    assert note and "practice exams only" in note and "every session" in note

    choose_by_typing(wimi_page, '[data-testid="analytics-session-kind-filter"]', "All sessions")
    assert _total_entries(wimi_page, "6") == "6"
    assert wimi_page.eval_js("document.getElementById('sessionKindNote').hidden") is True
