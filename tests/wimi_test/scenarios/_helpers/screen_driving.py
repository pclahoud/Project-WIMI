"""Helpers for the #984 Wave 5 screen-driving scenarios.

The screen tools are driven the way an outside assistant drives them: the
in-app MCP server is started through the bridge (``api.startMcpServer``),
and this process calls the tools over Streamable HTTP with the MCP SDK's
own client. So a scenario exercises the real path end to end -- tool,
driver, ``assistantEvent``, ``ai_screen.js``, ``reportScreenResult`` --
with nothing stubbed.

Input is real (``Input.dispatchMouseEvent`` / ``Input.insertText``), never
``el.click()`` or ``el.value`` (#114).

``watch_dialogs`` records any ``Page.javascriptDialogOpening`` -- and then
STOPS WIMI, because the dialog cannot be dismissed. Measured on this head
(Linux offscreen, Qt 6.11): a dirty entry form unloaded by a scripted
navigation raises ``beforeunload`` with ``hasBrowserHandler: true``, and
``Page.handleJavaScriptDialog`` (accept or not, from a separate thread)
times out, as does every CDP call after it: the tab is wedged for good
(CLAUDE.md, Testing hazards). Dismissing it, which this helper used to
claim it did, does not work. Ending the process turns that wedge into a
prompt connection error and a recorded dialog, so a scenario fails with
its own assertion instead of hanging the run.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, List

from wimi_test.page import WimiPage

from _helpers.w114_form_ready import centre_of, poll, real_click, real_type  # noqa: F401

TOOL_TIMEOUT_S = 30


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def in_app_server(page: WimiPage):
    """Start the in-app MCP server from the page that is open; yield its
    Streamable HTTP address; stop it whatever happens."""
    port = free_port()
    started = page.eval_js(f"(async () => await api.startMcpServer({port}))()",
                           await_promise=True)
    assert started.get("running") is True, started
    try:
        yield started["http_url"]
    finally:
        try:
            page.eval_js("(async () => await api.stopMcpServer())()", await_promise=True)
        except Exception:  # noqa: BLE001 - the page may be mid-navigation
            pass


async def _call(url: str, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(name, args)
            return json.loads(result.content[0].text)


def call_tool(url: str, name: str, args: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """One tool call, bounded: a hang here is a failure, not a stuck run."""
    return asyncio.run(asyncio.wait_for(_call(url, name, args or {}), TOOL_TIMEOUT_S))


def enable_writes(page: WimiPage) -> None:
    """The write switch, through the app's own settings path so it lands
    on the window's device row."""
    page.eval_js("(async () => await api.updateUserPreferences("
                 "{mcp_write_enabled: true}))()", await_promise=True)


def watch_dialogs(page: WimiPage, session: Any) -> List[dict]:
    """Every JavaScript dialog the page opens from now on. The first one
    ends ``session``'s WIMI process (see the module docstring): a dialog
    here can only be a regression, and a wedged tab would turn it into an
    unbounded hang."""
    seen: List[dict] = []
    tab = page.tab

    def opened(**event):
        seen.append(event)
        print(f"watch_dialogs: a {event.get('type')!r} dialog opened; it cannot "
              "be dismissed through CDP, so WIMI is being stopped")
        threading.Thread(target=session.process.terminate,
                         kwargs={"grace_s": 1}, daemon=True).start()

    tab.Page.enable()
    tab.set_listener("Page.javascriptDialogOpening", opened)
    return seen


def wait_for_dialog(dialogs: List[dict], *, timeout_s: float = 5.0) -> bool:
    """Wait without touching the page (a dialog wedges it) for ``dialogs``
    to record one. Python-side only, so it cannot hang on the tab."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if dialogs:
            return True
        time.sleep(0.05)
    return bool(dialogs)


def press(page: WimiPage, selector: str) -> None:
    real_click(page, centre_of(page, selector))


def location(page: WimiPage) -> str:
    return page.eval_js("window.location.pathname.split('/').pop() + window.location.search")
