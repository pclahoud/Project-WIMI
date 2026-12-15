"""#1104: a bridge signal reaches the page, and an outside client's move
happens at once.

The measurement that a SCREEN command crosses the whole path from outside
WIMI: an MCP client over Streamable HTTP calls ``open_screen``; the driver
hands it to the page as ``assistantEvent``; ``ai_screen.js`` answers through
``reportScreenResult`` with ``left``, which the tool returns, and the page
leaves by itself carrying ``?ai=<token>``, with no dialog.

Until #1104 an outside client's move was an OFFER, a "Go there" box the
student pressed (#984 answer 18), and this file was
``test_ai_screen_offer_moves_on_press.py``. The owner chose "move at once"
(2026-11-23), so the offer is gone and the page shows no box.

Mutation check: return early in ai_screen.js's onEvent and the tool answers
screen_not_ready, failing the first assertion.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.screen_driving import (
    call_tool, in_app_server, location, poll, watch_dialogs,
)


@pytest.mark.slow
@pytest.mark.regression
def test_an_outside_client_moves_the_screen_at_once(wimi_session: WimiTestSession,
                                                    wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete'"
                " && typeof AiScreen === 'object' && AiScreen.route() === 'dashboard'")
    assert location(wimi_page) == "index.html"
    dialogs = watch_dialogs(wimi_page, wimi_session)
    with in_app_server(wimi_page) as url:
        reply = call_tool(url, "open_screen", {"screen": "settings"})
        assert reply.get("status") == "left", reply
        assert "Go there" not in reply.get("message", "")
        assert poll(wimi_page, "window.location.pathname.endsWith('settings.html')"
                    " && document.readyState === 'complete'", timeout_ms=30000)
        assert "ai=" in wimi_page.eval_js("window.location.search"), (
            "the page left by itself, carrying its one-use token")
        assert wimi_page.eval_js(
            "document.querySelector('[data-testid=ai-screen-offer]') === null")
        assert dialogs == []
