"""#1203 Wave 2: the assistant's two Anki switches in Settings, WIMI.

Owner, Q8 on #1203 ("Option A and C", confirmed as "No existing switch"):
reading the student's Anki and changing it are two device-local switches,
off until the student turns them on, and the change switch needs the read
switch (a change starts with a read), so it is drawn disabled while reading
is off. "Let assistants make changes" does not cover Anki, and its help
says so.

Hit-tested clicks, then the window's own ``device_settings`` row.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.w114_form_ready import poll

READ = "document.getElementById('assistant_anki_read')"
CHANGE = "document.getElementById('assistant_anki_change')"


def _stored(wimi_session) -> tuple:
    row = wimi_session.user.db.fetchone(
        "SELECT MAX(assistant_anki_read_enabled) AS r, "
        "MAX(assistant_anki_change_enabled) AS c FROM device_settings")
    return (bool(row and row["r"]), bool(row and row["c"]))


@pytest.mark.slow
@pytest.mark.regression
def test_the_anki_switches_save_and_change_waits_for_read(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("settings")
    assert poll(wimi_page, "!document.querySelector('[data-page-gated][inert]')"
                f" && {READ} !== null")
    wimi_page.locator(css='[data-testid="settings-nav-assistant"]').click()
    assert poll(wimi_page, f"{READ}.getBoundingClientRect().width > 0")
    assert poll(wimi_page, f"!{READ}.checked && !{CHANGE}.checked && {CHANGE}.disabled"), (
        "both off, and change disabled, until the student turns reading on")
    assert _stored(wimi_session) == (False, False)

    # The existing change switch says it does not cover Anki.
    assert wimi_page.eval_js(
        "document.getElementById('mcp_write_enabled_help').textContent"
        ".includes('does not cover your Anki cards')") is True

    wimi_page.locator(css='[data-testid="assistant-anki-read"]').click()
    assert poll(wimi_page, f"{READ}.checked && !{CHANGE}.disabled")
    assert poll(wimi_page, "document.getElementById('assistant-anki-read-message')"
                ".textContent.includes('can read your Anki cards')")
    assert _stored(wimi_session) == (True, False)

    wimi_page.locator(css='[data-testid="assistant-anki-change"]').click()
    assert poll(wimi_page, f"{CHANGE}.checked")
    assert poll(wimi_page, "document.getElementById('assistant-anki-change-message')"
                ".textContent.includes('can change your Anki cards')")
    assert _stored(wimi_session) == (True, True)

    # Reading off: the change switch is drawn disabled again (its own value kept).
    wimi_page.locator(css='[data-testid="assistant-anki-read"]').click()
    assert poll(wimi_page, f"!{READ}.checked && {CHANGE}.disabled")
    assert _stored(wimi_session) == (False, True)

    # The switches are this page's own; nothing else turned on with them.
    row = wimi_session.user.db.fetchone(
        "SELECT MAX(mcp_write_enabled) AS w, MAX(anki_integration_enabled) AS a "
        "FROM device_settings")
    assert not row["w"] and not row["a"]
