"""With *Include correct answers* checked, the difficulty and time card says
questions, not mistakes, and draws a correct answer as a hollow dot (#831,
owner 2026-11-21: correct answers can carry error types, so every count on
the card is of questions while the switch is on).

Seeded: one exam, one logged session, 2 mistakes and 3 correct answers, all
rated 4 with a time, so all five are placed (the split is not open, which
does not matter to the words).

* Switch off (the control): the subtitle and the accounting say mistakes,
  the scatter draws 2 dots, none hollow, and the legend has no hollow key.
* Switch on, by a real click: the subtitle and the accounting say questions
  ("of 5 questions"), the scatter draws 5 dots of which exactly 3, the
  correct answers by entry id, are hollow, and the legend names
  *A correct answer*.
* Off again: back to mistakes and no hollow dot.

Fails before the change: with the switch on the subtitle still says
"Your mistakes on this exam".

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.analytics_ready import goto_analytics
from _helpers.w114_form_ready import centre_of, poll, real_click
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

T = "analytics-difficulty-time"
SWITCH = '[data-testid="include-correct-analytics-difficulty-time"]'
SUBTITLE = f'[data-testid="{T}-subtitle"]'
ACCOUNTING = f'[data-testid="{T}-accounting"]'
TAB_EVERY = f'[data-testid="{T}-tab-every"]'
TAB_QUADRANTS = f'[data-testid="{T}-tab-quadrants"]'


def _seed(db) -> tuple:
    exam = db.create_exam_context(exam_name="DT Words Exam", exam_description="#831")
    subject = db.create_subject_node(exam_context=exam.exam_name, name="DT Words Cardio",
                                     level_type="System")
    s = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=0,
        session_name="DT words logged", date_encountered=date.today(),
        totals_source="logged")
    for t in (60, 90):
        db.create_question_entry(s.id, "A", "B", reflection="r", explanation="e",
                                 perceived_difficulty=4, time_spent_seconds=t,
                                 primary_subject_ids=[subject.id])
    correct = [db.create_question_entry(s.id, "", "", perceived_difficulty=4,
                                        time_spent_seconds=t,
                                        primary_subject_ids=[subject.id],
                                        is_correct=True).id
               for t in (30, 40, 50)]
    db.conn.commit()
    return exam.id, sorted(correct)


def _text(page: WimiPage, selector: str) -> str:
    return page.eval_js("(document.querySelector(%r)?.textContent || '').trim()" % selector)


def _scatter(page: WimiPage) -> dict:
    return page.eval_js(f"""(() => {{
        const svg = document.querySelector('[data-testid="{T}-scatter"]');
        const legend = document.querySelector('[data-testid="{T}"] .dt-legend');
        return {{
            dots: svg ? svg.querySelectorAll('circle.dt-dot').length : -1,
            hollow: svg ? Array.from(svg.querySelectorAll('circle.dt-dot--correct'))
                .map(c => Number(c.getAttribute('data-entry-id'))).sort((a, b) => a - b) : null,
            hollowFill: svg && svg.querySelector('circle.dt-dot--correct')
                ? getComputedStyle(svg.querySelector('circle.dt-dot--correct')).fill : null,
            pageFill: (() => {{ const probe = document.createElement('div');
                probe.style.background = 'var(--bg-primary)'; document.body.appendChild(probe);
                const c = getComputedStyle(probe).backgroundColor; probe.remove(); return c; }})(),
            legend: legend ? legend.textContent : ''
        }};
    }})()""")


def _show_scatter(page: WimiPage, dots: int) -> dict:
    real_click(page, centre_of(page, TAB_EVERY))
    assert poll(page, f"document.querySelectorAll('[data-testid=\"{T}-scatter\"] circle.dt-dot')"
                f".length === {dots}", timeout_ms=8000), _scatter(page)
    return _scatter(page)


@pytest.mark.slow
@pytest.mark.regression
def test_the_card_says_questions_and_draws_correct_answers_hollow(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    exam_id, correct_ids = _seed(wimi_session.user.db)
    goto_analytics(wimi_page, query={"exam": exam_id})
    assert poll(wimi_page, "(document.querySelector(%r)?.textContent || '').includes('of 2 mistakes')"
                % ACCOUNTING, timeout_ms=10000), _text(wimi_page, ACCOUNTING)
    assert _text(wimi_page, SUBTITLE).startswith("Your mistakes on this exam")
    off = _show_scatter(wimi_page, 2)
    assert off["hollow"] == [] and "A correct answer" not in off["legend"], off

    real_click(wimi_page, centre_of(wimi_page, TAB_QUADRANTS))
    real_click(wimi_page, centre_of(wimi_page, SWITCH))
    assert poll(wimi_page, "(document.querySelector(%r)?.textContent || '').includes('of 5 questions')"
                % ACCOUNTING, timeout_ms=10000), _text(wimi_page, ACCOUNTING)
    assert _text(wimi_page, SUBTITLE).startswith("Your questions on this exam, right and wrong")
    assert "mistake" not in _text(wimi_page, ACCOUNTING).replace("A question with", ""), \
        _text(wimi_page, ACCOUNTING)
    on = _show_scatter(wimi_page, 5)
    assert on["hollow"] == correct_ids, on
    assert on["hollowFill"] == on["pageFill"], on
    assert "A correct answer" in on["legend"], on

    real_click(wimi_page, centre_of(wimi_page, TAB_QUADRANTS))
    real_click(wimi_page, centre_of(wimi_page, SWITCH))
    assert poll(wimi_page, "(document.querySelector(%r)?.textContent || '').includes('of 2 mistakes')"
                % ACCOUNTING, timeout_ms=10000), _text(wimi_page, ACCOUNTING)
    assert _show_scatter(wimi_page, 2)["hollow"] == []
