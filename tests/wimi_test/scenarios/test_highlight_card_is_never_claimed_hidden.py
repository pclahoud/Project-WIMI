"""#984 Wave 5, design item 7: highlight_card never claims to point at a
card that is not shown.

On an exam with no dimensions the cross-dimension section is hidden
(``display: none``, #473). ``highlight_card('cross_dimension_heatmap')``
answers ``card_hidden``; a card that is drawn is outlined and answers
``highlighted``.

Mutation check: skip ``isDrawn`` in ``AiScreen.highlightElement`` and the
hidden card answers ``highlighted`` -- the first assertion fails (recorded
in the PR).
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.screen_driving import call_tool, in_app_server, poll


@pytest.mark.slow
@pytest.mark.regression
def test_a_hidden_card_answers_card_hidden(wimi_session: WimiTestSession,
                                           wimi_page: WimiPage) -> None:
    seeded = seed_exam(wimi_session.user.db, "W5 cards")
    wimi_page.goto("analytics", query={"exam": seeded["exam"].id})
    assert poll(wimi_page, "!!(window.dashboard && window.dashboard.isReady)"
                " && AiScreen.route() === 'analytics'", timeout_ms=60000)
    assert wimi_page.eval_js(
        "getComputedStyle(document.getElementById('crossDimensionSection')).display") == "none"
    with in_app_server(wimi_page) as url:
        hidden = call_tool(url, "highlight_card", {"card": "cross_dimension_heatmap"})
        assert hidden.get("code") == "card_hidden", hidden
        assert wimi_page.eval_js(
            "document.getElementById('crossDimensionSection').classList.contains('ai-highlight')") is False

        shown = call_tool(url, "highlight_card", {"card": "tag_chart"})
        assert shown.get("status") == "highlighted", shown
        assert wimi_page.eval_js(
            "document.getElementById('tagBreakdownCard').classList.contains('ai-highlight')") is True
