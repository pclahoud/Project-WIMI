"""#1193 Wave 3, in the running app: the panel answers on the student's
Claude plan, the engine calls WIMI's real ``propose_note`` through the
panel's own server, and the change is made and shown as the panel's.

The engine is test mode's scripted stand-in for the Claude Agent SDK
(``setClaudeEngineForTest``): no ``claude`` program runs and nothing leaves
the computer. Everything else is real: the panel's page, its bridge, the
jobs thread, the Claude engine's own code, the server and its hops. The
message is typed with real input and sent with a hit-tested click (#114).
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

NOTE = "<p>Preload is the stretch on the ventricle before it contracts.</p>"


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_answers_on_the_claude_plan(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    script = [[{"text": "Adding the note. ",
                "tools": [["propose_note", {"content_html": NOTE}]]},
               {"text": "I added a note on the plan engine; you can undo it."}]]
    call(wimi_page, "await api._callBridge('setClaudeEngineForTest', "
         + json.dumps(json.dumps({"script": script})) + ")")
    call(wimi_page, "await api.chooseAssistantPlan('claude_plan', '')")
    try:
        assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab,
                            "!document.querySelector('.assistant-page').hasAttribute('inert')"
                            " && document.getElementById('assistant-problem').hidden"), (
                tab_eval(tab, "document.getElementById('assistant-problem').textContent"))
            tab_click(tab, "#assistant-message")
            tab.Input.insertText(text="Make a note that preload is the stretch before it contracts.")
            tab_click(tab, "#assistant-send")
            assert tab_poll(wimi_page, tab,
                            "document.getElementById('assistant-transcript').textContent"
                            ".includes('on the plan engine')", timeout_ms=40000), (
                tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
            transcript = tab_eval(tab, "document.getElementById('assistant-transcript').textContent")
            assert "Made a change" in transcript, transcript
            assert "Make a note that preload" in transcript
            assert "mcp__wimi__" not in transcript
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")

    rows = wimi_session.user.db.fetchall(
        "SELECT b.origin_kind, p.op, p.status FROM assistant_proposals p"
        " JOIN assistant_batches b ON b.id = p.batch_id")
    assert [(r["origin_kind"], r["op"], r["status"]) for r in rows] == [
        ("panel", "note.create", "applied")], rows
    note = wimi_session.user.db.fetchone("SELECT content_html FROM entry_notes")
    assert note is not None and note["content_html"] == NOTE, note
