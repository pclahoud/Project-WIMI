"""#1095: Settings -> WIMI's step limit saves into the profile, and a
number outside 5 to 500 is refused with a sentence, not clamped.

Owner, 2026-11-22 (#1095 comment 14725): "5 to 500, 50 as default". The
field saves as it changes through ``setAssistantStepLimit``; the value is
``user_preferences.assistant_step_limit`` (m055). The limit reaching a turn
is tests/app/test_assistant_step_limit.py; this is the page's half.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.w114_form_ready import poll

FIELD = "#assistant_step_limit"
MESSAGE = "document.getElementById('assistant-step-limit-message')"


def _stored(session):
    row = session.user.db.fetchone(
        "SELECT assistant_step_limit FROM user_preferences ORDER BY rowid LIMIT 1")
    return row["assistant_step_limit"] if row else None


@pytest.mark.slow
@pytest.mark.regression
def test_the_step_limit_saves_and_an_out_of_range_number_is_refused(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistant === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistant.refresh()")
    field = wimi_page.eval_js("""(() => { const f = document.getElementById('assistant_step_limit');
        return {value: f.value, min: f.min, max: f.max, shown: f.getClientRects().length > 0,
                label: document.querySelector('label[for="assistant_step_limit"]').textContent}; })()""")
    assert field == {"value": "50", "min": "5", "max": "500", "shown": True,
                     "label": "Steps WIMI may take before it stops and asks you"}, field
    assert _stored(wimi_session) is None, "an untouched profile keeps NULL, meaning 50"

    wimi_page.locator(css=FIELD).fill("600")
    assert poll(wimi_page, f"!{MESSAGE}.hidden && {MESSAGE}.classList.contains('is-error')")
    refusal = wimi_page.eval_js(f"{MESSAGE}.textContent")
    assert "5" in refusal and "500" in refusal and refusal.endswith("."), refusal
    assert wimi_page.eval_js(f"document.querySelector('{FIELD}').value") == "50", (
        "a refused number must put the saved one back, never a clamped 500")
    assert _stored(wimi_session) is None

    wimi_page.locator(css=FIELD).fill("7")
    assert poll(wimi_page, f"!{MESSAGE}.classList.contains('is-error')"
                           f" && {MESSAGE}.textContent.includes('7 steps')")
    assert _stored(wimi_session) == 7
    assert call(wimi_page, "await api.getAssistantSettings()")["step_limit"] == 7

    # The repetition stop beside it (#1095 scope addition): a number, or never.
    repeat = "document.getElementById('assistant-repeat-stop-message')"
    assert wimi_page.eval_js("document.getElementById('assistant_repeat_stop').value") == "5"
    wimi_page.locator(css="#assistant_repeat_stop").fill("1")
    assert poll(wimi_page, f"!{repeat}.hidden && {repeat}.classList.contains('is-error')")
    assert wimi_page.eval_js("document.getElementById('assistant_repeat_stop').value") == "5"
    wimi_page.locator(css="#assistant_repeat_never").click()
    assert poll(wimi_page, f"!{repeat}.classList.contains('is-error')"
                           " && document.getElementById('assistant_repeat_stop').disabled")
    row = wimi_session.user.db.fetchone(
        "SELECT assistant_repeat_stop FROM user_preferences ORDER BY rowid LIMIT 1")
    assert row["assistant_repeat_stop"] == 0
    wimi_page.locator(css="#assistant_repeat_never").click()
    assert poll(wimi_page, "!document.getElementById('assistant_repeat_stop').disabled")
    row = wimi_session.user.db.fetchone(
        "SELECT assistant_repeat_stop FROM user_preferences ORDER BY rowid LIMIT 1")
    assert row["assistant_repeat_stop"] == 5
