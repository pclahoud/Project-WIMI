"""#1153 Wave 4: Settings -> Assistant lists the folders an assistant may
read image files from without asking, and Remove takes one off.

Trust is given only at the moment WIMI asks (the panel's or the bar's
*Allow, and trust this folder*), so the page has no Add. The list is
``device_settings.assistant_image_folders`` (m061) on this computer's row;
this scenario writes two folders there directly, as a trust would, then
removes one with a real press. The ask itself is
``test_assistant_file_read_asks_in_the_panel.py``.
"""
from __future__ import annotations

import json
import os

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

ROWS = "[...document.querySelectorAll('[data-testid=\"assistant-image-folder\"]')]"


@pytest.mark.slow
@pytest.mark.regression
def test_settings_lists_the_trusted_folders_and_removes_one(
        wimi_session: WimiTestSession, wimi_page: WimiPage, tmp_path) -> None:
    keep = tmp_path / "keep"
    drop = tmp_path / "drop <b>me"
    keep.mkdir()
    drop.mkdir()
    folders = [os.path.realpath(keep), os.path.realpath(drop)]

    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistant === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    enable_writes(wimi_page)  # makes this computer's device row
    db = wimi_session.user.db
    with db.transaction():
        db.execute("UPDATE device_settings SET assistant_image_folders = ?"
                   " WHERE mcp_write_enabled = 1", (json.dumps(folders),))
    assert call(wimi_page, "await api.getTrustedImageFolders()")["folders"] == folders

    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistant.refreshImageFolders()")
    assert poll(wimi_page, f"{ROWS}.length === 2")
    shown = wimi_page.eval_js(f"{ROWS}.map(li => li.querySelector('code').textContent)")
    assert shown == folders, shown
    assert wimi_page.eval_js(
        "document.querySelectorAll('#assistant-image-folders b').length") == 0, (
        "a folder's name is text, never markup")
    assert wimi_page.eval_js(
        "!!document.querySelector('#assistant-image-folders-group').getClientRects().length")

    wimi_page.locator(css="[data-testid='assistant-image-folder']:nth-child(2) "
                          "[data-testid='assistant-image-folder-remove']").click()
    assert poll(wimi_page, f"{ROWS}.length === 1")
    message = wimi_page.eval_js(
        "document.getElementById('assistant-image-folders-message').textContent")
    assert "asks again" in message, message
    assert call(wimi_page, "await api.getTrustedImageFolders()")["folders"] == [folders[0]]

    wimi_page.locator(css="[data-testid='assistant-image-folder-remove']").click()
    assert poll(wimi_page, "!!document.querySelector("
                           "'[data-testid=\"assistant-image-folders-empty\"]')")
    assert call(wimi_page, "await api.getTrustedImageFolders()")["folders"] == []
