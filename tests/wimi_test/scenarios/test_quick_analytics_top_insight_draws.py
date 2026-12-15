"""Regression: Quick Analytics' Top Insight never drew (#545).

``renderTopInsight`` in ``analytics_preview.js`` read ``insight.message ||
insight.detail``. ``get_patterns_and_insights`` returns neither key: every
insight carries ``title``, ``description``, ``severity`` and ``type``. Both
reads were ``undefined``, the function returned ``''``, and the dashboard drew
**no** ``.analytics-preview-insight`` element whatever the insights said.

Its colour class keyed on ``type`` as well, giving
``insight-card--TAG_HIGH_FREQUENCY`` and the like, which no rule in
``analytics_preview.css`` matches; the stylesheet's four
``insight-card--<x>`` rules are named for ``severity``.

The oracle is the backend's own first insight for the exam the panel is
showing, read through the same method the bridge slot serialises, so the test
cannot pass by agreeing with a hard-coded string. The seed puts a payload in
the subject's and the tag's names so that whichever insight comes first names
one of them, and the test refuses to run on a seed where it does not: the
title and description are stored text and must arrive as text (#546's
hazard, the reason the issue says *render as text*).
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.w114_form_ready import poll
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

HANDLER = 'onerror="(window.__x545=window.__x545||[]).push(1)"'
SUBJECT = f'Cardio <img src=x {HANDLER}>'
TAG = f'Misread <img src=x {HANDLER}>'

READY = ("!!(window.analyticsPreview && window.analyticsPreview.data"
         " && document.querySelector('#analytics-preview-container .analytics-preview-stats, "
         "#analytics-preview-container .analytics-preview-stat'))")

STATE = """
(() => {
  const el = document.querySelector('.analytics-preview-insight');
  const msg = el && el.querySelector('.insight-message');
  return JSON.stringify({
    exam: window.analyticsPreview ? window.analyticsPreview.selectedExamId : 'absent',
    count: document.querySelectorAll('.analytics-preview-insight').length,
    className: el ? el.className : null,
    text: msg ? msg.textContent.replace(/\\s+/g, ' ').trim() : null,
    imgs: el ? el.querySelectorAll('img').length : null,
    fired: (window.__x545 || []).length,
    background: el ? getComputedStyle(el).backgroundColor : null,
    border: el ? getComputedStyle(el).borderLeftStyle : null,
  });
})()
"""


def _seed(db) -> int:
    db._ensure_phase2_schema()
    db._ensure_phase4_schema()
    exam = db.create_exam_context(exam_name='W545 Exam', exam_description='#545',
                                  hierarchy_levels=['System', 'Topic'])
    subject = db.create_subject_node(exam_context=exam.exam_name, name=SUBJECT,
                                     level_type='System').id
    tag = db.create_tag(exam.exam_name, 'Misread')
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=6, total_incorrect=6,
        session_name='W545 session', date_encountered=date.today())
    for _ in range(6):
        db.create_question_entry(session.id, 'a', 'b', perceived_difficulty=3,
                                 primary_subject_ids=[subject], tag_ids=[tag.id])
    with db.transaction():
        # Stored as an importer would deliver it: never through a form.
        db.execute('UPDATE tags SET tag_name = ? WHERE id = ?', (TAG, tag.id))
    db.conn.commit()
    return exam.id


@pytest.mark.slow
@pytest.mark.regression
def test_the_top_insight_draws_its_title_and_description(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    db = wimi_session.user.db
    _seed(db)
    wimi_page.goto('dashboard')
    assert poll(wimi_page, READY, timeout_ms=30000), (
        f'Quick Analytics never loaded: {wimi_page.eval_js(STATE)}')
    wimi_page.wait_for_timeout(300)   # a broken <img>'s onerror fires async
    state = json.loads(wimi_page.eval_js(STATE))

    insights = db.get_patterns_and_insights(exam_context_id=state['exam'], limit=1)
    # Positive control: there IS an insight to draw, and it names stored text,
    # or neither the drawing nor the escaping is being tested.
    assert insights, f'the seed produced no insight for exam {state["exam"]!r}'
    top = insights[0]
    assert '<img' in top['title'] + top['description'], (
        f'the first insight names no stored text, so escaping is untested: {top}')

    assert state['count'] == 1, f'no Top Insight was drawn (#545): {state}'
    assert state['fired'] == 0 and state['imgs'] == 0, (
        f'a stored name was parsed as markup in the Top Insight: {state}')
    expected = f"{top['title']} {top['description']}"
    assert state['text'] == ' '.join(expected.split()), (
        f'the line does not show the insight it was given:\n'
        f'  shown:    {state["text"]!r}\n  expected: {expected!r}')

    # Colour keys on severity, the names analytics_preview.css's rules carry.
    assert f"insight-card--{top['severity']}" in state['className'].split(), state
    assert f"insight-card--{top['type']}" not in state['className'].split(), state
    assert state['border'] == 'solid', (
        f'no severity rule matched the line, so it paints unstyled: {state}')
