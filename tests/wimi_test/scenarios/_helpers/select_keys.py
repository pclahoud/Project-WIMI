"""Choosing an option on a native ``<select>`` from the keyboard, the same on
every platform.

The select is focused with ``el.focus()`` (a mouse press on a native select
opens its popup) and the option is reached by TYPING ITS LABEL as real key
events: type-ahead changes a closed select in place and fires ``change``.

Not ``ArrowDown``: on macOS Chromium answers an arrow key on a closed select
by OPENING its popup (``LayoutTheme::PopsMenuByArrowKeys``) and the value
never moves, while on Linux and Windows the arrow steps the value. Measured in
WIMI on Qt 6.9 and 6.11, native and offscreen (#995), and it is why four
scenarios failed every run on the MacBook and passed on Linux (#1263).
"""
from __future__ import annotations

import json

from wimi_test.page import WimiPage


def choose_by_typing(page: WimiPage, selector: str, text: str) -> None:
    """Type ``text`` (an option's label) on the focused select ``selector``.

    Type-ahead matches the typed prefix only while the keys come less than a
    second apart, so the label goes in quickly, and the first wait lets any
    earlier search on the same select lapse instead of being extended.
    """
    options = json.loads(page.eval_js(
        "JSON.stringify([...document.querySelector(%s).options].map(o => o.textContent))"
        % json.dumps(selector)))
    assert text in options, f'{selector} offers no {text!r}: {options!r}'
    page.wait_for_timeout(1100)          # let any earlier type-ahead lapse
    page.eval_js("document.querySelector(%s).focus(); true" % json.dumps(selector))
    for ch in text:
        key = dict(key=ch, code='Space' if ch == ' ' else '',
                   windowsVirtualKeyCode=ord(ch.upper()) if ch.isalnum() else (32 if ch == ' ' else 0))
        page.tab.Input.dispatchKeyEvent(type='keyDown', text=ch, **key)
        page.tab.Input.dispatchKeyEvent(type='keyUp', **key)
    page.wait_for_timeout(150)


def selected_label(page: WimiPage, selector: str) -> str:
    return page.eval_js("(() => { const s = document.querySelector(%s);"
                        " return s.selectedIndex < 0 ? null"
                        " : s.options[s.selectedIndex].textContent; })()" % json.dumps(selector))
