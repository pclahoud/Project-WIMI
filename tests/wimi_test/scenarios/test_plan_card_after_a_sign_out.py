"""#1265 (comment 16880): Settings, WIMI, after a plan's sign-out.

The MacBook's release check, signed in to both plans with ChatGPT in use:
signing out of Claude only put *"This profile is signed out."* on the top
line while ChatGPT was still signed in, and signing out of ChatGPT left
*"WIMI uses your ChatGPT plan in this profile on this computer."* above
*"Not signed in with ChatGPT yet."*

Driven with a fake ``codex`` on a temporary ``PATH`` in a fake home, set
through the test-mode slot, so no real Codex runs and no real sign-in is
made or read: the profile signs in separately (the fake writes a stand-in
``auth.json``), chooses the plan, and signs out by a real press. Codex is
the engine driven because its sign-in needs no credential store.
"""
from __future__ import annotations

import json
import sys

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.w114_form_ready import poll

FAKE_CODEX = """#!/bin/sh
case "$1" in
  --version) echo "codex-cli 0.174.0" ;;
  login)
    printf "If your browser did not open, navigate to this URL:\\r\\nhttps://auth.openai.com/oauth/authorize?client=fake\\r\\n"
    sleep 1
    printf '{"fake": "sign-in"}' > "$CODEX_HOME/auth.json"
    exit 0 ;;
  logout) exit 0 ;;
esac
"""


def _text(page, testid):
    return page.eval_js(
        f"(n => n ? n.textContent : null)(document.querySelector('[data-testid=\"{testid}\"]'))")


def _press(page, testid):
    page.locator(testid=testid).click()


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.skipif(sys.platform.startswith("win"), reason="the fake engine is a shell script")
def test_a_sign_out_names_its_plan_and_the_card_stops_saying_it_is_used(
        wimi_session: WimiTestSession, wimi_page: WimiPage, tmp_path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    codex = bin_dir / "codex"
    codex.write_text(FAKE_CODEX)
    codex.chmod(0o755)

    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistantPlan === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    call(wimi_page, "await api._callBridge('setAssistantEnginesForTest', " + json.dumps(json.dumps(
        {"home": str(tmp_path / "home"), "path": str(bin_dir)})) + ")")
    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistantPlan.refresh()")

    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-use-installed-codex-0\"]')")
    _press(wimi_page, "plan-use-installed-codex-0")
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-offer-sign_in_profile-codex\"]')"
                           " && !document.querySelector('[data-testid=\"plan-offer-sign_in_profile-codex\"]').disabled")
    _press(wimi_page, "plan-offer-sign_in_profile-codex")
    assert poll(wimi_page, "(document.querySelector('[data-testid=\"plan-signin-status-codex\"]')"
                           " || {}).textContent === 'Signed in with ChatGPT for this profile.'",
                timeout_ms=30000)
    _press(wimi_page, "plan-choose-codex")
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-chosen-codex\"]')")
    assert _text(wimi_page, "plan-chosen-codex") == \
        "WIMI uses your ChatGPT plan in this profile on this computer."

    _press(wimi_page, "plan-signout-profile-codex")
    assert poll(wimi_page, "(document.querySelector('[data-testid=\"plan-signin-status-codex\"]')"
                           " || {}).textContent.indexOf('Not signed in with ChatGPT yet') === 0")
    # The top line names the plan it signed out of.
    assert _text(wimi_page, "assistant-plan-message") == "This profile is signed out of ChatGPT."
    # The plan stays chosen, and the card no longer says WIMI uses it.
    assert _text(wimi_page, "plan-chosen-codex") == \
        "WIMI is set to use your ChatGPT plan in this profile. Sign in below to use it."
