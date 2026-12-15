"""#1193 Wave 11: the entry detail page redraws the whole entry when an
assistant changes it, not only its images.

Since #1153 Wave 2 the page re-read its attachments when an assistant added
an image; a change to the entry's text (here, the correct answer) stayed
stale until a reload. An outside client calls the REAL
``propose_entry_change`` on the in-app server:

* the Correct Answer card shows the new answer, with the short highlight;
* the Your Answer card, which the change did not touch, has none.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.screen_driving import call_tool, enable_writes, in_app_server
from _helpers.w114_form_ready import poll

CORRECT = "document.getElementById('correct-answer').textContent.trim()"


@pytest.mark.slow
@pytest.mark.regression
def test_a_change_to_the_text_redraws_the_entry(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W11 detail")
    own = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("entry-detail", query={"entry": own.id})
    assert poll(wimi_page, f"{CORRECT} === 'C'", timeout_ms=30000)

    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "propose_entry_change",
                          {"entry_id": own.id, "correct_answer": "D"})
        assert reply.get("status") == "applied", reply
        assert poll(wimi_page, f"{CORRECT} === 'D'", timeout_ms=15000)
        assert poll(wimi_page, "document.querySelector('[data-testid=detail-correct-answer-card]')"
                               ".classList.contains('assistant-redrawn')", timeout_ms=1500)
    assert wimi_page.eval_js("document.querySelector('[data-testid=detail-user-answer-card]')"
                             ".classList.contains('assistant-redrawn')") is False
