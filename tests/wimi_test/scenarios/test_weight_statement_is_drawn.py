"""Regression: the weight card says where the mistakes sit (#146, option d).

Owner's decision, 2026-11-17: the card stops reporting a 0-100 efficiency
score and a rating band; it says something concrete instead, and the quadrant
analysis stays. This replaces ``test_efficiency_score_is_not_drawn.py``.

Two exams, the two load paths the card has: one without dimensions (the
whole-exam list) and one with, where the card shows one dimension at one
level (#820). Each asserts the statement's exact sentences as the page paints
them (``innerText``, which excludes anything hidden) and as the
accessibility tree exposes them, and first a positive control that the
quadrants rendered, so an absent score is never mistaken for a card that did
not load (#121).

Markers / fixtures: ``@pytest.mark.slow``, ``@pytest.mark.regression``,
``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.analytics_ready import goto_analytics
from _helpers.anki_settings import poll_true
from _helpers.two_axis_exam import seed_two_axis_exam
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_LOAD = """
(async () => {
    await window.api.ready();
    const dash = window.analyticsDashboard || window.dashboard;
    dash.currentExamFilter = %d;
    await dash.loadWeightAnalysis();
    return 'ok';
})()
"""

_STATE = """JSON.stringify((() => {
    const box = document.querySelector('[data-testid="weight-statement"]');
    const card = document.getElementById('weightAnalysis');
    return {
        rows: document.querySelectorAll('#quadrantAnalysis .band-row').length,
        sentences: box ? Array.from(box.querySelectorAll('p'))
            .map(p => p.innerText.trim()) : null,
        card: card ? card.innerText : '',
        before_quadrants: !!(box && box.compareDocumentPosition(
            document.getElementById('quadrantAnalysis'))
            & Node.DOCUMENT_POSITION_FOLLOWING),
    };
})())"""


def _state(page):
    return json.loads(page.eval_js(_STATE))


def _ax_names(page) -> str:
    """Every text the accessibility tree exposes, joined."""
    page.tab.Accessibility.enable()
    try:
        nodes = page.tab.Accessibility.getFullAXTree().get("nodes", [])
    finally:
        page.tab.Accessibility.disable()
    return " | ".join(str((n.get("name") or {}).get("value", "")) for n in nodes)


def _check(page, expected):
    assert poll_true(page, "document.querySelectorAll('#quadrantAnalysis .band-row').length > 0",
                     timeout_ms=20000), "the quadrant list never drew"
    state = _state(page)
    # Positive control first: the card really rendered.
    assert state["rows"] > 0, state
    assert state["sentences"] == expected, state
    assert state["before_quadrants"], "the statement sits where the score was, above the quadrants"
    assert "efficiency" not in state["card"].lower(), state["card"]
    assert "/100" not in state["card"], state["card"]
    ax = _ax_names(page)
    for sentence in expected:
        assert sentence in ax, f"not exposed to assistive tech: {sentence!r}"


@pytest.mark.slow
@pytest.mark.regression
def test_an_exam_without_dimensions_gets_the_statement(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    db._ensure_phase2_schema()
    exam = db.create_exam_context(exam_name="WSD Single", exam_description="")
    ids = {}
    for name, low, high in (("WSD Alpha", 2, 4), ("WSD Beta", 20, 30),
                            ("WSD Gamma", 5, 10)):
        ids[name] = db.create_subject_node_with_weight(
            exam_context=exam.exam_name, name=name, level_type="System",
            exam_weight_low=low, exam_weight_high=high,
            weight_source="user_defined").id
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=5, total_incorrect=5,
        session_name="WSD", date_encountered=date.today())
    for subject in ["WSD Alpha"] * 4 + ["WSD Gamma"]:
        db.create_question_entry(session.id, "A", "B", reflection="r",
                                 explanation="e", primary_subject_ids=[ids[subject]])

    goto_analytics(wimi_page)
    assert wimi_page.eval_js(_LOAD % exam.id, await_promise=True) == "ok"
    _check(wimi_page, [
        "4 of your 5 mistakes (80%) are in one subject, WSD Alpha, worth "
        "2–4% of the exam.",
        "That is a larger share of your mistakes than its weight in the exam.",
        "WSD Beta is worth 20–30% of the exam and holds none of your mistakes.",
    ])


@pytest.mark.slow
@pytest.mark.regression
def test_a_dimensioned_exam_gets_the_statement_for_the_chosen_dimension(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam_id, dims, _ = seed_two_axis_exam(
        db, ["Cardio", "Renal"], ["Diagnosis"], name="WSD Axes", per_pair=2)
    db.update_exam_analytics_config(exam_id, {"default_dimension_id": dims["System"]})
    wimi_page.goto("analytics", query={"exam": exam_id})

    # System at its top level: Cardio and Renal, 10-20% each, two entries
    # apiece (on their children, rolled up), four in all.
    _check(wimi_page, [
        "2 of your 4 mistakes (50%) are in one subject, Cardio, worth "
        "10–20% of the exam.",
        "That is a larger share of your mistakes than its weight in the exam.",
    ])
