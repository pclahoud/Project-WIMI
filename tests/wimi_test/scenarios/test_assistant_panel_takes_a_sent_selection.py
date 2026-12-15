"""#1024 in the running panel: a selection sent from the question-bank pane
lands in the message box above the student's draft, and nothing is sent.

The pane's half (the right-click item handing over exactly the selection) is
tested through the real context-menu handler in
``tests/app/test_browser_pane_clipboard.py``, and the bridge's take-once
handover in ``tests/app/test_assistant_send_selection.py``. This drives the
panel page's own handler for the ``quote`` event. The channel's
``takeQuote`` answer is supplied from the page, because the bridge's
``offer_quote`` is called from Python and a scenario reaches only pages.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.w114_form_ready import poll

QUOTE = "> A 54-year-old man has crushing chest pain.\n\n"


@pytest.mark.slow
@pytest.mark.regression
def test_a_sent_selection_waits_in_the_box_above_the_draft(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')")
            tab_click(tab, "#assistant-message")
            tab.Input.insertText(text="What is the next step?")
            # The page's channel object is the one its handler closes over.
            tab_eval(tab, "(async () => { const a = await window.assistantChannel;"
                          " window.__taken = 0;"
                          " a.takeQuote = () => { window.__taken += 1; return Promise.resolve("
                          + json.dumps(json.dumps({"success": True, "data": {"text": QUOTE}}))
                          + "); };"
                          " window.AssistantPanel.onEvent(JSON.stringify({kind: 'quote'})); })()")
            assert tab_poll(wimi_page, tab,
                            "document.getElementById('assistant-message').value.startsWith('> A 54')")
            box = tab_eval(tab, "document.getElementById('assistant-message').value")
            assert box == QUOTE + "What is the next step?", box
            assert tab_eval(tab, "window.__taken") == 1
            status = tab_eval(tab, "document.getElementById('assistant-status').textContent")
            assert "Add your question" in status, status
            # Nothing was sent: the transcript holds no message.
            assert tab_eval(tab, "document.getElementById('assistant-transcript').textContent.trim()") == ""
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")
