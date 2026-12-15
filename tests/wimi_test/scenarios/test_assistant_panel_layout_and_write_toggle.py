"""#1077 change 1: the assistant panel at the reference viewport, and the
"Proposing is off" notice carrying its own switch.

Owner, 2026-11-21, after using the panel natively on Windows machine B
(1130x689, DPR 2): "tighten the layout, and make the proposing is off
notice have the toggle so I can just turn it on from the chat and then the
notice disappears."

``test_the_panel_leaves_room_for_the_conversation`` resizes WIMI's real
window to 1130x689 (``resizeWindowForTest``), opens the panel with a model
on this computer (a :class:`FakeModelServer`), proposing off, and one
exchange in the transcript, and measures what the chrome takes from the
conversation. Offscreen never clamps the window and runs at DPR 1, so the
CSS-pixel figures are what machine B lays out at DPR 2 (#752).

Measured on Linux offscreen, 449x615 CSS px inside the panel, before and
after #1077's tightening (same scenario, same exchange):

    =====================  ======  =====
    px                     before  after
    =====================  ======  =====
    header                     64     36
    transcript (the room)     188    324
    one assistant message     152     89
    message box               100     52
    title / message font    20/16  16/14
    =====================  ======  =====

#1180 (2026-12-03): the transcript fell to 288 px once #1102 Wave 3 drew
"Run over a session..." on a line of its own (24 px plus the page's 8 px
gap), and to 198 px on a checkout with ``vendor/whisper``, where the
microphone wrapped Send onto a second row (+38 px) and, with no microphone,
its status line added 56 px. The run link moved to the form's last line and
the bar keeps one line; the transcript is 320 px without the engine. And
the owner's answer on #1180 (2026-12-04, "Show it on press"): the panel
says "No microphone found" only once the button is pressed
(test_assistant_panel_dictation.py), so a machine with the engine and no
microphone lays out as one with a microphone. The bound below holds in
every one of those states, with no condition.

The bounds below hold the after figures with a margin, so a change that
gives the room back to chrome fails here. Stop was also drawn while
nothing ran (``.btn``'s ``display`` beat ``[hidden]``); it is asserted gone.

#1266 (owner 2026-12-14, "fix the panel layout before the release"): the
test failed natively on machine B (273 of 639) and the MacBook (253 of
619), and the MacBook's release build drew the model line about 25 px wide,
a word a line. Both machines have the speech engine and no speech model,
so the microphone offered "Download and speak" and "Download only", and
#1180's basis-0 model line had no floor: at 449 px Send wrapped under the
controls (the bar 67 px), and in the wider 509 and 557 px panels everything
fitted on one row and left the model line 36 and 9 px wide (the bar 147 and
450 px, the conversation 200 and 92 px). Linux offscreen passed because a
checkout without ``vendor/whisper`` draws no microphone. So the test now
supplies the speech slots, with and without the model, and measures at
1130x689, 1280x720 and 1400x900 in both states. The model line has a row
of its own, the bar's controls fit one row, the proposing notice's switch
follows its sentence, and on a panel under 700 px tall the review line
keeps only its links.

``test_the_notice_turns_proposing_on`` presses the notice's checkbox with a
hit-tested click: the notice must go, and the window's own
``device_settings`` row must say proposing is on.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
)
from _helpers.w114_form_ready import poll

READY = ("!document.querySelector('.assistant-page').hasAttribute('inert')"
         " && document.getElementById('assistant-problem').hidden")

MEASURE = """(() => {
    const h = (sel) => {
        const el = document.querySelector(sel);
        return el && el.getClientRects().length ? Math.round(el.getBoundingClientRect().height) : 0;
    };
    const w = (sel) => {
        const el = document.querySelector(sel);
        return el ? Math.round(el.getBoundingClientRect().width) : 0;
    };
    const item = document.querySelector('.assistant-item--assistant');
    return {
        viewport: [window.innerWidth, window.innerHeight],
        header: h('.assistant-header'),
        notice: h('#assistant-writes-off'),
        review: h('.assistant-review'),
        form: h('#assistant-form'),
        textarea: h('#assistant-message'),
        transcript: h('#assistant-transcript'),
        actions: h('.assistant-form-actions'),
        run_strip: h('#assistant-run'),
        // #1180: what the microphone adds depends on the machine (is the
        // speech engine vendored, is there a microphone), so it is printed.
        dictation_state: window.AssistantPanel && window.AssistantPanel.dictation()
            ? window.AssistantPanel.dictation().getState() : null,
        dictation_status: h('#assistant-dictation-status'),
        title_px: parseFloat(getComputedStyle(document.querySelector('.assistant-title')).fontSize),
        message_px: item ? parseFloat(getComputedStyle(item.querySelector('.assistant-text')).fontSize) : 0,
        message_item: item ? Math.round(item.getBoundingClientRect().height) : 0,
        page_width: w('.assistant-page'),
        stop_drawn: document.getElementById('assistant-stop').getClientRects().length > 0,
    };
})()"""


def _configure(wimi_page: WimiPage, model: FakeModelServer) -> None:
    saved = call(wimi_page, "await api.saveAssistantSettings("
                 + json.dumps({"provider": "local", "model": "fake-model",
                               "endpoint": model.endpoint}) + ")")
    assert saved["provider"] == "local", saved


def _send(wimi_page, tab, text: str) -> None:
    tab_click(tab, "#assistant-message")
    tab.Input.insertText(text=text)
    tab_click(tab, "#assistant-send")


# #1266: the speech slots on the panel's own channel object, answering as a
# machine with the speech engine and (``window.__modelReady``) with or
# without the speech model, as test_assistant_panel_dictation.py supplies
# them. With no model the bar shows its widest controls ("Download and
# speak", "Download only") and the line under it says what the download
# costs; that is the state machine B and the MacBook measured, and a fresh
# Linux checkout, which has no engine and so no microphone, never reaches it
# unless it is supplied.
SPEECH = r"""(async () => {
  const a = await window.assistantChannel;
  const ready = !!window.__modelReady;
  a.getSttStatus = () => Promise.resolve(JSON.stringify({success: true, data: {
      engine_ready: true, model_ready: ready, model_size: 'base.en',
      engine: {ready: true, error: null},
      model: {ready: ready, error: ready ? null : {kind: 'model_missing'}},
      mic: {permission: 'granted', ready: true, error: null, devices: [{id: 's'}]},
      priming_enabled: false, show_first_use_notice: false, recording: false,
      microphone: null}}));
  await window.AssistantPanel.dictation().refresh(true);
  return window.AssistantPanel.dictation().getState();
})()"""

# Where the bar's pieces sit (#1266): the model line keeps a usable width,
# and the switch, the microphone and Send share one row.
BAR = """(() => {
    const box = (id) => document.getElementById(id).getBoundingClientRect();
    const model = box('assistant-model'), send = box('assistant-send');
    const sw = box('assistant-browser-toggle');
    const mic = document.querySelector('[data-testid="dictation-assistant_message-button"]');
    const m = mic ? mic.getBoundingClientRect() : null;
    const row = (r) => Math.abs((r.top + r.bottom) - (send.top + send.bottom)) < 24;
    return {model_width: Math.round(model.width), model_height: Math.round(model.height),
            switch_on_send_row: row(sw), mic_on_send_row: m ? row(m) : null};
})()"""

# 1130x689 is machine B's clamped window and the project's reference
# viewport; 1280x720 is a 1920x1080 panel at 150%; 1400x900 is the size the
# window asks for, which offscreen grants.
WINDOWS = [(1130, 689), (1280, 720), (1400, 900)]


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_leaves_room_for_the_conversation(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    call(wimi_page, "await api.updateUserPreferences({mcp_write_enabled: false})")
    reply = "Preload is the stretch on the ventricle before it contracts. " * 3
    with FakeModelServer([text_reply(reply)]) as model:
        _configure(wimi_page, model)
        try:
            assert call(wimi_page, "await api.resizeWindowForTest(1130, 689)")["window_width"] == 1130
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                _send(wimi_page, tab, "What is preload?")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('before it contracts')", timeout_ms=40000)
                assert tab_poll(wimi_page, tab,
                                "!document.getElementById('assistant-send').disabled")
                failures = []
                for model_ready in (False, True):
                    tab_eval(tab, f"window.__modelReady = {'true' if model_ready else 'false'}; 1")
                    state = tab_eval(tab, SPEECH)
                    assert state == ("ready" if model_ready else "no_model"), state
                    for width, height in WINDOWS:
                        call(wimi_page, f"await api.resizeWindowForTest({width}, {height})")
                        wimi_page.wait_for_timeout(400)
                        m = tab_eval(tab, MEASURE)
                        bar = tab_eval(tab, BAR)
                        print(f"assistant panel layout at {width}x{height}, {state}: {m} {bar}")
                        checks = {
                            "the panel, not the window": m["viewport"][0] < 600,
                            "header <= 44": m["header"] <= 44,
                            "transcript >= half the panel":
                                m["transcript"] >= 0.5 * m["viewport"][1],
                            # The model line on a row of its own above one row of
                            # controls (#1266); #1180's one-line bar was 40.
                            "bar <= 60": m["actions"] <= 60,
                            "run strip takes nothing": m["run_strip"] == 0,
                            "textarea <= 60": m["textarea"] <= 60,
                            "message and title sizes":
                                m["message_px"] < 16 and m["title_px"] <= 16,
                            "Stop not drawn": m["stop_drawn"] is False,
                            # The MacBook's release build: about 25 px, a word a line.
                            "model line >= 200 px wide": bar["model_width"] >= 200,
                            "model line is one line": bar["model_height"] <= 20,
                            "switch on Send's row": bar["switch_on_send_row"] is True,
                            "microphone on Send's row": bar["mic_on_send_row"] is True,
                        }
                        failures += [f"{width}x{height} {state}: {name}: {m} {bar}"
                                     for name, ok in checks.items() if not ok]
                assert not failures, "\n".join(failures)
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
            call(wimi_page, "await api.resizeWindowForTest(1400, 900)")


@pytest.mark.slow
@pytest.mark.regression
def test_the_notice_turns_proposing_on(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    call(wimi_page, "await api.updateUserPreferences({mcp_write_enabled: false})")
    with FakeModelServer([]) as model:
        _configure(wimi_page, model)
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab, READY)
                assert tab_poll(wimi_page, tab,
                                "!document.getElementById('assistant-writes-off').hidden"), (
                    "with proposing off the notice is shown")
                assert tab_eval(tab, "document.getElementById('assistant-write-toggle').checked") is False
                tab_click(tab, "#assistant-write-toggle")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-writes-off').hidden"), (
                    "the notice did not go once proposing was turned on")
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
    prefs = call(wimi_page, "await api.getUserPreferences()")
    assert prefs["mcp_write_enabled"] is True, prefs
    device_id = wimi_session.user.db.fetchone(
        "SELECT device_id FROM device_settings WHERE mcp_write_enabled = 1")
    assert device_id is not None, "no device_settings row says proposing is on"
