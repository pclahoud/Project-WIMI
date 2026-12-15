"""#1092 in the running panel: the microphone in the WIMI panel's message bar.

Owner, 2026-11-22: "Put it in the box", "One at a time, say why", "Offer
the download there".

What is real and what is supplied
---------------------------------
``test_the_panel_asks_the_real_bridge`` touches nothing: the panel's page
calls ``getSttStatus`` on its own channel object, which delegates to the main
bridge's ``SttBridgeMixin``, and the page draws whatever that says. On a
checkout with no whisper binary (Linux, fresh) that is *no engine*, and the
panel then shows no microphone at all; on a machine with the engine the
button is drawn. Either is the real answer arriving through the delegation;
"Speech is unavailable on this page" would mean the call itself failed.

The other tests supply the speech slots on the page's channel object (as
``test_assistant_panel_takes_a_sent_selection`` supplies ``takeQuote``),
because a scenario has no microphone and no model. Everything above them is
the shipped code: ``api/stt.js`` over the panel's ``_callBridge``,
``dictation.js`` and its textarea adapter, and ``assistant.js``'s wiring.
The cross-view lock itself is tested in Python
(``tests/app/test_stt_microphone_lock.py``); here the page's half is that a
holder the bridge names greys the button and says who has it.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call, panel_tab, tab_click, tab_eval, tab_poll
from _helpers.w114_form_ready import poll

READY = "!document.querySelector('.assistant-page').hasAttribute('inert')"
BUTTON = '[data-testid="dictation-assistant_message-button"]'

# The speech slots on the panel's channel object, as a small state machine:
# the transcription stays 'running' until window.__mic.release is set.
STUB = r"""(async () => {
  const a = await window.assistantChannel;
  const M = window.__mic = {calls: [], release: false, text: 'anion gap',
                            model: true, lastContext: null, busy: null};
  const reply = (data) => Promise.resolve(JSON.stringify({success: true, data}));
  a.getSttStatus = () => {
    M.calls.push('getSttStatus');
    return reply({engine_ready: true, model_ready: M.model, model_size: 'base.en',
      engine: {ready: true, error: null},
      model: {ready: M.model, error: M.model ? null : {kind: 'model_missing'}},
      mic: {permission: 'granted', ready: true, error: null, devices: [{id: 's'}]},
      priming_enabled: false, show_first_use_notice: false, recording: false,
      microphone: null});
  };
  a.startRecording = (device, holder) => {
    M.calls.push('startRecording');
    if (M.busy) return reply({recording: false, busy: true, microphone: M.busy,
      error: {kind: 'capture_failed', detail: 'in use', retryable: false}});
    return reply({recording: true, error: null, format: {}, device_choice_honoured: true});
  };
  a.getRecordingLevel = () => reply({recording: true, rms: 0.2, peak: 0.4, stream_error: null});
  a.stopRecording = (ctx) => {
    M.calls.push('stopRecording');
    M.lastContext = JSON.parse(ctx);
    return reply({job_id: 'j1', error: null, context: M.lastContext, capture: {seconds: 2}});
  };
  a.pollTranscription = () => {
    if (!M.release) return reply({state: 'running', context: M.lastContext});
    const c = M.lastContext;
    return reply({state: 'done', text: M.text, ms: 5, context: c,
                  entry_id: c.entry_id, field_key: c.field_key, token: c.token});
  };
  a.cancelRecording = () => reply({recording: false, cancelled: true});
  await window.AssistantPanel.dictation().refresh(true);
  return true;
})()"""


def _open(wimi_page: WimiPage) -> None:
    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True


def _stub(wimi_page: WimiPage, tab) -> None:
    assert tab_poll(wimi_page, tab, READY)
    assert tab_eval(tab, STUB) is True
    assert tab_poll(wimi_page, tab, f"!document.querySelector('{BUTTON}').disabled")


def _status(tab) -> str:
    return tab_eval(tab, "document.querySelector('#assistant-dictation-status').innerText") or ""


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_asks_the_real_bridge(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    _open(wimi_page)
    try:
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab, READY)
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation()"
                            " && window.AssistantPanel.dictation().getState() !== 'starting'")
            state = tab_eval(tab, "window.AssistantPanel.dictation().getState()")
            text = _status(tab)
            assert "unavailable on this page" not in text, text
            engine = call(wimi_page, "(await api.getSttStatus()).engine_ready")
            hidden = tab_eval(tab, "document.getElementById('assistant-dictation').hidden")
            if engine:
                assert hidden is False and state != "engine_problem"
            else:
                # No speech program in this build: no microphone in the bar.
                assert state == "engine_problem" and hidden is True, (state, hidden)
            # The panel's page has the speech calls and no database slot.
            assert tab_eval(tab, "typeof api.getSttStatus === 'function'"
                                 " && typeof api.getAnalyticsOverview === 'undefined'") is True
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")


@pytest.mark.slow
@pytest.mark.regression
def test_speech_lands_at_the_cursor_and_is_not_sent(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    _open(wimi_page)
    try:
        with panel_tab(wimi_session) as tab:
            _stub(wimi_page, tab)
            # The microphone is in the message bar, styled by dictation.css.
            placed = tab_eval(tab, f"""(() => {{
                const b = document.querySelector('{BUTTON}');
                // cursor: pointer is dictation.css's; a button's default is
                // 'default', so an unlinked stylesheet reads differently.
                return [!!b.closest('.assistant-form-actions'),
                        getComputedStyle(b).cursor];
            }})()""")
            assert placed == [True, "pointer"], placed
            tab_click(tab, "#assistant-message")
            tab.Input.insertText(text="Why is the  high?")
            # Caret between the two spaces, after "the".
            tab_eval(tab, "(() => { const b = document.getElementById('assistant-message');"
                          " b.setSelectionRange(11, 11); })()")
            tab_click(tab, BUTTON)
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation().getState() === 'recording'")
            tab_click(tab, BUTTON)
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation().getState() === 'transcribing'")
            ctx = tab_eval(tab, "window.__mic.lastContext")
            assert ctx["field_key"] == "assistant_message"
            assert ctx["holder"]["label"] == "WIMI message box"
            tab_eval(tab, "window.__mic.release = true")
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation().getState() === 'ready'")
            box = tab_eval(tab, "document.getElementById('assistant-message').value")
            assert box == "Why is the anion gap high?", box
            assert "Added what you said" in _status(tab)
            # Nothing was sent: no message in the conversation, Send still live.
            assert tab_eval(tab, "document.getElementById('assistant-transcript')"
                                 ".textContent.trim()") == ""
            assert tab_eval(tab, "document.getElementById('assistant-send').disabled") is False
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")


@pytest.mark.slow
@pytest.mark.regression
def test_a_transcript_for_another_conversation_is_discarded(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    _open(wimi_page)
    try:
        with panel_tab(wimi_session) as tab:
            _stub(wimi_page, tab)
            tab_click(tab, BUTTON)
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation().getState() === 'recording'")
            tab_click(tab, BUTTON)
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation().getState() === 'transcribing'")
            # New conversation while it transcribes.
            tab_eval(tab, "window.AssistantPanel.onEvent(JSON.stringify({kind: 'cleared'}))")
            tab_eval(tab, "window.__mic.release = true")
            assert tab_poll(wimi_page, tab, "/discarded/.test(document.querySelector("
                                            "'#assistant-dictation-status').innerText)")
            assert "another conversation" in _status(tab)
            assert tab_eval(tab, "document.getElementById('assistant-message').value") == ""
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_form_holding_the_microphone_greys_the_panel_and_says_why(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    holder = {"holder": "entry:reflection", "label": "Why did you get this wrong?",
              "view": "main", "phase": "recording"}
    _open(wimi_page)
    try:
        with panel_tab(wimi_session) as tab:
            _stub(wimi_page, tab)
            # As the bridge's microphoneChanged would say it.
            tab_eval(tab, f"window.Dictation.setRemoteHolder({json.dumps(holder)})")
            assert tab_poll(wimi_page, tab, f"document.querySelector('{BUTTON}').disabled")
            assert "Why did you get this wrong?" in _status(tab)
            tab_eval(tab, "window.Dictation.setRemoteHolder(null)")
            assert tab_poll(wimi_page, tab, f"!document.querySelector('{BUTTON}').disabled")

            # A start the bridge refuses because the entry form took it first.
            tab_eval(tab, f"window.__mic.busy = {json.dumps(holder)}")
            tab_click(tab, BUTTON)
            assert tab_poll(wimi_page, tab, f"document.querySelector('{BUTTON}').disabled")
            text = _status(tab)
            assert "One recording at a time" in text and "Why did you get this wrong?" in text
            assert "stopped working" not in text  # not reported as a microphone fault
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")


@pytest.mark.slow
@pytest.mark.regression
def test_with_no_model_the_first_press_offers_the_download(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    _open(wimi_page)
    try:
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab, READY)
            assert tab_eval(tab, STUB) is True
            tab_eval(tab, "(async () => { window.__mic.model = false;"
                          " await window.AssistantPanel.dictation().refresh(true); })()")
            assert tab_poll(wimi_page, tab,
                            f"document.querySelector('{BUTTON}').innerText.includes('Download and speak')")
            assert "190 MB" in _status(tab)
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")


# #1180 (owner 2026-12-04, "Show it on press"): with no microphone the panel
# keeps the button and says nothing until it is pressed. The mic section is
# the one `_stt_microphone_state` builds for an empty device list, as
# test_stt_no_device.py injects it on the entry form (which still says it at
# once).
NO_DEVICE_STUB = r"""(async () => {
  const a = await window.assistantChannel;
  const M = window.__mic = {calls: []};
  const reply = (data) => Promise.resolve(JSON.stringify({success: true, data}));
  a.getSttStatus = () => {
    M.calls.push('getSttStatus');
    return reply({engine_ready: true, model_ready: true, model_size: 'base.en',
      engine: {ready: true, error: null}, model: {ready: true, error: null},
      mic: {permission: 'undetermined', ready: false, devices: [],
            error: {kind: 'no_input_device', detail: 'no audio input devices',
                    retryable: false}},
      priming_enabled: false, show_first_use_notice: false, recording: false,
      microphone: null});
  };
  a.startRecording = () => { M.calls.push('startRecording'); return reply({recording: false}); };
  await window.AssistantPanel.dictation().refresh(true);
  return true;
})()"""


@pytest.mark.slow
@pytest.mark.regression
def test_no_microphone_is_said_when_the_button_is_pressed(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    _open(wimi_page)
    try:
        with panel_tab(wimi_session) as tab:
            assert tab_poll(wimi_page, tab, READY)
            assert tab_eval(tab, NO_DEVICE_STUB) is True
            assert tab_poll(wimi_page, tab,
                            "window.AssistantPanel.dictation().getState() === 'mic_problem'")
            before = tab_eval(tab, f"""(() => {{
                const line = document.getElementById('assistant-dictation-status');
                const b = document.querySelector('{BUTTON}');
                return {{height: Math.round(line.getBoundingClientRect().height),
                         text: line.innerText, disabled: b.disabled,
                         drawn: b.getClientRects().length > 0}};
            }})()""")
            # Before a press: the button is drawn and pressable, and the
            # sentence takes no room.
            assert before == {"height": 0, "text": "", "disabled": False,
                              "drawn": True}, before
            tab_click(tab, BUTTON)
            assert tab_poll(wimi_page, tab, "/No microphone found/.test(document"
                                            ".getElementById('assistant-dictation-status').innerText)")
            assert "Plug one in" in _status(tab)
            # Then it rests as the entry form's does: disabled, nothing recorded.
            assert tab_poll(wimi_page, tab, f"document.querySelector('{BUTTON}').disabled")
            assert "startRecording" not in tab_eval(tab, "window.__mic.calls")
            # And it stays said through the control's own re-check.
            tab_eval(tab, "window.AssistantPanel.dictation().refresh(true)")
            wimi_page.wait_for_timeout(500)
            assert "No microphone found" in _status(tab)
    finally:
        call(wimi_page, "await api.closeAssistantPanel()")


@pytest.mark.slow
@pytest.mark.regression
def test_the_panel_holding_the_microphone_greys_both_entry_form_buttons(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    """The other direction: the entry form's two buttons name the panel,
    and a recording on the entry form names itself by its field's label."""
    from _helpers.stt_form import (
        button_disabled, install_stt_stub, release_transcript, seed_entry_session,
        start_recording, status_text, stop_and_hold, wait_for_state,
    )
    from _helpers.w114_form_ready import wait_for_form_ready

    session_id = seed_entry_session(wimi_session.user.db, name="Mic1092")
    wimi_page.goto("entry-form", query={"session_id": session_id})
    wait_for_form_ready(wimi_page)
    install_stt_stub(wimi_page)
    wait_for_state(wimi_page, "reflection", "ready")

    panel = {"holder": "panel:message", "label": "WIMI message box",
             "view": "panel", "phase": "transcribing"}
    wimi_page.eval_js(f"window.Dictation.setRemoteHolder({json.dumps(panel)})")
    for field in ("reflection", "explanation"):
        wait_for_state(wimi_page, field, "blocked")
        assert button_disabled(wimi_page, field) is True
        assert "WIMI message box" in status_text(wimi_page, field)
    wimi_page.eval_js("window.Dictation.setRemoteHolder(null)")
    wait_for_state(wimi_page, "explanation", "ready")

    start_recording(wimi_page, "reflection")
    stop_and_hold(wimi_page, "reflection")
    holder = wimi_page.eval_js("window.__stt.lastContext.holder")
    assert holder == {"holder": "entry:reflection", "label": "Why did you get this wrong?"}
    release_transcript(wimi_page, "a stub")
    wait_for_state(wimi_page, "reflection", "ready")
