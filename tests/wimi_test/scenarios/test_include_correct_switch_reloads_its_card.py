"""A mistake card counts mistakes by default; its *Include correct answers*
switch adds the questions logged as answered correctly, and the choice
outlives a reload (#831 Wave 1, owner 2026-11-17).

Seeded: one exam, one subject, one **logged** session holding 2 mistakes and
3 correct answers, all on that subject.

* Dashboard: the By Subject centre and Total Entries read 2 (the positive
  control: the page counted mistakes and found them). A real click on the By
  Subject switch makes both 5 (the overview follows By Subject). The choice
  is in ``include_correct_by_view``, and after a reload the box is still
  checked and the centre still 5. Unchecking puts 2 back.
* Deep dive: one switch for the page; Total Mistakes 2, then 5.

Before #831 Wave 1 the cards counted every entry (5 at first) and no switch
existed, so each test fails at its first assertion.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.analytics_ready import goto_analytics
from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

BY_SUBJECT = '[data-testid="include-correct-analytics-by-subject"]'
DEEP_DIVE = '[data-testid="include-correct-deep-dive"]'


def _seed(db) -> tuple:
    exam = db.create_exam_context(exam_name="Correct Switch Exam",
                                  exam_description="#831 Wave 1")
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Switch Cardio",
                                     level_type="System")
    s = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=0,
        session_name="logged session", date_encountered=date.today(),
        totals_source="logged")
    for _ in range(2):
        db.create_question_entry(s.id, "A", "B", reflection="r", explanation="e",
                                 primary_subject_ids=[subject.id])
    for _ in range(3):
        db.create_question_entry(s.id, "", "", primary_subject_ids=[subject.id],
                                 is_correct=True)
    db.conn.commit()
    return exam.id, subject.id


def _text_is(page: WimiPage, element_id: str, expected: str) -> str:
    poll(page, "(document.getElementById(%r)?.textContent || '').trim() === %r"
         % (element_id, expected), timeout_ms=8000)
    return page.eval_js("(document.getElementById(%r)?.textContent || '').trim()"
                        % element_id)


def _checked(page: WimiPage, selector: str):
    return page.eval_js("document.querySelector(%r)?.checked ?? null" % selector)


def _stored(db) -> dict:
    row = db.fetchone("SELECT include_correct_by_view FROM user_preferences")
    return json.loads(row["include_correct_by_view"] or "{}")


@pytest.mark.slow
@pytest.mark.regression
def test_the_by_subject_switch_reloads_its_card_and_is_remembered(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam_id, _ = _seed(db)
    goto_analytics(wimi_page, query={"exam": exam_id})
    assert _text_is(wimi_page, "totalEntriesCenter", "2") == "2"
    assert _text_is(wimi_page, "totalEntries", "2") == "2"
    assert _checked(wimi_page, BY_SUBJECT) is False

    real_click(wimi_page, centre_of(wimi_page, BY_SUBJECT))
    assert _text_is(wimi_page, "totalEntriesCenter", "5") == "5"
    assert _text_is(wimi_page, "totalEntries", "5") == "5"
    assert poll(wimi_page, "document.querySelector(%r).checked === true" % BY_SUBJECT,
                timeout_ms=2000)
    # The card reloads before the save returns (it is optimistic), so wait
    # for the row rather than assuming it.
    waited = 0
    while _stored(db).get("analytics.by_subject") is not True and waited < 5000:
        wimi_page.wait_for_timeout(50)
        waited += 50
    assert _stored(db) == {"analytics.by_subject": True}
    # Another card's switch is untouched: one view, one choice.
    assert _checked(wimi_page, '[data-testid="include-correct-analytics-by-mistake-type"]') is False

    goto_analytics(wimi_page, query={"exam": exam_id})
    assert _checked(wimi_page, BY_SUBJECT) is True
    assert _text_is(wimi_page, "totalEntriesCenter", "5") == "5"

    real_click(wimi_page, centre_of(wimi_page, BY_SUBJECT))
    assert _text_is(wimi_page, "totalEntriesCenter", "2") == "2"


@pytest.mark.slow
@pytest.mark.regression
def test_the_deep_dive_has_one_switch_for_the_page(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    exam_id, subject_id = _seed(wimi_session.user.db)
    wimi_page.goto("subject-deep-dive", query={"subject": subject_id, "exam": exam_id})
    assert _text_is(wimi_page, "totalMistakes", "2") == "2"
    assert wimi_page.eval_js(
        "document.querySelectorAll('.include-correct-switch').length") == 1

    real_click(wimi_page, centre_of(wimi_page, DEEP_DIVE))
    assert _text_is(wimi_page, "totalMistakes", "5") == "5"
