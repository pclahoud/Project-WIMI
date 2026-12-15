"""#1193 Wave 2: Settings, WIMI, sets up a ChatGPT plan with a fake Codex.

Through the page, by real presses: the student's own copy is found (a fake
``codex`` on a temporary ``PATH``, in a fake home, set through the test-mode
slot so no real Claude Code or Codex is ever found or run), chosen with its
version, the choice screen offers *Sign this computer in through WIMI* and
*Sign this profile in separately* with its sentences, the profile signs in
separately (the fake writes ``auth.json`` where WIMI's own folder says), and
the plan is chosen. The API-key providers stay folded under Advanced
options. Codex is the engine driven because its sign-in needs no credential
store, which the test lock turns off.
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
    printf "Starting local login server\\r\\n"
    printf "If your browser did not open, navigate to this URL:\\r\\nhttps://auth.openai.com/oauth/authorize?client=fake\\r\\n"
    sleep 1
    printf '{"fake": "sign-in"}' > "$CODEX_HOME/auth.json"
    exit 0 ;;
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
def test_a_profile_sets_up_its_chatgpt_plan_from_settings(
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

    # The plan comes first; the API-key providers are folded away.
    assert wimi_page.eval_js("document.getElementById('assistant-advanced').open") is False

    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-use-installed-codex-0\"]')")
    label = _text(wimi_page, "plan-use-installed-codex-0")
    assert label == "Use the one on this computer (version 0.174.0)", label
    _press(wimi_page, "plan-use-installed-codex-0")
    assert poll(wimi_page, "(document.querySelector('[data-testid=\"plan-program-status-codex\"]')"
                           " || {}).textContent.indexOf('WIMI uses your own Codex, version 0.174.0') === 0")

    # The choice screen, with nothing signed in on this computer (N4).
    assert _text(wimi_page, "plan-offer-sign_in_computer-codex") == "Sign this computer in through WIMI"
    assert _text(wimi_page, "plan-offer-sign_in_profile-codex") == "Sign this profile in separately"
    notes = wimi_page.eval_js(
        "Array.from(document.querySelectorAll('[data-testid^=\"plan-note-codex-\"]'))"
        ".map(n => n.textContent).join(' | ')")
    assert "one person's plan for everyone" in notes, notes
    assert "keeps your other Codex settings out" in notes, notes

    _press(wimi_page, "plan-offer-sign_in_profile-codex")
    assert poll(wimi_page, "(document.querySelector('[data-testid=\"plan-signin-status-codex\"]')"
                           " || {}).textContent === 'Signed in with ChatGPT for this profile.'",
                timeout_ms=30000)

    _press(wimi_page, "plan-choose-codex")
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-chosen-codex\"]')")
    settings = call(wimi_page, "await api.getAssistantSettings()")
    assert settings["provider"] == "chatgpt_plan" and settings["model"] is None, settings
    assert wimi_page.eval_js("document.getElementById('assistant-advanced').open") is False


@pytest.mark.slow
@pytest.mark.regression
def test_wimis_downloaded_copy_is_removed_only_when_no_profile_uses_it(
        wimi_session: WimiTestSession, wimi_page: WimiPage, tmp_path) -> None:
    """Owner, 2026-12-11 (#1193, Wave 2's questions): the Remove control.
    In use, it names the profile and is refused; free, it asks first, and
    removes WIMI's copy only."""
    from pathlib import Path
    from app.assistant.engine_install import pin_for, program_dir
    pin = pin_for("claude")
    if pin is None:
        pytest.skip("no pinned download for this system")
    data = Path(wimi_session.config.app_data_dir).resolve()
    folder = program_dir(data, pin)
    for item in pin.files:
        target = folder / item.path
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as handle:
            handle.truncate(item.size)
    elsewhere = data / "assistant_engines" / "profiles" / "keep-me"
    elsewhere.mkdir(parents=True, exist_ok=True)
    (elsewhere / "signin.json").write_text('{"claude": "profile"}')

    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistantPlan === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    call(wimi_page, "await api._callBridge('setAssistantEnginesForTest', " + json.dumps(json.dumps(
        {"home": str(tmp_path / "home"), "path": str(tmp_path / "nothing")})) + ")")
    call(wimi_page, "await api.chooseAssistantPlan('claude_plan', '')")
    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistantPlan.refresh()")

    # In use by this profile: named, and pressing Remove is refused.
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-remove-in-use-claude\"]')")
    in_use = _text(wimi_page, "plan-remove-in-use-claude") or ""
    # TestUser names its profile "Test User (<scenario>/<run>)".
    assert in_use.startswith("In use by: Test User ("), in_use
    _press(wimi_page, "plan-remove-download-claude")
    assert poll(wimi_page, "(document.getElementById('assistant-plan-message') || {}).textContent"
                           ".indexOf('is in use by') >= 0")
    assert folder.is_dir()

    # The profile leaves the plan: Remove asks first, and Cancel keeps it.
    call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
        {"provider": "local", "model": "m", "endpoint": "http://127.0.0.1:9/v1"}) + ")")
    call(wimi_page, "await SettingsAssistantPlan.refresh()")
    assert poll(wimi_page, "!document.querySelector('[data-testid=\"plan-remove-in-use-claude\"]')")
    _press(wimi_page, "plan-remove-download-claude")
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-remove-confirm-claude\"]')")
    confirm = _text(wimi_page, "plan-remove-confirm-claude")
    assert "deletes WIMI's own downloaded copy of Claude Code" in confirm, confirm
    assert "every sign-in stay as they are" in confirm, confirm
    _press(wimi_page, "plan-remove-confirm-no-claude")
    assert poll(wimi_page, "!document.querySelector('[data-testid=\"plan-remove-confirm-claude\"]')")
    assert folder.is_dir()

    _press(wimi_page, "plan-remove-download-claude")
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"plan-remove-confirm-yes-claude\"]')")
    _press(wimi_page, "plan-remove-confirm-yes-claude")
    assert poll(wimi_page, "!document.querySelector('[data-testid=\"plan-remove-download-claude\"]')")
    assert not (data / "assistant_engines" / "claude").exists()
    assert (elsewhere / "signin.json").read_text() == '{"claude": "profile"}'
