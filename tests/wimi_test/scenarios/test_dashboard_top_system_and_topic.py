"""Issue #709 - Quick Analytics names a Top system and a Top topic.

The owner chose option (c): both, because "leaves are the focus of student's
study". The card used to be one "Top subject" read off
``get_subject_analytics()[0]``, which ranked only subjects carrying a direct
primary tag. Seeded here is the issue's second reproduction: system ``W709
Sys`` carries no entry of its own, its topics ``W709 A`` two and ``W709 B``
one. Before the fix the card said "W709 A (2 entries)" and named no system.

The empty case is #289's rule: a card with nothing to rank draws an empty
value, never a dash or a 0, either of which reads as a figure.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

pytestmark = [pytest.mark.slow, pytest.mark.regression]

EXAM = 'W709 Exam'


def _exam_with_entries(db, tagged_on):
    """One exam; one entry per name in ``tagged_on`` (None = untagged)."""
    exam = db.create_exam_context(exam_name=EXAM, exam_description='')
    ids = {}
    sys_node = db.create_subject_node(
        exam_context=EXAM, name='W709 Sys', level_type='System', sort_order=1,
    )
    for name in ('W709 A', 'W709 B'):
        ids[name] = db.create_subject_node(
            exam_context=EXAM, name=name, level_type='Topic',
            parent_id=sys_node.id, sort_order=1,
        ).id
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=len(tagged_on),
        total_incorrect=len(tagged_on), session_name='W709',
        date_encountered=date.today(),
    )
    for name in tagged_on:
        entry = db.create_question_entry(
            review_session_id=session.id, user_answer='A', correct_answer='B',
        )
        if name is not None:
            db.execute(
                "INSERT INTO entry_subject_mappings "
                "(question_entry_id, subject_node_id, mapping_type) "
                "VALUES (?, ?, 'primary')",
                (entry.id, ids[name]),
            )
    db.conn.commit()


CARDS = """
(() => {
  const read = (label) => {
    const stat = [...document.querySelectorAll('.preview-stat')]
      .find(s => s.querySelector('.preview-stat-label')?.textContent.trim() === label);
    if (!stat) return null;
    return {
      value: stat.querySelector('.preview-stat-value').textContent.trim(),
      subtitle: stat.querySelector('.preview-stat-subtitle')?.textContent.trim() ?? null,
    };
  };
  return {system: read('Top system'), topic: read('Top topic')};
})()
"""

DRAWN = (
    "[...document.querySelectorAll('.preview-stat-label')]"
    ".some(e => e.textContent.trim() === 'Top topic')"
)


def test_the_card_names_the_system_and_the_topic(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    _exam_with_entries(wimi_session.user.db, ['W709 A', 'W709 A', 'W709 B'])

    wimi_page.goto('dashboard')
    assert poll(wimi_page, DRAWN), 'Quick Analytics never drew its Top topic stat'
    cards = wimi_page.eval_js(CARDS)
    assert cards == {
        'system': {'value': 'W709 Sys', 'subtitle': '(3 entries)'},
        'topic': {'value': 'W709 A', 'subtitle': '(2 entries)'},
    }, (
        f'Quick Analytics reads {cards}. W709 Sys carries no entry of its own '
        f'and three in its branch, so it is the top system (#709); W709 A has '
        f'the most entries tagged directly, so it is the top topic.'
    )


def test_nothing_to_rank_draws_empty_not_a_dash(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    # Two entries, neither tagged: the panel has data, the two cards do not.
    _exam_with_entries(wimi_session.user.db, [None, None])

    wimi_page.goto('dashboard')
    assert poll(wimi_page, DRAWN), 'Quick Analytics never drew its Top topic stat'
    cards = wimi_page.eval_js(CARDS)
    assert cards == {
        'system': {'value': '', 'subtitle': None},
        'topic': {'value': '', 'subtitle': None},
    }, f'with nothing tagged both cards should be empty (#289); read {cards}'
