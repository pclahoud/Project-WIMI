"""The efficiency score is retired, not hidden, and its statement is text (#146).

Owner's decision, 2026-11-17: option (d). The weight card stops reporting a
0-100 score and a rating band and says where the mistakes sit instead. This
replaces ``test_efficiency_score_is_disabled.py``, which pinned the opposite:
a flag set to false with every part of the score kept so re-enabling was one
word. That was right while the question was open; it is settled now, so this
pins the removal and the replacement's two load-bearing properties.

A source check, because the parts that matter are absences in four files and
the renderer's choice of ``textContent``. The real page is asserted by
``tests/wimi_test/scenarios/test_weight_statement_is_drawn.py``; the database
half by ``tests/database/test_weight_statement.py``.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
WEB = REPO / "src" / "web"


def _read(*parts: str) -> str:
    return (REPO.joinpath(*parts)).read_text(encoding="utf-8")


def _method(source: str, name: str) -> str:
    """The body of a class method, from its definition to its closing brace."""
    start = source.index(f"\n    {name}() {{")
    return source[start:source.index("\n    }\n", start)]


@pytest.mark.parametrize("token", [
    "EFFICIENCY_SCORE_ENABLED", "renderEfficiencyHeader", "renderEfficiencyValue",
    "renderEfficiencyBandNote", "renderEfficiencyInfoIcon", "getScoreClass",
    "efficiency_score", "efficiency_rating", "efficiency_band",
    "efficiency_show_confidence_band", "showConfidenceBand",
])
def test_the_card_carries_no_part_of_the_score(token):
    assert token not in _read("src", "web", "js", "weight_analysis.js"), token


def test_settings_no_longer_offers_the_band_control():
    """Its only effect was how the score was drawn (#133); with no score it
    would be a control over nothing (#289, #174). The m022 column stays,
    read by nothing."""
    html = _read("src", "web", "html", "settings.html")
    js = _read("src", "web", "js", "settings.js")
    assert "efficiency_show_confidence_band" not in html
    assert "efficiency_show_confidence_band" not in js
    assert "Show the efficiency score" not in html


def test_the_stylesheet_and_api_carry_none_of_it():
    assert ".efficiency-" not in _read("src", "web", "css", "weight_analysis.css")
    assert "getStudyEfficiencyTrends" not in _read("src", "web", "js", "api", "weights.js")


def test_the_focus_scenario_does_not_look_for_the_icon():
    source = _read("tests", "wimi_test", "scenarios",
                   "test_focus_is_visible_where_it_lands.py")
    assert '(".efficiency-info-icon"' not in source


def test_the_statement_is_drawn_where_the_score_was():
    """Since #831 Wave 3 the card has two views, and the statement belongs
    to By mistakes (owner: #146's statement stays on that view), so it is
    drawn by ``renderByMistakes`` rather than ``render``."""
    js = _read("src", "web", "js", "weight_analysis.js")
    render = _method(js, "renderByMistakes")
    assert 'data-testid="weight-statement"' in render
    assert "this.renderStatement();" in render
    # Above the quadrants, where the score header sat.
    assert render.index("weight-statement") < render.index("quadrantAnalysis")


def test_the_statement_is_set_as_text_never_as_markup():
    """The sentences carry subject names the student typed."""
    body = _method(_read("src", "web", "js", "weight_analysis.js"), "renderStatement")
    assert ".textContent = " in body
    assert not re.search(r"innerHTML|insertAdjacentHTML|outerHTML", body), body


def test_the_reader_is_live():
    """Control: the method reader finds a body, so the two tests above are
    not passing on an empty string."""
    body = _method(_read("src", "web", "js", "weight_analysis.js"), "renderStatement")
    assert "weight_statement" in body and len(body) > 200
