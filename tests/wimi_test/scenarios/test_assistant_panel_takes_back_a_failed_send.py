"""A send that fails before WIMI answers is taken back, and a resend asks
once (#1105).

On machine B the owner's first message failed (no key saved), the owner
fixed it and sent the same message again, and the model received it twice
in a row. Now the panel drops the failed message's row, puts its words back
in the message box, and says so; pressing Send again reaches the model with
the message once, and the saved conversation holds it once.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
)
from _helpers.w114_form_ready import poll

QUESTION = "What does a raised D-dimer tell me?"
LOG = "document.getElementById('assistant-transcript')"


@pytest.mark.slow
@pytest.mark.regression
def test_a_failed_send_is_taken_back_and_a_resend_asks_once(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    with FakeModelServer([401, text_reply("It points toward a clot.")]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text=QUESTION)
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab, f"{LOG}.textContent.includes('was not sent')",
                                timeout_ms=40000), tab_eval(tab, f"{LOG}.textContent")
                assert tab_eval(tab, f"{LOG}.querySelectorAll('.assistant-item--student').length") == 0
                assert tab_eval(tab, "document.getElementById('assistant-message').value") == QUESTION

                # The words are back in the box: Send again, as the owner did.
                assert tab_poll(wimi_page, tab, "!document.getElementById('assistant-send').disabled")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab, f"{LOG}.textContent.includes('toward a clot')",
                                timeout_ms=40000), tab_eval(tab, f"{LOG}.textContent")
                assert tab_eval(tab, f"{LOG}.querySelectorAll('.assistant-item--student').length") == 1

        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        assert len(model.requests) == 2
        users = [m for m in model.requests[1]["body"]["messages"] if m.get("role") == "user"]
        assert [m.get("content") for m in users] == [QUESTION], users

    stored = wimi_session.user.db.fetchall(
        "SELECT messages_json FROM assistant_conversations")
    assert len(stored) == 1, stored
    roles = [m["role"] for m in json.loads(stored[0]["messages_json"])]
    assert roles == ["user", "assistant"], roles
