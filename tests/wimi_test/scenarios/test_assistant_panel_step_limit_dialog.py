"""#1095: a turn that reaches the step limit opens a dialog over the panel.

Owner, 2026-11-22 (#1095 comment 14725): "a pop-up that tells users they
can change the amount of actions an assistant can take if it reaches the
max in one turn". The limit is set to 5 in the profile; a fake model asks
for a tool every time (different arguments, so the repetition guard never
ends the turn first). Measured, through a real turn:

* the dialog appears, names 5 steps, is a dialog on the shared modal
  pattern, and takes focus;
* its Continue grants exactly 5 more model replies, and the second cap
  opens it again;
* it draws an accessibility boundary (#420: the panel has live regions, the
  transcript's ``role="log"`` and the status line): with it open the panel
  exposes fewer nodes than with it closed over the same transcript, the
  background's header buttons are not reachable, and ``modal_dialog.js``
  holds ``aria-hidden`` attributes. The dialog is opened by its real
  invoker, the end of a turn, so focus moves into it as it does for a
  student;
* Not now closes it and leaves the Continue beside Send;
* its link opens Settings, WIMI, in the main view with the step-limit field
  focused, and leaves the Continue beside Send, which then carries the
  turn on to the model's answer.

Every press is a hit-tested click.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.page_gate import ax_mentions, ax_snapshot, ax_summary
from _helpers.w114_form_ready import poll

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")
OPEN = "!document.getElementById('assistant-step-limit').hidden"
DIALOG = """(() => {
    const back = document.getElementById('assistant-step-limit');
    const box = back.querySelector('[data-modal-surface]');
    return {
        shown: !back.hidden && getComputedStyle(back).display !== 'none',
        role: box.getAttribute('role'), modal: box.getAttribute('aria-modal'),
        title: document.getElementById('assistant-step-limit-title').textContent,
        focus_inside: box.contains(document.activeElement),
        link: document.getElementById('assistant-step-limit-settings').textContent,
    };
})()"""


def _tools(start, count):
    return [tool_call_reply(f"c{i}", "list_exams", {"limit": i + 1})
            for i in range(start, start + count)]


@pytest.mark.slow
@pytest.mark.regression
def test_the_step_limit_dialog_continues_and_links_to_the_setting(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    assert call(wimi_page, "await api.setAssistantStepLimit('5')")["step_limit"] == 5
    replies = _tools(0, 15) + [text_reply("Here is what I found.")]
    with FakeModelServer(replies) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
            {"provider": "local", "model": "fake-model", "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                assert tab_eval(tab, OPEN) is False, "the dialog must ship hidden"
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Look through my exams")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab, OPEN, timeout_ms=40000)
                assert len(model.requests) == 5
                dialog = tab_eval(tab, DIALOG)
                assert dialog == {"shown": True, "role": "dialog", "modal": "true",
                                  "title": "WIMI stopped after 5 steps",
                                  "focus_inside": True,
                                  "link": "Change how many steps WIMI may take"}, dialog

                # The dialog's Continue: exactly one more batch of 5.
                tab_click(tab, "#assistant-step-limit-continue")
                assert tab_poll(wimi_page, tab, "!" + OPEN)
                assert tab_poll(wimi_page, tab, OPEN, timeout_ms=40000)
                assert len(model.requests) == 10

                # The boundary, measured open against closed on the same transcript.
                panel = SimpleNamespace(tab=tab)
                tab.Accessibility.enable()
                assert tab_poll(wimi_page, tab, "window.ModalDialog.hiddenCount() > 0")
                opened = ax_snapshot(panel)
                held = tab_eval(tab, "window.ModalDialog.hiddenCount()")
                tab_click(tab, "#assistant-step-limit-close")
                assert tab_poll(wimi_page, tab, "!" + OPEN)
                assert tab_poll(wimi_page, tab, "window.ModalDialog.hiddenCount() === 0")
                closed = ax_snapshot(panel)
                assert "dialog" in opened["roles"] and "dialog" not in closed["roles"], (
                    ax_summary(opened))
                assert opened["exposed"] < closed["exposed"], (
                    f"{ax_summary(opened)} || {ax_summary(closed)}")
                assert ax_mentions(opened, "WIMI stopped after 5 steps")
                assert not ax_mentions(opened, "Past conversations"), ax_summary(opened)
                assert ax_mentions(closed, "Past conversations")
                assert held > 0
                # Not now leaves Continue beside Send, focused.
                assert tab_eval(tab, "document.activeElement.id") == "assistant-continue"
                tab_click(tab, "#assistant-continue")
                assert tab_poll(wimi_page, tab, OPEN, timeout_ms=40000)
                assert len(model.requests) == 15

                # The link: Settings, WIMI, at the field, in the main view.
                tab_click(tab, "#assistant-step-limit-settings")
                assert tab_poll(wimi_page, tab, "!" + OPEN)
                assert poll(wimi_page, "location.pathname.endsWith('/settings.html')"
                                       " && document.activeElement"
                                       " && document.activeElement.id === 'assistant_step_limit'"
                                       " && document.getElementById('assistant-settings')"
                                       ".classList.contains('active')", timeout_ms=20000)
                assert wimi_page.eval_js(
                    "document.getElementById('assistant_step_limit').value") == "5"

                # Continue beside Send is still there and carries the turn on.
                assert tab_eval(tab, "document.getElementById('assistant-continue').hidden") is False
                tab_click(tab, "#assistant-continue")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('Here is what I found.')", timeout_ms=40000)
                assert tab_eval(tab, OPEN) is False
                assert len(model.requests) == 16
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
