"""#1153 Wave 3, in the running app: the panel's model draws an SVG and
sends a PNG, each with ``add_image_to_entry``, and WIMI adds both to the
entry at once.

The whole path is real: the model's calls reach the panel's own MCP
session, ``app.image_intake`` checks the bytes, the panel's GUI-thread
media hop stores them with the window's ``MediaManager``, and the apply hop
makes the ``media.add`` change on the window's connection. Checked here:

* both changes are applied, and the entry carries both images;
* the stored SVG has had its script and ``onload`` taken out, and is
  still a drawing;
* the PNG's base64 is NOT in what the panel sends back to the model on the
  next step: the conversation keeps one line, "[image, N bytes, sha256
  ...]", in its place.

The "model" is :class:`FakeModelServer`, an OpenAI-compatible server on
127.0.0.1 in this test process; nothing leaves the machine.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path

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

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60" '
       'onload="alert(1)"><script>alert(2)</script>'
       '<rect x="10" y="10" width="100" height="40" fill="teal"/></svg>')


def _png() -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (32, 24), (10, 120, 200)).save(out, format="PNG")
    return out.getvalue()


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_adds_a_drawn_svg_and_a_sent_png_to_an_entry(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W3 images")
    entry = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="Q-SVG", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id]).id
    png = _png()
    png_b64 = base64.b64encode(png).decode("ascii")

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    with FakeModelServer([
        tool_call_reply("call_svg", "add_image_to_entry",
                        {"entry_id": entry, "svg": SVG, "filename": "axis.svg"}),
        tool_call_reply("call_png", "add_image_to_entry",
                        {"entry_id": entry, "data_base64": png_b64, "filename": "ecg.png"}),
        text_reply("I added the drawing and the tracing."),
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
                tab.Input.insertText(text="Draw the axis and add my tracing.")
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('I added the drawing')", timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        requests = list(model.requests)

    rows = db.fetchall("SELECT op, status, result_json FROM assistant_proposals ORDER BY id")
    assert [(r["op"], r["status"]) for r in rows] == [
        ("media.add", "applied"), ("media.add", "applied")], [dict(r) for r in rows]
    media = db.get_entry_media_list(entry)
    assert sorted(m.mime_type for m in media) == ["image/png", "image/svg+xml"], media

    folder = (Path(wimi_session.config.app_data_dir).resolve() / "media"
              / f"user_{db.user_id}_{db.username}")
    svg_row = next(m for m in media if m.mime_type == "image/svg+xml")
    stored = (folder / f"{svg_row.file_uuid}.svg").read_text(encoding="utf-8")
    assert "script" not in stored and "onload" not in stored, stored
    assert "<rect" in stored
    png_row = next(m for m in media if m.mime_type == "image/png")
    assert (folder / f"{png_row.file_uuid}.png").read_bytes() == png

    # The step after the PNG went in: its bytes are gone from the wire.
    assert len(requests) == 3, len(requests)
    last = json.dumps(requests[2]["body"])
    assert png_b64[:60] not in last
    line = f"[image, {len(png)} bytes, sha256 {hashlib.sha256(png).hexdigest()[:12]}]"
    assert line in last, last[:2000]
