"""#1020: Settings -> Assistant's Reasoning selector saves for this computer,
reads back, and never offers Off for Anthropic.

The level reaches the wire in tests/app/test_assistant_reasoning.py; this is
the page's half: a pressed Save stores what the select shows, and a provider
that cannot take Off does not show it.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.w114_form_ready import poll

SHOWN = ("(id => { const n = document.getElementById(id);"
         " return !!n && !n.closest('[hidden]') && n.getClientRects().length > 0; })")
OFF_OFFERED = ("(() => { const o = document.querySelector("
               "'#assistant_reasoning option[value=\"none\"]');"
               " return !o.hidden && !o.disabled; })()")


def _choose(page, select_id, value):
    page.eval_js(f"(() => {{ const s = document.getElementById('{select_id}');"
                 f" s.value = {json.dumps(value)}; s.dispatchEvent(new Event('change'));"
                 f" return true; }})()")


@pytest.mark.slow
@pytest.mark.regression
def test_the_reasoning_level_is_saved_and_off_is_not_offered_for_claude(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistant === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistant.refresh()")
    assert wimi_page.eval_js(f"{SHOWN}('assistant_reasoning')") is False, (
        "with no model chosen there is nothing to set a reasoning level for")

    # #1193 Wave 2: the API-key providers and the model on this computer are
    # under Advanced options, closed until one of them is chosen. A student
    # opens it first, so the scenario does too, by a real press.
    assert wimi_page.eval_js("document.getElementById('assistant-advanced').open") is False
    wimi_page.locator(css="#assistant-advanced > summary").click()
    assert poll(wimi_page, "document.getElementById('assistant-advanced').open === true")

    _choose(wimi_page, "assistant_provider", "local")
    wimi_page.eval_js("document.getElementById('assistant_model').value = 'fake-model';"
                      " document.getElementById('assistant_endpoint').value ="
                      " 'http://127.0.0.1:9/v1'; true")
    assert poll(wimi_page, f"{SHOWN}('assistant_reasoning')")
    assert wimi_page.eval_js(OFF_OFFERED) is True
    _choose(wimi_page, "assistant_reasoning", "none")
    wimi_page.locator(css="#assistant-save").click()
    assert poll(wimi_page, "!document.getElementById('assistant-save-message').hidden")
    stored = wimi_session.user.db.fetchone(
        "SELECT assistant_provider, assistant_reasoning_effort FROM device_settings"
        " WHERE assistant_provider IS NOT NULL")
    assert (stored["assistant_provider"], stored["assistant_reasoning_effort"]) == ("local", "none"), stored

    # Read back after a reload of the section's state.
    call(wimi_page, "await SettingsAssistant.refresh()")
    assert wimi_page.eval_js("document.getElementById('assistant_reasoning').value") == "none"

    # Anthropic: Off is not offered, and the shown value falls back.
    _choose(wimi_page, "assistant_provider", "anthropic")
    assert poll(wimi_page, f"!{OFF_OFFERED}")
    assert wimi_page.eval_js("document.getElementById('assistant_reasoning').value") == ""
    _choose(wimi_page, "assistant_reasoning", "low")
    wimi_page.locator(css="#assistant-save").click()
    assert poll(wimi_page, "document.getElementById('assistant-save-message').textContent"
                           ".includes('Saved')")
    stored = wimi_session.user.db.fetchone(
        "SELECT assistant_provider, assistant_reasoning_effort FROM device_settings"
        " WHERE assistant_provider IS NOT NULL")
    assert (stored["assistant_provider"], stored["assistant_reasoning_effort"]) == ("anthropic", "low"), stored
