"""Regression: Settings -> MCP Server's Copy buttons put the block on the clipboard (#948).

``SettingsPage._copyToClipboard`` called ``navigator.clipboard.writeText``
and nothing else. In QtWebEngine that raises a ``ClipboardReadWrite``
permission request; nothing in WIMI answers one for its own pages, so the
promise never settled. The button never said "Copied!", no error toast
appeared, and the clipboard stayed empty (seen on the 0.4.2-beta macOS
release while filming the MCP tutorial; #941 measured the same hang in the
browser pane on Linux).

The fix copies through the Qt bridge (``copyToClipboard``), the route the
Import Format Guide, the entry detail page and the export dialog already
take first. This test drives the page's own method with a scratch button and
waits for the bridge call, so it observes the clipboard write happening
rather than a promise resolving.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

TEXT = '{"mcpServers": {"wimi": {"command": "WIMI"}}}'


@pytest.mark.slow
@pytest.mark.regression
def test_the_mcp_copy_button_copies_through_the_bridge(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    wimi_page.goto('settings')
    for _ in range(50):
        if wimi_page.eval_js("typeof settingsPage !== 'undefined' && typeof api !== 'undefined'"):
            break
        wimi_page.wait_for_timeout(100)

    cursor = wimi_page.mark_bridge_calls()
    wimi_page.eval_js(f"""(() => {{
        const b = document.createElement('button');
        b.id = 'probe-948'; b.textContent = 'Copy';
        document.body.appendChild(b);
        settingsPage._copyToClipboard({TEXT!r}, b);
    }})()""")

    call = wimi_page.wait_for_bridge_call('copyToClipboard', since_ts=cursor, timeout_ms=5000)
    assert not call.get('error'), f'copyToClipboard raised: {call!r}'

    label = None
    for _ in range(30):
        label = wimi_page.eval_js("document.getElementById('probe-948').textContent")
        if label == 'Copied!':
            break
        wimi_page.wait_for_timeout(100)
    assert label == 'Copied!', f'the button never confirmed the copy: {label!r}'
