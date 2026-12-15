"""#984 Wave 6: Settings -> Assistant offers a key for a model on this
computer, because that is what a local server's refusal tells the student to
add (#174: a message may not direct them to a control that is not drawn).

A local server may require a bearer key (LM Studio, llama-server
--api-key); the store and the panel already keep and send one. Before this
the key field was hidden for the local kind, so the 401 sentence pointed at
nothing. The hosted disclosure stays hosted-only.
"""
from __future__ import annotations

import json

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import call
from _helpers.w114_form_ready import poll

SHOWN = ("(id => { const n = document.getElementById(id);"
         " return !!n && !n.closest('[hidden]') && n.getClientRects().length > 0; })")


@pytest.mark.slow
@pytest.mark.regression
def test_a_model_on_this_computer_can_be_given_a_key(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    wimi_page.goto("settings")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'"
                           " && typeof SettingsAssistant === 'object'"
                           " && !document.querySelector('[data-page-gated][inert]')")
    saved = call(wimi_page, "await api.saveAssistantSettings(" + json.dumps(
        {"provider": "local", "model": "fake-model",
         "endpoint": "http://127.0.0.1:9/v1"}) + ")")
    assert saved["provider"] == "local", saved
    wimi_page.eval_js("document.querySelector('[data-panel=\"assistant\"]').click(); true")
    call(wimi_page, "await SettingsAssistant.refresh()")
    assert poll(wimi_page, "document.getElementById('assistant_provider').value === 'local'")

    assert wimi_page.eval_js(f"{SHOWN}('assistant_key')") is True, (
        "a local server's 401 says to add the key here; the field must be drawn")
    assert wimi_page.eval_js(f"{SHOWN}('assistant-key-save')") is True
    assert wimi_page.eval_js(f"{SHOWN}('assistant-disclosure')") is False, (
        "the hosted disclosure is not about a model on this computer")
    status = wimi_page.eval_js("document.getElementById('assistant-key-status').textContent")
    assert "no key" in status.lower(), status

    # Control: a hosted kind shows the disclosure beside the same field.
    wimi_page.eval_js("const s = document.getElementById('assistant_provider');"
                      " s.value = 'anthropic'; s.dispatchEvent(new Event('change')); true")
    assert poll(wimi_page, f"{SHOWN}('assistant-disclosure')")
    assert wimi_page.eval_js(f"{SHOWN}('assistant_key')") is True
