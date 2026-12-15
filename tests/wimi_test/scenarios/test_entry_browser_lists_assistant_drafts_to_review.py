"""#1117 Wave 3: *From the assistant, to review*, from the dashboard to the
first draft, with real presses.

Two entries the assistant made (one a correct answer, in a session that
logs every question, so the Result filter's default of Mistakes would hide
it) and one the student made:

* the dashboard's link reads "2 entries from the assistant to review";
* pressing it opens the entry browser with the filter on: exactly the two,
  in the order the assistant made them, the correct one included, with the
  header's count and the filter chip;
* "Go through them in the entry form" opens the first of them.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import assistant_entry, seed_exam
from _helpers.screen_driving import location, press
from _helpers.w114_form_ready import poll, wait_for_form_ready

CARD_IDS = ("[...document.querySelectorAll('#entryGrid [data-entry-id]')]"
            ".map(c => Number(c.dataset.entryId))")


@pytest.mark.slow
@pytest.mark.regression
def test_the_dashboard_link_opens_the_batch_in_order(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W3 review")
    logged = db.create_review_session(
        exam_context_id=seeded["exam"].id, total_questions=1, total_incorrect=0,
        session_name="Logged block", date_encountered=seeded["session"].date_encountered,
        totals_source="logged")
    db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="MINE", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])
    first = assistant_entry(db, seeded, question_id="AI-1")["entry_id"]
    second = assistant_entry(db, seeded, review_session_id=logged.id,
                             question_id="AI-2", is_correct=True)["entry_id"]

    wimi_page.goto("dashboard")
    link = "[data-testid=dashboard-review-link]"
    assert poll(wimi_page, f"!document.querySelector('{link}').hidden", timeout_ms=30000)
    assert wimi_page.eval_js(f"document.querySelector('{link}').textContent") == \
        "2 entries from the assistant to review"
    press(wimi_page, link)
    assert poll(wimi_page, "window.location.pathname.endsWith('entry_browser.html')",
                timeout_ms=30000)
    assert poll(wimi_page, "!document.querySelector('[data-page-gated]').hasAttribute('inert')"
                f" && {CARD_IDS}.length > 0", timeout_ms=30000)
    assert wimi_page.eval_js(CARD_IDS) == [first, second]
    shown = wimi_page.eval_js("""(() => ({
        toggle: document.getElementById('assistantReviewOnly').checked,
        chip: !!document.querySelector('[data-testid=browser-filter-chip-review]'),
        count: document.querySelector('[data-testid=browser-review-count]').textContent,
        stat: !document.getElementById('reviewStat').hidden }))()""")
    assert shown == {"toggle": True, "chip": True, "count": "2", "stat": True}, shown

    start = "[data-testid=browser-review-start]"
    assert poll(wimi_page, f"!document.querySelector('{start}').hidden")
    press(wimi_page, start)
    assert poll(wimi_page, "window.location.pathname.endsWith('question_entry.html')",
                timeout_ms=30000)
    wait_for_form_ready(wimi_page)
    assert location(wimi_page) == (
        f"question_entry.html?session_id={seeded['session'].id}&entry={first}")
    assert wimi_page.eval_js("EntryState.currentEntry.id") == first
