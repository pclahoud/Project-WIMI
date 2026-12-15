"""Real input on Session setup for the planned-session scenarios (#1045, #1046).

Clicks are hit-tested mouse events, text goes in with ``Input.insertText``
into a field focused by such a click, and a native select is chosen by
TYPING ITS LABEL on the focused, closed select (type-ahead), which fires its
``change`` event on every platform without opening its popup. That is the
reasoning in ``test_session_setup_sorts_and_filters_sessions.py`` (#995).
"""
from __future__ import annotations

import json

from _helpers.w114_form_ready import centre_of, poll, real_click, real_type
from wimi_test.page import WimiPage

SETUP_READY = ("(() => { try { return SessionState.isPageReady === true"
               " && !document.querySelector('.session-page').hasAttribute('inert'); }"
               " catch (e) { return false; } })()")

FORM_READY = ("(() => { try { return SessionState.isPageReady === true"
              " && !!SessionState.sourceSelect"
              " && !!SessionState.plannedSession; } catch (e) { return false; } })()")


def choose_by_typing(page: WimiPage, selector: str, text: str) -> None:
    options = json.loads(page.eval_js(
        "JSON.stringify([...document.querySelector(%s).options].map(o => o.textContent))"
        % json.dumps(selector)))
    assert text in options, f'{selector} offers no {text!r}: {options!r}'
    page.wait_for_timeout(1100)          # let any earlier type-ahead lapse
    page.eval_js("document.querySelector(%s).focus()" % json.dumps(selector))
    for ch in text:
        key = dict(key=ch, code='Space' if ch == ' ' else '',
                   windowsVirtualKeyCode=ord(ch.upper()) if ch.isalnum() else (32 if ch == ' ' else 0))
        page.tab.Input.dispatchKeyEvent(type='keyDown', text=ch, **key)
        page.tab.Input.dispatchKeyEvent(type='keyUp', **key)
    page.wait_for_timeout(150)


def choose_bank(page: WimiPage, name: str) -> None:
    """Open the bank picker (a custom select) and click the bank by name."""
    real_click(page, centre_of(page, '#source-select-container .custom-select-trigger'))
    assert poll(page, "document.querySelector('#source-select-container .custom-select')"
                      ".classList.contains('open')", timeout_ms=5000), 'the bank list did not open'
    index = page.eval_js(
        "[...document.querySelectorAll('#source-select-container .custom-select-option')]"
        ".findIndex(o => o.textContent.trim() === %s)" % json.dumps(name))
    assert index >= 0, f'no bank called {name!r} in the picker'
    # The list slides in (opacity and translateY, styles.css), so a click
    # aimed while it moves can land between options: #117's class. Wait for
    # it to finish first.
    assert poll(page, "(() => { const cs = getComputedStyle(document.querySelector("
                      "'#source-select-container .custom-select-options'));"
                      " return cs.opacity === '1' && (cs.transform === 'none'"
                      " || new DOMMatrix(cs.transform).m42 === 0); })()",
                timeout_ms=5000), 'the bank list never finished opening'
    real_click(page, centre_of(
        page, f'#source-select-container .custom-select-option[data-index="{index}"]'))
    chosen = page.eval_js("(() => { const v = SessionState.sourceSelect.getValue();"
                          " const s = SessionState.sources.find(x => String(x.id) === v);"
                          " return s ? s.source_name : null; })()")
    assert chosen == name, f'the bank picker reads {chosen!r} after clicking {name!r}'


def type_into(page: WimiPage, selector: str, text: str) -> None:
    real_click(page, centre_of(page, selector))
    page.eval_js("document.querySelector(%s).select()" % json.dumps(selector))
    real_type(page, text)


def press_start(page: WimiPage) -> None:
    assert poll(page, "document.getElementById('btn-start-session').disabled === false",
                timeout_ms=5000), 'Start Session never enabled'
    real_click(page, centre_of(page, '#btn-start-session'))
