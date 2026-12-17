"""#1258: "Changing things is off" names Anki while an assistant can change it.

Owner, #1258 comment 17055 ("Name the exception"): with "Let assistants
make changes" off and the Anki change switch on (with the read switch it
needs), the notice reads "Changing things is off, so WIMI can look things up
but not change them. Anki is separate: assistants can still change your Anki
cards."; with the Anki change switch off the sentence is unchanged. Both
surfaces: the assistant panel's notice and Settings, WIMI's line.

The panel is open beside the dashboard and is never focused while the
switches change, so its notice must follow from the push
(``switches_changed``), not from its focus handler. Settings is driven with
hit-tested clicks on the Anki switches.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import FakeModelServer, call, panel_tab, tab_poll
from _helpers.w114_form_ready import poll

OFF = "Changing things is off, so WIMI can look things up but not change them."
ANKI = "Anki is separate: assistants can still change your Anki cards."

PANEL_TEXT = "document.getElementById('assistant-writes-off-text').textContent.trim()"
READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_notice_names_anki_while_it_can_be_changed(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    call(wimi_page, "await api.updateUserPreferences({mcp_write_enabled: false})")
    with FakeModelServer([]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
            {"provider": "local", "model": "fake-model", "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                assert tab_poll(wimi_page, tab,
                                "!document.getElementById('assistant-writes-off').hidden")
                assert tab_poll(wimi_page, tab, f"{PANEL_TEXT} === {json.dumps(OFF)}"), (
                    "with the Anki switches off the sentence is the old one")

                call(wimi_page, "await api.setAssistantAnkiReadEnabled(true)")
                call(wimi_page, "await api.setAssistantAnkiChangeEnabled(true)")
                assert tab_poll(wimi_page, tab,
                                f"{PANEL_TEXT} === {json.dumps(OFF + ' ' + ANKI)}"), (
                    "the notice did not name Anki once its change switch was on")

                call(wimi_page, "await api.setAssistantAnkiChangeEnabled(false)")
                assert tab_poll(wimi_page, tab, f"{PANEL_TEXT} === {json.dumps(OFF)}"), (
                    "the notice kept naming Anki after its change switch went off")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
            call(wimi_page, "await api.setAssistantAnkiReadEnabled(false)")


SETTINGS_TEXT = "document.getElementById('assistant-writes').textContent"


@pytest.mark.slow
@pytest.mark.regression
def test_the_settings_line_names_anki_while_it_can_be_changed(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    call(wimi_page, "await api.updateUserPreferences({mcp_write_enabled: false})")
    wimi_page.goto("settings")
    assert poll(wimi_page, "!document.querySelector('[data-page-gated][inert]')"
                " && document.getElementById('assistant_anki_read') !== null")
    wimi_page.locator(css='[data-testid="settings-nav-assistant"]').click()
    assert poll(wimi_page, "document.getElementById('assistant_anki_read')"
                ".getBoundingClientRect().width > 0")
    assert poll(wimi_page, f"{SETTINGS_TEXT}.startsWith({json.dumps(OFF)})")
    assert wimi_page.eval_js(f"{SETTINGS_TEXT}.includes({json.dumps(ANKI)})") is False

    wimi_page.locator(css='[data-testid="assistant-anki-read"]').click()
    assert poll(wimi_page, "!document.getElementById('assistant_anki_change').disabled")
    assert wimi_page.eval_js(f"{SETTINGS_TEXT}.includes({json.dumps(ANKI)})") is False, (
        "reading alone lets nothing change")

    wimi_page.locator(css='[data-testid="assistant-anki-change"]').click()
    assert poll(wimi_page, f"{SETTINGS_TEXT}.startsWith({json.dumps(OFF)})"
                f" && {SETTINGS_TEXT}.endsWith({json.dumps(ANKI)})"), (
        "the line did not name Anki once its change switch was on")

    # Reading off stops changes, whatever the change switch keeps.
    wimi_page.locator(css='[data-testid="assistant-anki-read"]').click()
    assert poll(wimi_page, f"!{SETTINGS_TEXT}.includes({json.dumps(ANKI)})"), (
        "the line kept naming Anki once reading went off")
