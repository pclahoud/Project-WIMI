"""Related Topics to Review on the entry detail page has its own remembered
*Include correct answers* switch (#831, owner 2026-11-19).

Seeded: one exam, a root with three children -- ``RT Current`` (the entry
shown), ``RT Alpha`` (1 mistake) and ``RT Beta`` (3 correct answers, no
mistake) -- in one **logged** session. The panel ranks by count, then name:

* unchecked it counts mistakes, so Alpha (1) comes before Beta (0) -- the
  positive control: the panel drew both siblings;
* a real click on the panel's switch counts correct answers too, so Beta (3)
  comes before Alpha (1);
* the choice is stored under ``entry_detail.related_topics`` and survives a
  reload.

Before the change the panel had no switch, so the test fails at its first
lookup of the checkbox.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

SWITCH = '[data-testid="include-correct-entry-detail-related-topics"]'
ORDER = ("JSON.stringify([...document.querySelectorAll("
         "'#related-topics-grid .related-topic-link')].map(a => a.textContent))")


def _seed(db) -> int:
    exam = db.create_exam_context(exam_name="Related Switch Exam",
                                  exam_description="#831")

    def mk(name, parent=None, level="System"):
        return db.create_subject_node(exam_context=exam.exam_name, name=name,
                                      level_type=level, parent_id=parent)

    root = mk("RT Root")
    current = mk("RT Current", root.id, "Topic")
    alpha = mk("RT Alpha", root.id, "Topic")
    beta = mk("RT Beta", root.id, "Topic")
    s = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=0,
        session_name="logged session", date_encountered=date.today(),
        totals_source="logged")
    shown = db.create_question_entry(s.id, "A", "B", reflection="r", explanation="e",
                                     primary_subject_ids=[current.id])
    db.create_question_entry(s.id, "A", "B", reflection="r", explanation="e",
                             primary_subject_ids=[alpha.id])
    for _ in range(3):
        db.create_question_entry(s.id, "", "", primary_subject_ids=[beta.id],
                                 is_correct=True)
    db.conn.commit()
    return shown.id


def _order_is(page: WimiPage, expected: list) -> list:
    poll(page, "%s === %r" % (ORDER, json.dumps(expected)), timeout_ms=10000)
    return json.loads(page.eval_js(ORDER))


def _stored(db) -> dict:
    row = db.fetchone("SELECT include_correct_by_view FROM user_preferences")
    return json.loads(row["include_correct_by_view"] or "{}")


@pytest.mark.slow
@pytest.mark.regression
def test_the_related_topics_switch_reorders_the_panel_and_is_remembered(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    entry_id = _seed(db)
    wimi_page.goto("entry-detail", query={"id": entry_id})

    # Positive control: the panel drew both siblings, mistakes first.
    assert _order_is(wimi_page, ["RT Alpha", "RT Beta"]) == ["RT Alpha", "RT Beta"]
    assert poll(wimi_page, "document.querySelector(%r)?.checked === false" % SWITCH,
                timeout_ms=5000), "the panel has no Include correct answers switch"

    wimi_page.locator(css=SWITCH).click()
    assert _order_is(wimi_page, ["RT Beta", "RT Alpha"]) == ["RT Beta", "RT Alpha"]
    waited = 0
    while _stored(db).get("entry_detail.related_topics") is not True and waited < 5000:
        wimi_page.wait_for_timeout(50)
        waited += 50
    assert _stored(db) == {"entry_detail.related_topics": True}

    # A reload keeps the choice. Mark the old document so the poll cannot
    # read it after the new one is asked for.
    wimi_page.eval_js("window.__rtOld = 1")
    wimi_page.goto("entry-detail", query={"id": entry_id})
    assert poll(wimi_page, "window.__rtOld !== 1 && "
                "document.querySelector(%r)?.checked === true" % SWITCH,
                timeout_ms=15000)
    assert _order_is(wimi_page, ["RT Beta", "RT Alpha"]) == ["RT Beta", "RT Alpha"]

    wimi_page.locator(css=SWITCH).click()
    assert _order_is(wimi_page, ["RT Alpha", "RT Beta"]) == ["RT Alpha", "RT Beta"]
