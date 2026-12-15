"""#1153 Wave 5, in the running app: the panel's model lists the images on
the question bank page and copies one onto the entry open in the form, and
the form shows it at once, labelled as copied from the question bank.

The whole path is real: the bank is a page on 127.0.0.1 that sends its
image only to its own session cookie, open in WIMI's question bank pane;
the model's calls reach the panel's own MCP session; the pane fetches the
image in the page with that session (``BrowserPaneController.
fetch_page_image``); ``app.image_intake`` checks it; the panel's hops store
it and make the ``media.add`` change on the window's connection; and the
open entry form redraws its images from the ``applied`` event (#1153
Wave 2). Checked here:

* the panel draws the list as a row ("List images", host only, "1 image")
  and the copy as its line, "WIMI copied an image from 127.0.0.1 to an
  entry", then the change's own line; no address with its query string;
* the entry carries the bank's own bytes, so the pane's session was used;
* the form's grid shows the image with the *Entered by the AI assistant*
  bubble and, after it, *Copied from the question bank by the assistant.
  Check it.* (owner, #1153 comment 15782).

The "model" is :class:`FakeModelServer`, an OpenAI-compatible server on
127.0.0.1 in this test process; nothing leaves the machine.
"""
from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.assistant_image_seed import mark_key
from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes, watch_dialogs
from _helpers.w114_form_ready import poll, wait_for_form_ready

COPIED = "Copied from the question bank by the assistant. Check it."


def _png() -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (40, 30), (180, 20, 60)).save(out, format="PNG")
    return out.getvalue()


class Bank:
    """A question bank page whose image needs the page's session cookie."""

    def __init__(self, image: bytes):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                path = self.path.split("?")[0]
                if path == "/question":
                    body = (b"<!doctype html><title>Question 12</title>"
                            b"<p>Which lead shows the change?</p>"
                            b"<img alt=\"ECG tracing\" src=\"/ecg.png?token=SECRET\""
                            b" width=\"40\" height=\"30\">")
                    self._send(body, "text/html", [("Set-Cookie", "qb=open; Path=/")])
                elif path == "/ecg.png" and "qb=open" in (self.headers.get("Cookie") or ""):
                    self._send(outer.image, "image/png")
                else:
                    self.send_response(403)
                    self.end_headers()

            def _send(self, body, ctype, extra=()):
                self.send_response(200)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.image = image
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/question"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


BUBBLE_JS = """(() => {
    const thumbs = document.querySelectorAll('.media-thumbnail[data-mapping-id]');
    if (thumbs.length !== 1) return {thumbs: thumbs.length};
    const thumb = thumbs[0];
    const img = thumb.querySelector('.thumbnail-image-container img');
    const bubble = thumb.querySelector('.assistant-mark');
    return {
        thumbs: 1,
        mapping: Number(thumb.dataset.mappingId),
        decoded: !!(img && img.complete && img.naturalWidth > 0),
        text: bubble ? bubble.querySelector('.assistant-mark-text').textContent : null,
        note: bubble && bubble.querySelector('.assistant-mark-note')
            ? bubble.querySelector('.assistant-mark-note').textContent : null,
    };
})()"""


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_copies_a_bank_image_onto_the_open_entry(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W5 bank image")
    entry = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="Q-12", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id]).id
    image = _png()
    bank = Bank(image)
    try:
        wimi_page.goto("dashboard")
        assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
        enable_writes(wimi_page)
        call(wimi_page, "await api.updateUserPreferences({bank_page_read_enabled: true,"
                        " browser_control_enabled: true})")
        call(wimi_page, f"await api.openBrowserPane({json.dumps(bank.url)})")
        for _ in range(100):
            if str((call(wimi_page, "await api.getBrowserPaneStatus()") or {})
                   .get("url", "")) == bank.url:
                break
            wimi_page.wait_for_timeout(200)
        status = call(wimi_page, "await api.getBrowserPaneStatus()") or {}
        assert status.get("url") == bank.url, status
        wimi_page.wait_for_timeout(500)  # the page's image loads

        wimi_page.goto("entry-form", query={"session_id": seeded["session"].id,
                                            "entry": entry})
        wait_for_form_ready(wimi_page)
        assert poll(wimi_page, "typeof EntryState.mediaUpload === 'object'"
                               " && EntryState.mediaUpload !== null")
        dialogs = watch_dialogs(wimi_page, wimi_session)

        with FakeModelServer([
            tool_call_reply("call_list", "bank_list_images", {}),
            tool_call_reply("call_copy", "add_bank_image_to_entry",
                            {"ref": "i1-1", "entry_id": entry}),
            text_reply("I copied the tracing onto your entry."),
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
                                    ".hasAttribute('inert')"
                                    " && document.getElementById('assistant-problem').hidden")
                    tab_click(tab, "#assistant-message")
                    tab.Input.insertText(text="Put the ECG from this question on my entry.")
                    tab_click(tab, "#assistant-send")
                    transcript = ("document.getElementById('assistant-transcript')"
                                  ".textContent")
                    assert tab_poll(wimi_page, tab, f"{transcript}.includes('I copied the "
                                    "tracing')", timeout_ms=60000), tab_eval(tab, transcript)
                    shown = tab_eval(tab, transcript)
            finally:
                call(wimi_page, "await api.closeAssistantPanel()")

        assert "List images" in shown and "1 image" in shown, shown
        assert "WIMI copied an image from 127.0.0.1 to an entry" in shown, shown
        assert "Made a change" in shown, shown
        assert "SECRET" not in shown and "/question" not in shown, shown

        rows = db.fetchall("SELECT op, status FROM assistant_proposals ORDER BY id")
        assert [(r["op"], r["status"]) for r in rows] == [("media.add", "applied")], \
            [dict(r) for r in rows]
        media = db.get_entry_media_list(entry)
        assert [m.mime_type for m in media] == ["image/png"], media
        folder = (Path(wimi_session.config.app_data_dir).resolve() / "media"
                  / f"user_{db.user_id}_{db.username}")
        assert (folder / f"{media[0].file_uuid}.png").read_bytes() == image

        assert poll(wimi_page, f"(() => {{ const s = {BUBBLE_JS};"
                               " return !!(s.thumbs === 1 && s.decoded && s.note); })()",
                    timeout_ms=20000), wimi_page.eval_js(BUBBLE_JS)
        state = wimi_page.eval_js(BUBBLE_JS)
        assert state["text"] == "Entered by the AI assistant", state
        assert state["note"] == COPIED, state
        assert wimi_page.eval_js(
            f"!!document.querySelector('{mark_key(state['mapping'])}')") is True
        assert dialogs == []
    finally:
        wimi_page.eval_js("(typeof EntryState === 'object') && (EntryState.isDirty = false);"
                          " (typeof stopAutoSave === 'function') && stopAutoSave(); true")
        bank.close()
