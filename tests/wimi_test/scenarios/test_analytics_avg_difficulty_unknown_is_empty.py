"""Regression: Avg Difficulty says nothing when no entry is rated (#659).

A difficulty rating runs 1 to 5. On an exam where no entry carries one, the
Avg Difficulty card read **"0.0 out of 5"** -- a value no student can give --
because the backend turned SQL's NULL average into ``0.0`` and the page
defaulted ``'0.0'`` a second time. #289's rule: an unknown value renders
**empty**, not ``0`` and not a dash, and a node carrying its own label (here
*"out of 5"*) ships hidden and is revealed only after a number is written.

The card is read as the student sees it, with ``innerText``, which excludes the
``display: none`` label -- so "the label is hidden" is measured from what is
painted rather than from a class name. The positive control, an exam with a
rated entry, must read ``4.0 out of 5``; without it an empty card would pass
against a page that never loaded its numbers at all.

Both reads wait for Total Entries to read ``1``. It is written in the same
block as Avg Difficulty, from the same payload, so once it is there the card
has been written too.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_READ_JS = """
(() => {
  const card = document.getElementById('avgDifficulty');
  const label = card.querySelector('.difficulty-label');
  return JSON.stringify({
    total: document.getElementById('totalEntries').textContent.trim(),
    card: card.innerText.trim(),
    labelDisplay: getComputedStyle(label).display,
  });
})()
"""


def _seed(wimi_session: WimiTestSession, name: str, difficulty) -> int:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name=name, exam_description="Issue #659")
    subject = db.create_subject_node(
        exam_context=name, name="Cardiology", level_type="System",
    )
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=1,
        session_name="w659", date_encountered=date.today(),
    )
    db.create_question_entry(
        review_session_id=session.id, user_answer="A", correct_answer="B",
        perceived_difficulty=difficulty, primary_subject_ids=[subject.id],
    )
    db.conn.commit()
    return exam.id


def _read_card(page: WimiPage, exam_id: int) -> dict:
    page.goto("analytics", query={"exam": exam_id})
    last: dict = {}
    for _ in range(100):
        last = json.loads(page.eval_js(_READ_JS))
        if last["total"] == "1":
            return last
        page.wait_for_timeout(100)
    raise AssertionError(f"the overview never loaded: {last!r}")


@pytest.mark.slow
@pytest.mark.regression
def test_an_unrated_exam_shows_no_difficulty(
    wimi_page: WimiPage, wimi_session: WimiTestSession,
) -> None:
    exam_id = _seed(wimi_session, "W659 Unrated", None)
    state = _read_card(wimi_page, exam_id)
    assert state["card"] == "", (
        f"the Avg Difficulty card reads {state['card']!r} on an exam with no "
        f"rated entry; a rating runs 1-5, so there is no number to show and "
        f"the card should be empty (#659, #289)"
    )
    assert state["labelDisplay"] == "none", (
        f"'out of 5' is painted ({state['labelDisplay']!r}) beside no number"
    )


@pytest.mark.slow
@pytest.mark.regression
def test_a_rated_exam_shows_its_mean(
    wimi_page: WimiPage, wimi_session: WimiTestSession,
) -> None:
    """Positive control: a real mean is written and its label revealed."""
    exam_id = _seed(wimi_session, "W659 Rated", 4)
    state = _read_card(wimi_page, exam_id)
    assert state["card"].split() == ["4.0", "out", "of", "5"], state
    assert state["labelDisplay"] != "none", state
