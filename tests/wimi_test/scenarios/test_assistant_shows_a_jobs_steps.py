"""#1193 Wave 9, in the running app: the panel's model lists the steps of a
long job with ``set_progress_steps`` and marks them with
``mark_progress_step``; the panel draws the list above the message box.

1. The model lists three steps, marks the first done and the second
   started. The panel shows the title, "1 of 3 done", and each step's state
   in words (Done, Started, To do); the started step is the current one, and
   the live region said the last change.
2. "Hide steps", pressed from the keyboard, folds the list away and says so
   with ``aria-expanded``; pressed again, it comes back.
3. New takes the list away; reopening the conversation from Past
   conversations draws it again as it was.

The "model" is :class:`FakeModelServer`, an OpenAI-compatible server on
127.0.0.1 in this test process; nothing leaves the machine.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.w114_form_ready import poll

STEPS = ["Read the question on the page", "Find its subject", "Log the entry"]
SECTION = "document.getElementById('assistant-progress')"

_DRAWN = """(() => {
    const s = document.getElementById('assistant-progress');
    const list = document.getElementById('assistant-progress-list');
    return {
        hidden: s.hidden,
        title: document.getElementById('assistant-progress-title').textContent,
        count: document.getElementById('assistant-progress-count').textContent,
        states: [...list.querySelectorAll('[data-testid="assistant-progress-state"]')]
                  .map(n => n.textContent),
        texts: [...list.querySelectorAll('.assistant-progress-text')].map(n => n.textContent),
        current: [...list.children].findIndex(li => li.getAttribute('aria-current') === 'step'),
        spoken: [...list.children].map(li => li.textContent),
        listShown: !list.hidden && list.getBoundingClientRect().height > 0,
    };
})()"""


def _press_enter(tab) -> None:
    tab.Input.dispatchKeyEvent(type="keyDown", key="Enter", code="Enter", text="\r",
                               windowsVirtualKeyCode=13, nativeVirtualKeyCode=13)
    tab.Input.dispatchKeyEvent(type="keyUp", key="Enter", code="Enter",
                               windowsVirtualKeyCode=13, nativeVirtualKeyCode=13)


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_draws_a_jobs_steps_and_keeps_them_with_the_conversation(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    with FakeModelServer([
        tool_call_reply("call_1", "set_progress_steps",
                        {"title": "Three questions", "steps": STEPS}),
        tool_call_reply("call_2", "mark_progress_step", {"step": 1, "state": "done"}),
        tool_call_reply("call_3", "mark_progress_step", {"step": 2, "state": "started"}),
        text_reply("Working on the second one."),
    ]) as model:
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
                assert tab_eval(tab, SECTION + ".hidden") is True, "nothing to show yet"
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Log the three questions I missed.")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('Working on the second one')", timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))

                # 1. drawn, each state in words.
                drawn = tab_eval(tab, _DRAWN)
                assert drawn["hidden"] is False and drawn["listShown"] is True, drawn
                assert drawn["title"] == "Three questions", drawn
                assert drawn["count"] == "1 of 3 done", drawn
                assert drawn["states"] == ["Done", "Started", "To do"], drawn
                assert drawn["texts"] == STEPS, drawn
                assert drawn["current"] == 1, drawn
                assert drawn["spoken"][1] == "▸Step 2 of 3, StartedFind its subject", drawn
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-progress-status').textContent"
                                " === 'Step 2 of 3 started: Find its subject.'"), (
                    tab_eval(tab, "document.getElementById('assistant-progress-status').textContent"))

                # 2. fold and unfold from the keyboard.
                tab_eval(tab, "document.getElementById('assistant-progress-toggle').focus()")
                _press_enter(tab)
                folded = tab_eval(tab, """(() => {
                    const t = document.getElementById('assistant-progress-toggle');
                    return {expanded: t.getAttribute('aria-expanded'), label: t.textContent,
                            listHidden: document.getElementById('assistant-progress-list').hidden,
                            count: document.getElementById('assistant-progress-count').textContent};
                })()""")
                assert folded == {"expanded": "false", "label": "Show steps",
                                  "listHidden": True, "count": "1 of 3 done"}, folded
                _press_enter(tab)
                assert tab_eval(tab, _DRAWN)["listShown"] is True

                # 3. New takes it away; reopening draws it again.
                tab_click(tab, "#assistant-new")
                assert tab_poll(wimi_page, tab, SECTION + ".hidden === true"), tab_eval(tab, _DRAWN)
                tab_click(tab, "#assistant-history-toggle")
                assert tab_poll(wimi_page, tab,
                                "!!document.querySelector('[data-testid=\"assistant-history-open\"]')")
                tab_click(tab, "[data-testid='assistant-history-open']")
                assert tab_poll(wimi_page, tab, SECTION + ".hidden === false")
                again = tab_eval(tab, _DRAWN)
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")

    assert again["states"] == ["Done", "Started", "To do"], again
    assert again["count"] == "1 of 3 done" and again["title"] == "Three questions", again
