"""#1079: "Control the bank page" beside Send, the same switch as Settings.

Owner, 2026-11-21 (#1079 comment 14555): the assistant's control of the
question bank pane has its own switch, off by default, in Settings,
Assistant, and "this switch should also be in the message bar for quick
toggling".

A hit-tested click on the panel's checkbox must turn the setting on in the
window's own ``device_settings`` row, and Settings must then show it on; a
hit-tested click in Settings turns it off again, and the panel shows that
when it re-reads its state (it does on focus).
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll,
)
from _helpers.w114_form_ready import poll

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")
TOGGLE = "document.getElementById('assistant-browser-toggle').checked"


def _stored(wimi_session) -> bool:
    row = wimi_session.user.db.fetchone(
        "SELECT MAX(browser_control_enabled) AS on_ FROM device_settings")
    return bool(row and row["on_"])


@pytest.mark.slow
@pytest.mark.regression
def test_the_message_bar_switch_and_settings_are_one_setting(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    with FakeModelServer([]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
            {"provider": "local", "model": "fake-model", "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        assert call(wimi_page, "await api.getAssistantSettings()")[
            "browser_control_enabled"] is False, "off until the student turns it on"
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                assert tab_eval(tab, TOGGLE) is False
                where = tab_eval(tab, """(() => {
                    const box = document.getElementById('assistant-browser-toggle');
                    const send = document.getElementById('assistant-send');
                    const a = box.getBoundingClientRect(), b = send.getBoundingClientRect();
                    return {same_row: Math.abs((a.top + a.bottom) - (b.top + b.bottom)) < 24,
                            before_send: a.right <= b.left, drawn: a.width > 0};
                })()""")
                assert where == {"same_row": True, "before_send": True, "drawn": True}, where
                tab_click(tab, "#assistant-browser-toggle")
                assert tab_poll(wimi_page, tab, TOGGLE)
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-status').textContent"
                                ".includes('navigate, click and type')")
                assert _stored(wimi_session), "the panel's switch did not reach device_settings"

                wimi_page.goto("settings")
                assert poll(wimi_page, "!document.querySelector('[data-page-gated][inert]')"
                            " && document.getElementById('assistant_browser_control') !== null")
                wimi_page.locator(css='[data-testid="settings-nav-assistant"]').click()
                assert poll(wimi_page, "document.getElementById('assistant_browser_control')"
                            ".checked === true"), "Settings does not show the panel's switch"
                wimi_page.locator(css='[data-testid="assistant-browser-control"]').click()
                assert poll(wimi_page, "document.getElementById('assistant-browser-control-message')"
                            ".textContent.includes('cannot control')")
                assert not _stored(wimi_session)
                tab_eval(tab, "window.AssistantPanel.refreshState()")
                assert tab_poll(wimi_page, tab, "!" + TOGGLE), (
                    "the panel still shows the switch on after Settings turned it off")
                assert call(wimi_page, "await api.getAssistantSettings()")[
                    "bank_read_enabled"] is False, "reading is a separate switch"
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
