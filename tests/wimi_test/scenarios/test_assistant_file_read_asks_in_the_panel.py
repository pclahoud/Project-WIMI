"""#1153 Wave 4, in the running app: the panel's model asks to add an image
file on this computer, and WIMI asks the student in the panel first (owner:
"ask each time, with a trust this directory").

Three calls from the model, answered with real presses in the panel:

1. a file in an untrusted folder: the panel shows the full path with Allow,
   *Allow, and trust this folder* and Don't; **Don't** reads nothing;
2. the same file again: **Allow, and trust this folder** reads it, adds it
   to the entry at once, and trusts the folder;
3. another file in that folder: read with no question at all.

The "model" is :class:`FakeModelServer`, an OpenAI-compatible server on
127.0.0.1 in this test process; nothing leaves the machine.
"""
from __future__ import annotations

import io
import json
import os

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

WAITING = 'li[data-confirm-kind="read_file"]:not([data-closed])'


def _png(colour) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (20, 16), colour).save(out, format="PNG")
    return out.getvalue()


@pytest.mark.slow
@pytest.mark.regression
def test_a_file_read_asks_in_the_panel_and_a_trusted_folder_does_not(
        wimi_session: WimiTestSession, wimi_page: WimiPage, tmp_path) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W4 files")
    entry = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="Q-FILE", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id]).id
    pictures = tmp_path / "pictures"
    pictures.mkdir()
    first = pictures / "heart.png"
    first.write_bytes(_png((200, 20, 20)))
    second = pictures / "lung.png"
    second.write_bytes(_png((20, 200, 20)))
    real_first = os.path.realpath(first)

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    with FakeModelServer([
        tool_call_reply("call_1", "add_image_file_to_entry",
                        {"entry_id": entry, "path": str(first)}),
        tool_call_reply("call_2", "add_image_file_to_entry",
                        {"entry_id": entry, "path": str(first)}),
        tool_call_reply("call_3", "add_image_file_to_entry",
                        {"entry_id": entry, "path": str(second)}),
        text_reply("I added both pictures."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Add my two pictures to the entry.")
                tab_click(tab, "#assistant-send")

                # 1. asked, with the full path and three answers; Don't.
                assert tab_poll(wimi_page, tab, f"!!document.querySelector('{WAITING}')"), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                ask = tab_eval(tab, f"""(() => {{
                    const li = document.querySelector('{WAITING}');
                    return {{text: li.textContent,
                             buttons: [...li.querySelectorAll('button')].map(b => b.textContent)}};
                }})()""")
                assert real_first in ask["text"], ask
                assert ask["buttons"] == ["Allow", "Allow, and trust this folder", "Don’t"], ask
                tab_click(tab, f"{WAITING} [data-testid='assistant-confirm-deny']")
                assert tab_poll(wimi_page, tab, f"!document.querySelector('{WAITING}')")

                # 2. asked again; Allow, and trust this folder.
                assert tab_poll(wimi_page, tab, f"!!document.querySelector('{WAITING}')")
                tab_click(tab, f"{WAITING} [data-testid='assistant-confirm-trust']")

                # 3. the second file is read without asking.
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('I added both pictures')", timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                asked = tab_eval(tab, "document.querySelectorAll("
                                      "'li[data-confirm-kind=\"read_file\"]').length")
                closed = tab_eval(tab, "[...document.querySelectorAll("
                                       "'li[data-confirm-kind=\"read_file\"]')]"
                                       ".map(li => li.dataset.closed)")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")

    assert asked == 2, asked
    assert closed == ["deny", "allow_trust"], closed
    rows = db.fetchall("SELECT op, status FROM assistant_proposals ORDER BY id")
    assert [(r["op"], r["status"]) for r in rows] == [
        ("media.add", "applied"), ("media.add", "applied")], [dict(r) for r in rows]
    assert len(db.get_entry_media_list(entry)) == 2
    folders = call(wimi_page, "await api.getTrustedImageFolders()")["folders"]
    assert folders == [os.path.realpath(pictures)], folders
