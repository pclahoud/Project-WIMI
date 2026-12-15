"""The weight card's Points lost view (#831 Wave 3).

The owner's decisions (``docs/planning/ACCURACY_AND_CORRECT_ENTRIES_PLAN.md``):
the card ranks subjects by the exam points the student is likely losing, from
new (logged) sessions only, beside the old *By mistakes* view under a switch.
Before any new session the card opens on By mistakes, with a line saying how
to start; after one it opens on Points lost; a choice is remembered.

Every switch is pressed with a real click, and each absence is checked after
its positive control.

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
import time
from datetime import date

import pytest

from _helpers.anki_settings import poll_true
from _helpers.analytics_ready import goto_analytics
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

PAYLOAD = 'P831 "><img src=x onerror="window.__d=1">'

_LOAD = """
(async () => {
    await window.api.ready();
    const dash = window.analyticsDashboard || window.dashboard;
    window.__d = 0;
    dash.currentExamFilter = %d;
    await dash.loadWeightAnalysis();
    return 'ok';
})()
"""

VIEW = ("(document.querySelector('[data-testid=\"weight-view-body\"]') || {})"
        ".dataset?.view || null")
ROW_NAMES = ("JSON.stringify(Array.from(document.querySelectorAll("
             "'[data-testid=\"points-lost-list\"] .points-lost-row .subject-name'))"
             ".map(e => e.textContent))")
SWITCH_SHOWN = ("(() => { const s = document.querySelector("
                "'[data-testid=\"include-correct-analytics-weight\"]');"
                " if (!s) return null; const l = s.closest('label');"
                " return getComputedStyle(l).display !== 'none'; })()")


def _subject(db, exam, name, low, high):
    return db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name=name, level_type='System',
        exam_weight_low=low, exam_weight_high=high, weight_source='user_defined').id


def _logged(db, exam):
    return db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        totals_source='logged', session_name='new', date_encountered=date(2026, 11, 2)).id


def _answers(db, session, sid, right, wrong):
    for _ in range(right):
        db.create_question_entry(review_session_id=session, user_answer='', correct_answer='',
                                 primary_subject_ids=[sid], is_correct=True)
    for _ in range(wrong):
        db.create_question_entry(review_session_id=session, user_answer='A', correct_answer='B',
                                 reflection='r', explanation='e', primary_subject_ids=[sid])


def _saved(db, view, timeout=5.0):
    """The choice reaches the profile; the save runs behind the redraw."""
    end = time.time() + timeout
    while time.time() < end:
        if db.get_weight_card_view() == view:
            return True
        time.sleep(0.1)
    return db.get_weight_card_view() == view


def _open(wimi_page, exam_id):
    goto_analytics(wimi_page)
    assert wimi_page.eval_js(_LOAD % exam_id, await_promise=True) == 'ok'
    assert poll_true(wimi_page, f"{VIEW} !== null"), 'the weight card never drew a view'


@pytest.mark.slow
@pytest.mark.regression
def test_before_any_new_session_it_opens_on_by_mistakes_and_says_how_to_start(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    db._ensure_phase2_schema()
    exam = db.create_exam_context(exam_name='P831 typed', exam_description='')
    sid = _subject(db, exam, 'P831 Cardio', 10, 14)
    _subject(db, exam, 'P831 Renal', 6, 10)
    typed = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                     total_incorrect=2, date_encountered=date.today())
    db.create_question_entry(typed.id, 'A', 'B', reflection='r', explanation='e',
                             primary_subject_ids=[sid])

    _open(wimi_page, exam.id)
    assert wimi_page.eval_js(VIEW) == 'by_mistakes'
    assert poll_true(wimi_page, "!!document.querySelector('#quadrantAnalysis .subject-name')"), \
        'the quadrants never drew'
    hint = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"weight-start-logging\"]')?.textContent")
    assert hint and 'correct answers too' in hint, hint
    assert wimi_page.eval_js(
        "document.querySelector('[data-testid=\"weight-view-by-mistakes\"]').checked") is True
    # The positive control for the switch's absence below.
    assert poll_true(wimi_page, f"{SWITCH_SHOWN} === true"), \
        'the Include correct answers switch is not shown under By mistakes'

    wimi_page.locator(css='[data-testid="weight-view-points-lost"]').click()
    assert poll_true(wimi_page, f"{VIEW} === 'points_lost'")
    empty = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"points-lost-empty\"]')?.textContent")
    assert empty and 'correct answers too' in empty, empty
    assert wimi_page.eval_js(
        "!!document.querySelector('[data-testid=\"points-lost-list\"]')") is False, \
        'nothing is ranked with no new session'
    assert wimi_page.eval_js(SWITCH_SHOWN) is False, \
        'the Include correct answers switch controls nothing under Points lost'
    assert _saved(db, 'points_lost')


@pytest.mark.slow
@pytest.mark.regression
def test_after_a_new_session_it_ranks_labels_and_remembers_the_view(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    db._ensure_phase2_schema()
    exam = db.create_exam_context(exam_name='P831 logged', exam_description='')
    heavy = _subject(db, exam, PAYLOAD, 10, 14)
    few = _subject(db, exam, 'P831 Few', 6, 10)
    unpracticed = _subject(db, exam, 'P831 Unpracticed', 12, 16)
    others = [_subject(db, exam, f'P831 Light {n}', 1, 2) for n in range(1, 5)]
    s = _logged(db, exam)
    _answers(db, s, heavy, right=4, wrong=6)
    _answers(db, s, few, right=1, wrong=1)
    for sid in others:
        _answers(db, s, sid, right=5, wrong=0)

    _open(wimi_page, exam.id)
    assert wimi_page.eval_js(VIEW) == 'points_lost', 'a new session exists: Points lost first'
    assert poll_true(wimi_page, f"{ROW_NAMES} !== '[]'"), 'the ranked list never drew'

    # p0 = 26/34. The 10-14% subject at 4 of 10 loses most (about 4.3
    # points at the middle); the unpracticed 12-16% one, at p0, is next
    # (about 3.3), ahead of every practiced lighter subject. Names are text.
    names = json.loads(wimi_page.eval_js(ROW_NAMES))
    assert names[:3] == [PAYLOAD, 'P831 Unpracticed', 'P831 Few'], names
    assert len(names) == 5, 'top five before Show all'
    assert wimi_page.eval_js("window.__d") == 0, 'a subject name ran as markup'
    assert wimi_page.eval_js(
        "document.querySelectorAll('[data-testid=\"points-lost-list\"] img').length") == 0

    row = lambda sid, what: wimi_page.eval_js(  # noqa: E731
        f"document.querySelector('[data-testid=\"points-lost-row-{sid}\"]')?.{what}")
    assert row(unpracticed, "dataset.status") == 'not_practiced'
    assert 'Not yet practiced' in row(unpracticed, 'textContent')
    assert row(few, "dataset.status") == 'few_questions'
    assert '1 of 2 right' in row(few, 'textContent')
    assert 'Few questions' in row(few, 'textContent')
    heavy_text = row(heavy, 'textContent')
    assert '4 of 10 right' in heavy_text and 'worth 10–14%' in heavy_text, heavy_text
    assert 'Likely losing' in heavy_text

    basis = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"points-lost-basis\"]').textContent")
    assert basis.startswith('Based on 32 questions you logged in 1 new session since'), basis
    assert '25 of 32 right overall' in basis, basis
    # Biggest unknowns (owner, #831): too few questions to judge, by weight
    # band; the list's top row has enough questions and is not among them.
    unknowns = json.loads(wimi_page.eval_js(
        "JSON.stringify(Array.from(document.querySelectorAll("
        "'[data-testid=\"points-lost-unknowns\"] li')).map(li => li.dataset.testid))"))
    assert unknowns == [f'points-lost-unknown-{unpracticed}',
                        f'points-lost-unknown-{few}'], unknowns
    assert f'points-lost-row-{heavy}' == wimi_page.eval_js(
        "document.querySelector('[data-testid=\"points-lost-list\"] li').dataset.testid"), \
        'the control: the heaviest loss tops the list but is no unknown'
    panel = wimi_page.eval_js(
        "document.querySelector('[data-testid=\"points-lost-unknowns\"]').textContent")
    assert 'Practice these next' in panel, panel
    assert 'Not yet practiced, worth 12–16% of the exam' in panel, panel
    assert 'Only 2 questions (1 right), worth 6–10% of the exam' in panel, panel
    assert wimi_page.eval_js(
        "!!document.querySelector('[data-testid=\"points-lost-unknowns-empty\"]')") is False

    toggle = '[data-testid="points-lost-more"]'
    assert wimi_page.eval_js(f"document.querySelector('{toggle}').textContent.trim()") \
        == 'Show all 7'
    wimi_page.locator(css=toggle).click()
    assert poll_true(wimi_page, f"JSON.parse({ROW_NAMES}).length === 7")
    assert wimi_page.eval_js(
        "document.activeElement.dataset.testid") == 'points-lost-more', \
        'focus must stay on the toggle'

    wimi_page.locator(css='[data-testid="weight-view-by-mistakes"]').click()
    assert poll_true(wimi_page, f"{VIEW} === 'by_mistakes'")
    assert poll_true(wimi_page, "!!document.querySelector('#quadrantAnalysis .subject-name')")
    assert wimi_page.eval_js(
        "!!document.querySelector('[data-testid=\"weight-start-logging\"]')") is False, \
        'the how-to-start line is only for an exam with no new session'
    assert _saved(db, 'by_mistakes')

    # Remembered: a fresh visit opens where the student left it.
    _open(wimi_page, exam.id)
    assert wimi_page.eval_js(VIEW) == 'by_mistakes'

    # Every weighted subject now has enough questions: no unknown is left,
    # and the panel says so instead of standing empty.
    s2 = _logged(db, exam)
    _answers(db, s2, unpracticed, right=3, wrong=2)
    _answers(db, s2, few, right=2, wrong=1)
    _open(wimi_page, exam.id)
    wimi_page.locator(css='[data-testid="weight-view-points-lost"]').click()
    assert poll_true(wimi_page, f"{VIEW} === 'points_lost'")
    assert poll_true(wimi_page, "!!document.querySelector("
                     "'[data-testid=\"points-lost-unknowns-empty\"]')"), \
        'the empty state never drew'
    empty = wimi_page.eval_js("document.querySelector("
                              "'[data-testid=\"points-lost-unknowns-empty\"]').textContent")
    assert 'at least 5 questions logged' in empty, empty
    assert wimi_page.eval_js(
        "document.querySelectorAll('[data-testid=\"points-lost-unknowns\"] li').length") == 0
