"""#1203 Wave 4, in the running app: the panel's model adds a note to the
student's Anki in their own words, then draws an SVG into it.

The whole path is real except the two outside programs: the model's calls
reach the panel's own MCP session; ``anki_add_notes`` checks the card text
against what the student typed (owner's Q17); ``anki_add_image_to_note``
runs the drawing through ``app.image_intake``, keeps WIMI's copy through the
panel's media hop, and the window's own Anki worker stores it in Anki's
media folder under its checksum name and puts it into the field. Checked:

* both changes are applied, the note carries the student's words and the
  image, and is tagged ``WIMI::assistant``;
* the stored SVG lost its script, and it was sent as bytes, never a URL or a
  path;
* WIMI's own copy of the image is released once Anki holds it.

The "model" is :class:`FakeModelServer` and "Anki" is
``tests/_fake_ankiconnect.py``, both on 127.0.0.1 in this test process;
nothing leaves the machine and no real Anki is contacted.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.anki_entry import set_prefs
from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.w114_form_ready import poll
from tests._fake_ankiconnect import FakeAnkiConnect

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="60" height="40" '
       'onload="alert(1)"><script>alert(2)</script>'
       '<rect x="5" y="5" width="50" height="30" fill="teal"/></svg>')

SAID = "Make me a card: Preload rises with more venous return. Then draw it."


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_adds_an_anki_note_in_the_students_words_with_a_drawing(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    with FakeAnkiConnect() as anki:
        anki.add_deck('Cardiology')
        new_note = anki._next + 1   # the id the fake gives the next note
        wimi_page.goto("dashboard")
        assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
        set_prefs(wimi_page, ankiconnect_port=anki.port)
        call(wimi_page, "await api.setAssistantAnkiReadEnabled(true)")
        call(wimi_page, "await api.setAssistantAnkiChangeEnabled(true)")
        with FakeModelServer([
            tool_call_reply("call_add", "anki_add_notes", {"notes": [{
                "deck": "Cardiology", "model": "Basic",
                "fields": {"Front": "Preload rises", "Back": "with more venous return"}}]}),
            tool_call_reply("call_img", "anki_add_image_to_note", {
                "note_id": new_note, "field": "Back", "svg": SVG, "alt": "Preload"}),
            text_reply("I added the card and the drawing."),
        ]) as model:
            saved = call(wimi_page, "await api.saveAssistantSettings("
                         + json.dumps({"provider": "local", "model": "fake-model",
                                       "endpoint": model.endpoint}) + ")")
            assert saved["provider"] == "local", saved
            try:
                assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
                with panel_tab(wimi_session) as tab:
                    assert tab_poll(wimi_page, tab,
                                    "!document.querySelector('.assistant-page')"
                                    ".hasAttribute('inert') && "
                                    "document.getElementById('assistant-problem').hidden")
                    tab_click(tab, "#assistant-message")
                    tab.Input.insertText(text=SAID)
                    tab_click(tab, "#assistant-send")
                    assert tab_poll(wimi_page, tab,
                                    "document.getElementById('assistant-transcript')"
                                    ".textContent.includes('I added the card')",
                                    timeout_ms=40000), tab_eval(
                        tab, "document.getElementById('assistant-transcript').textContent")
            finally:
                call(wimi_page, "await api.closeAssistantPanel()")

        rows = [dict(r) for r in db.fetchall(
            "SELECT op, status, error, payload_json FROM assistant_proposals ORDER BY id")]
        assert [(r["op"], r["status"]) for r in rows] == [
            ("anki.add_notes", "applied"), ("anki.add_image_to_note", "applied")], rows

        note = anki.notes[new_note]
        assert note["fields"]["Front"]["value"] == "Preload rises"
        back = note["fields"]["Back"]["value"]
        name = json.loads(rows[1]["payload_json"])["filename"]
        assert back == f'with more venous return<img src="{name}" alt="Preload">', back
        assert "WIMI::assistant" in note["tags"]
        stored = anki.media[name].decode("utf-8")
        assert "script" not in stored and "onload" not in stored and "<rect" in stored
        sent = [r for r in anki.requests if r.get("action") == "storeMediaFile"]
        assert len(sent) == 1 and "url" not in sent[0]["params"] \
            and "path" not in sent[0]["params"]

        file_uuid = json.loads(rows[1]["payload_json"])["file_uuid"]
        folder = (Path(wimi_session.config.app_data_dir).resolve() / "media"
                  / f"user_{db.user_id}_{db.username}")
        assert not list(folder.glob(f"{file_uuid}*")), "WIMI kept its copy"
