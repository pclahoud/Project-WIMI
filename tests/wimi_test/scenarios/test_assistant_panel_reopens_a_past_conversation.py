"""#1077 change 2: the panel keeps past conversations and reopens one.

Owner, 2026-11-21: keep past conversations, "a list of earlier
conversations to reopen, stored in the profile so it travels with a
``.wimi``; one runs at a time".

The student asks one thing, presses New, asks another, opens Past
conversations and reopens the first by a hit-tested click. The transcript
must show the first conversation again, the model must be sent its earlier
messages when the student carries on, and both conversations must be rows
in the profile's ``assistant_conversations`` table. The model is a
:class:`FakeModelServer` on 127.0.0.1.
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

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")
TRANSCRIPT = "document.getElementById('assistant-transcript').textContent"


def _ask(wimi_page, tab, text: str, answer: str) -> None:
    tab_click(tab, "#assistant-message")
    tab.Input.insertText(text=text)
    tab_click(tab, "#assistant-send")
    assert tab_poll(wimi_page, tab, f"{TRANSCRIPT}.includes({json.dumps(answer)})",
                    timeout_ms=40000), tab_eval(tab, TRANSCRIPT)
    assert tab_poll(wimi_page, tab, "!document.getElementById('assistant-send').disabled")


@pytest.mark.slow
@pytest.mark.regression
def test_a_past_conversation_reopens_and_carries_on(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    with FakeModelServer([
        text_reply("Preload is the stretch before contraction."),
        text_reply("Here is a plan for your week."),
        text_reply("Afterload is the load the ventricle pumps against."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                _ask(wimi_page, tab, "What is preload?", "stretch before contraction")
                tab_click(tab, "#assistant-new")
                assert tab_poll(wimi_page, tab, f"{TRANSCRIPT} === ''")
                _ask(wimi_page, tab, "Plan my week", "plan for your week")

                tab_click(tab, "#assistant-history-toggle")
                assert tab_poll(wimi_page, tab,
                                "document.querySelectorAll('#assistant-history-list li').length === 2"), (
                    tab_eval(tab, "document.getElementById('assistant-history').innerText"))
                titles = tab_eval(tab, "[...document.querySelectorAll('.assistant-history-name')]"
                                       ".map(n => n.textContent)")
                assert titles == ["Plan my week", "What is preload?"], titles
                assert "fake-model" in tab_eval(
                    tab, "document.querySelector('.assistant-history-meta').textContent")

                tab_click(tab, "#assistant-history-list li:nth-child(2) .assistant-history-open")
                assert tab_poll(wimi_page, tab,
                                f"{TRANSCRIPT}.includes('What is preload?')"
                                f" && !{TRANSCRIPT}.includes('Plan my week')"), tab_eval(tab, TRANSCRIPT)
                assert tab_eval(tab, "document.getElementById('assistant-history').hidden") is True

                _ask(wimi_page, tab, "And afterload?", "load the ventricle pumps against")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        last = model.requests[-1]["body"]["messages"]
        users = [m["content"] for m in last if m["role"] == "user"]
        assert users == ["What is preload?", "And afterload?"], users

    rows = wimi_session.user.db.fetchall(
        "SELECT title, model, messages_json FROM assistant_conversations ORDER BY id")
    assert [(r["title"], r["model"]) for r in rows] == [
        ("What is preload?", "fake-model"), ("Plan my week", "fake-model")], rows
    assert len(json.loads(rows[0]["messages_json"])) == 4
