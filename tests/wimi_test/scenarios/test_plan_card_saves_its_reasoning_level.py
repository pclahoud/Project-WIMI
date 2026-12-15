"""#1241: a plan's card in Settings, WIMI, shows and saves the Reasoning level.

The plan engines read the stored ``assistant_reasoning_effort`` (m045) at
Send. Before #1241 the only control for it sat under Advanced options and was
hidden while a plan was chosen, so a plan ran at a level the student could
neither see nor change. Here the Claude plan is chosen, its card shows the
stored level, a new level is picked and saved with the card's own button
(a real press), and the stored setting changes. The ChatGPT card offers no
Off, which Codex does not take. No engine program is found or run: the
engines are pointed at an empty folder through the test-mode slot.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.w114_form_ready import poll


def _options(page, testid):
    return page.eval_js(
        f"Array.from(document.querySelector('[data-testid=\"{testid}\"]').options)"
        ".map(o => o.value)")


@pytest.mark.slow
@pytest.mark.regression
def test_the_plan_card_saves_the_reasoning_level_the_plan_uses(
        wimi_session: WimiTestSession, wimi_page: WimiPage, tmp_path) -> None:
    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistantPlan === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    call(wimi_page, "await api._callBridge('setAssistantEnginesForTest', " + json.dumps(json.dumps(
        {"home": str(tmp_path / "home"), "path": str(tmp_path / "nothing")})) + ")")
    # A level saved earlier for an API-key provider, then the Claude plan chosen
    # through the two-argument form, which keeps it.
    call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
        {"provider": "local", "model": "m", "endpoint": "http://127.0.0.1:9/v1",
         "reasoning": "low"}) + ")")
    call(wimi_page, "await api.chooseAssistantPlan('claude_plan', '')")
    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistantPlan.refresh()")

    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-reasoning-claude\"]')")
    # The card is visible while the plan is chosen, and shows the stored level.
    assert wimi_page.eval_js(
        "document.querySelector('[data-testid=\"plan-reasoning-claude\"]').offsetParent !== null")
    assert wimi_page.eval_js(
        "document.querySelector('[data-testid=\"plan-reasoning-claude\"]').value") == "low"
    assert _options(wimi_page, "plan-reasoning-claude") == ["", "none", "low", "medium", "high"]
    assert _options(wimi_page, "plan-reasoning-codex") == ["", "low", "medium", "high"]

    wimi_page.eval_js(
        "(s => { s.value = 'high'; s.dispatchEvent(new Event('change', {bubbles: true})); })"
        "(document.querySelector('[data-testid=\"plan-reasoning-claude\"]')); true")
    wimi_page.locator(testid="plan-choose-claude").click()
    assert poll(wimi_page, "(document.getElementById('assistant-plan-message') || {}).textContent"
                           ".indexOf('WIMI uses your Claude plan') === 0")
    settings = call(wimi_page, "await api.getAssistantSettings()")
    assert settings["provider"] == "claude_plan" and settings["reasoning"] == "high", settings
    # Redrawn from the saved state.
    assert poll(wimi_page,
                "document.querySelector('[data-testid=\"plan-reasoning-claude\"]').value === 'high'")
