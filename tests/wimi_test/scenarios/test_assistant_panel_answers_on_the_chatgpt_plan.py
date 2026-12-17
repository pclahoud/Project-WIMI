"""#1193 Wave 4, in the running app: the panel answers on the student's
ChatGPT plan. The engine reaches WIMI's tools over the panel-scoped HTTP
endpoint, calls the real ``propose_note``, and the change is made and shown
as the panel's.

The app-server is test mode's scripted stand-in for Codex
(``setCodexEngineForTest``): no ``codex`` program runs and nothing leaves the
computer. Everything else is real: the panel's page, its bridge, the jobs
thread, the ChatGPT engine's own code, the endpoint with its bearer, the
server with the turn policy in it, and its hops. The message is typed with
real input and sent with a hit-tested click (#114).
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

NOTE = "<p>Afterload is the pressure the ventricle pushes against.</p>"


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_answers_on_the_chatgpt_plan(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    script = [[{"text": "Adding the note. ",
                "tools": [["propose_note", {"content_html": NOTE}]]},
               {"text": "I added a note on the ChatGPT engine; you can undo it."}]]
    call(wimi_page, "await api._callBridge('setCodexEngineForTest', "
         + json.dumps(json.dumps({"script": script})) + ")")
    call(wimi_page, "await api.chooseAssistantPlan('chatgpt_plan', '')")
    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')"
                            " && document.getElementById('assistant-problem').hidden"), (
                tab_eval(tab, "document.getElementById('assistant-problem').textContent"))
            tab_click(tab, "#assistant-message")
            tab.Input.insertText(text="Make a note that afterload is the pressure it pushes against.")
            tab_click(tab, "#assistant-send")
            assert tab_poll(wimi_page, tab,
                            "document.getElementById('assistant-transcript').textContent"
                            ".includes('on the ChatGPT engine')", timeout_ms=40000), (
                tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
            transcript = tab_eval(tab, "document.getElementById('assistant-transcript').textContent")
            assert "Made a change" in transcript, transcript
            # #1265: the mark's own words, as on the Claude plan and the bubble.
            assert "marked as entered by the AI assistant" in transcript, transcript
            assert "entered by WIMI" not in transcript, transcript
            assert "Make a note that afterload" in transcript
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")

    rows = wimi_session.user.db.fetchall(
        "SELECT b.origin_kind, p.op, p.status FROM assistant_proposals p"
        " JOIN assistant_batches b ON b.id = p.batch_id")
    assert [(r["origin_kind"], r["op"], r["status"]) for r in rows] == [
        ("panel", "note.create", "applied")], rows
    note = wimi_session.user.db.fetchone("SELECT content_html FROM entry_notes")
    assert note is not None and note["content_html"] == NOTE, note
