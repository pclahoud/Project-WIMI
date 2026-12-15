"""#984 Wave 6 exit criterion, in the running app: the student sets up a
model on this computer, asks in the panel, the model calls a real
``propose_note``, and the change appears in the review list labelled as
the panel's.

Moved by #1117 Wave 2: the note is now MADE at once, on the GUI thread, so
its row is ``applied``, the note exists, and the panel's row says it made a
change. Until then the note waited ``pending`` for the student's Accept.

The "model" is :class:`FakeModelServer`, an OpenAI-compatible server on
127.0.0.1 in this test process: no request leaves the machine and no real
provider is involved. The panel's text is typed with real input
(``Input.insertText``) and sent with a hit-tested click (#114).
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

NOTE = "<p>Preload is the stretch on the ventricle before it contracts.</p>"


@pytest.mark.slow
@pytest.mark.regression
def test_a_question_in_the_panel_files_a_proposal_into_the_review_list(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    with FakeModelServer([
        tool_call_reply("call_1", "propose_note", {"content_html": NOTE}),
        text_reply("I added a note; you can undo it."),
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
                tab.Input.insertText(text="Make a note that preload is the stretch before it contracts.")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('I added a note')", timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
                transcript = tab_eval(tab, "document.getElementById('assistant-transcript').textContent")
                assert "Made a change" in transcript
                assert "Make a note that preload" in transcript
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        assert len(model.requests) == 2
        assert model.requests[0]["path"] == "/v1/chat/completions"
        assert any(t["function"]["name"] == "propose_note"
                   for t in model.requests[0]["body"]["tools"])

    rows = wimi_session.user.db.fetchall(
        "SELECT b.origin_kind, b.origin_client, p.op, p.status FROM assistant_proposals p"
        " JOIN assistant_batches b ON b.id = p.batch_id")
    assert [(r["origin_kind"], r["op"], r["status"]) for r in rows] == [
        ("panel", "note.create", "applied")], rows
    assert rows[0]["origin_client"].startswith("WIMI assistant panel")
    note = wimi_session.user.db.fetchone("SELECT content_html FROM entry_notes")
    assert note is not None and note["content_html"] == NOTE, note

    wimi_page.goto("assistant-proposals")
    assert poll(wimi_page, "document.body.innerText.includes('From the assistant panel')",
                timeout_ms=20000), "the review list does not show the panel's batch"
