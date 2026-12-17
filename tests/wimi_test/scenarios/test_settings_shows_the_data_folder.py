"""#1259 Wave 0: Settings, Data & Backup says where the data is."""
from __future__ import annotations

from pathlib import Path

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_names_the_folder_in_use(wimi_session: WimiTestSession,
                                           wimi_page: WimiPage) -> None:
    wimi_page.goto("settings")
    read = """(() => {
        const s = document.getElementById('data-folder-section');
        return {hidden: s.hidden,
                path: document.getElementById('data-folder-path').textContent,
                moved: document.getElementById('data-folder-moved').hidden,
                open: document.getElementById('data-folder-open').textContent};
    })()"""
    state = {}
    for _ in range(100):
        state = wimi_page.eval_js(read)
        if not state["hidden"]:
            break
        wimi_page.wait_for_timeout(100)
    assert not state["hidden"], "the section never appeared"
    in_use = Path(wimi_session.config.app_data_dir).resolve()
    assert Path(state["path"]).resolve() == in_use
    assert state["moved"], "nothing moved here, so nothing may be claimed"
    assert state["open"] == "Open folder"
