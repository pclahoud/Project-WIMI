"""#1079 follow-up: the assistant's actions drawn like Claude Code's action lines.

Owner's choice of visuals (#1079 comment 14585 and after): one compact row
per action -- a status dot (WIMI the Fox in the action's pose since #1090), a bold verb and its target -- with one indented
"⎿" result line under it; a run of actions grouped under a real button with
``aria-expanded`` and a count; and a reopened past conversation (#1077)
drawing its saved actions the same way.

The model (a :class:`FakeModelServer`) asks for two pane actions with
control of the bank page off, so both come back refused: that exercises the
error state without a question bank. The group is collapsed with a
hit-tested click, then the conversation is reopened from the history.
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

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")

ROWS = """(() => Array.from(document.querySelectorAll('.assistant-action')).map(row => ({
    state: row.dataset.state,
    said: row.querySelector('.assistant-sr-only').textContent,
    verb: row.querySelector('.assistant-action-verb').textContent,
    target: (row.querySelector('.assistant-action-target') || {}).textContent || '',
    result: row.querySelector('.assistant-action-result').textContent,
    dot_hidden: row.querySelector('.assistant-action-fox').getAttribute('aria-hidden'),
    pose: row.querySelector('.assistant-action-fox svg').dataset.pose,
    mark: !!row.querySelector('.assistant-action-fox .wf-mark'),
    verb_weight: getComputedStyle(row.querySelector('.assistant-action-verb')).fontWeight,
})))()"""

GROUP = """(() => {
    const groups = document.querySelectorAll('.assistant-actions');
    const g = groups[groups.length - 1];
    const b = g.querySelector('.assistant-actions-toggle');
    const list = g.querySelector('.assistant-actions-list');
    return {groups: groups.length, label: b.textContent, tag: b.localName,
            expanded: b.getAttribute('aria-expanded'),
            controls: b.getAttribute('aria-controls') === list.id,
            list_shown: getComputedStyle(list).display !== 'none',
            mono: /mono/i.test(getComputedStyle(g).fontFamily)};
})()"""

EXPECTED = [
    {"state": "error", "said": "Not done: ", "verb": "Find", "target": " “next page”",
     "result": "⎿ refused: controlling the bank page is off", "dot_hidden": "true",
     "pose": "magnify", "mark": True},
    {"state": "error", "said": "Not done: ", "verb": "Back", "target": "",
     "result": "⎿ refused: controlling the bank page is off", "dot_hidden": "true",
     "pose": "trot", "mark": True},
]


def _plain(rows):
    return [{k: v for k, v in r.items() if k != "verb_weight"} for r in rows]


@pytest.mark.slow
@pytest.mark.regression
def test_actions_are_rows_grouped_under_a_button_and_reopen_the_same(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    replies = [tool_call_reply("c1", "bank_find", {"text": "next page"}),
               tool_call_reply("c2", "bank_back", {}),
               text_reply("Control of the bank page is off.")]
    with FakeModelServer(replies) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
            {"provider": "local", "model": "fake-model", "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Go to the next page")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('Control of the bank page is off.')", timeout_ms=40000)
                rows = tab_eval(tab, ROWS)
                assert _plain(rows) == EXPECTED, rows
                assert all(int(r["verb_weight"]) >= 600 for r in rows), rows
                group = tab_eval(tab, GROUP)
                assert group == {"groups": 1, "label": "2 actions", "tag": "button",
                                 "expanded": "true", "controls": True,
                                 "list_shown": True, "mono": True}, group
                assert tab_eval(tab, "document.getElementById('assistant-continue').hidden") is True

                tab_click(tab, ".assistant-actions-toggle")
                group = tab_eval(tab, GROUP)
                assert group["expanded"] == "false" and group["list_shown"] is False, group

                # The turn is saved; reopen it from the history.
                tab_click(tab, "#assistant-new")
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-action')")
                tab_click(tab, "#assistant-history-toggle")
                assert tab_poll(wimi_page, tab,
                                "!!document.querySelector('[data-testid=\"assistant-history-open\"]')")
                tab_click(tab, '[data-testid="assistant-history-open"]')
                assert tab_poll(wimi_page, tab,
                                "document.querySelectorAll('.assistant-action').length === 2")
                assert _plain(tab_eval(tab, ROWS)) == EXPECTED
                assert tab_eval(tab, GROUP)["label"] == "2 actions"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
