"""The assistant panel fills its view, scrolls in one place, and follows new
items only while the student is at the bottom (owner, machine B, 2026-11-21).

The owner reported two vertical scrollbars, the panel filling only the top
part of its slot, and every new row pulling the view down so a long turn could
not be read back. At 1130x689 with 60 items in the conversation:

* the page is exactly its view (no outer scroll) and the transcript is the
  only scroll box;
* at the bottom, a new item is followed;
* scrolled up, three new items leave the view where it is and show
  "Jump to latest (3 new)"; a real click on it returns to the bottom and hides it.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.w114_form_ready import poll

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")

ADD = """(n => { for (let i = 0; i < n; i += 1) {
    AssistantPanel.onEvent(JSON.stringify({kind: 'text', job_id: 1, text: 'Line ' + i + ' of a long turn.'}));
    AssistantPanel.onEvent(JSON.stringify({kind: 'turn_end', job_id: 1, state: 'done'}));
} return document.querySelectorAll('#assistant-transcript > li').length; })(%d)"""

STATE = """(() => {
    const log = document.getElementById('assistant-transcript');
    const page = document.querySelector('.assistant-page');
    const jump = document.getElementById('assistant-jump');
    return {
        inner: innerHeight, docScroll: document.documentElement.scrollHeight,
        bodyScroll: document.body.scrollHeight, page: Math.round(page.getBoundingClientRect().height),
        scrollTop: Math.round(log.scrollTop),
        atBottom: log.scrollHeight - log.scrollTop - log.clientHeight < 24,
        overflows: log.scrollHeight > log.clientHeight,
        jumpHidden: jump.hidden, jumpText: jump.textContent,
    };
})()"""


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_fills_its_view_and_follows_only_at_the_bottom(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    with FakeModelServer([]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.resizeWindowForTest(1130, 689)")["window_width"] == 1130
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                assert tab_eval(tab, ADD % 60) >= 60
                s = tab_eval(tab, STATE)
                # One scroll box, and the page is its view.
                assert s["overflows"], s
                assert s["docScroll"] <= s["inner"] and s["bodyScroll"] <= s["inner"], s
                assert abs(s["page"] - s["inner"]) <= 1, s
                assert s["atBottom"] and s["jumpHidden"], s

                # Scrolled up: new items leave the view alone.
                tab_eval(tab, "document.getElementById('assistant-transcript').scrollTop = 0")
                assert tab_poll(wimi_page, tab, "!document.getElementById('assistant-jump').hidden",
                                timeout_ms=3000), tab_eval(tab, STATE)
                tab_eval(tab, ADD % 3)
                s = tab_eval(tab, STATE)
                assert s["scrollTop"] == 0 and not s["atBottom"], s
                assert s["jumpText"] == "Jump to latest (3 new)", s

                # A real click returns to the newest item and hides the button.
                tab_click(tab, "#assistant-jump")
                assert tab_poll(wimi_page, tab, "document.getElementById('assistant-jump').hidden",
                                timeout_ms=3000), tab_eval(tab, STATE)
                s = tab_eval(tab, STATE)
                assert s["atBottom"], s
                tab_eval(tab, ADD % 1)
                assert tab_eval(tab, STATE)["atBottom"], "following stopped after Jump"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
            call(wimi_page, "await api.resizeWindowForTest(1400, 900)")
