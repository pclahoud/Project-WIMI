"""Helpers for the #984 Wave 6 assistant panel scenarios.

The panel is its own QWebEngineView, so it is its own CDP target; the
harness's primary tab is the app's page (the panel's title leaves out
"WIMI" on purpose). :func:`panel_tab` finds the panel's target by its URL.

:class:`FakeModelServer` is an OpenAI-compatible chat-completions server on
127.0.0.1 in THIS process: the panel's "model on this computer" setting is
pointed at it, so no request leaves the machine and no real provider is
involved. Each request takes the next scripted reply.
"""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List

from wimi_test.page import WimiPage

from _helpers.w114_form_ready import poll  # noqa: F401


def sse(chunks: List[object]) -> bytes:
    out = []
    for c in chunks:
        data = c if isinstance(c, str) else json.dumps(c)
        out.append(f"data: {data}\n\n")
    return "".join(out).encode()


def tool_call_reply(call_id: str, name: str, arguments: dict) -> bytes:
    return sse([
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(arguments)}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    ])


def text_reply(text: str) -> bytes:
    return sse([
        {"choices": [{"index": 0, "delta": {"content": text}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        "[DONE]",
    ])


class FakeModelServer:
    def __init__(self, replies: List[bytes]):
        self.replies = list(replies)
        self.requests: List[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({"path": self.path, "body": body,
                                       "auth": self.headers.get("authorization")})
                reply = outer.replies.pop(0) if outer.replies else text_reply("Done.")
                if isinstance(reply, int):
                    # An HTTP error status in place of a reply (#1105).
                    body = json.dumps({"error": {"message": "refused"}}).encode()
                    self.send_response(reply)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):  # quiet
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()


def call(page: WimiPage, expression: str):
    return page.eval_js(f"(async () => {expression})()", await_promise=True)


def panel_status(page: WimiPage) -> dict:
    return call(page, "await api.getAssistantPanelStatus()")


@contextmanager
def panel_tab(session, timeout_s: float = 30.0):
    """The assistant panel page's CDP tab, started; stopped afterwards."""
    import time
    import pychrome
    browser = pychrome.Browser(url=f"http://127.0.0.1:{session.process._picked_port}")
    deadline = time.monotonic() + timeout_s
    tab = None
    while tab is None and time.monotonic() < deadline:
        for candidate in browser.list_tab():
            if str(candidate._kwargs.get("url", "")).endswith("/assistant.html"):
                tab = candidate
                break
        else:
            time.sleep(0.2)
    assert tab is not None, "the assistant panel's page never appeared as a target"
    tab.start()
    try:
        yield tab
    finally:
        try:
            tab.stop()
        except Exception:  # noqa: BLE001
            pass


def tab_eval(tab, expression: str):
    reply = tab.Runtime.evaluate(expression=expression, returnByValue=True,
                                 awaitPromise=True)
    return reply.get("result", {}).get("value")


def tab_poll(page: WimiPage, tab, expression: str, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms:
        try:
            if tab_eval(tab, expression) is True:
                return True
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(50)
        waited += 50
    return False


def tab_click(tab, selector: str) -> None:
    box = tab_eval(tab, f"""(() => {{
        const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
        return {{x: r.left + r.width / 2, y: r.top + r.height / 2}};
    }})()""")
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        extra = {} if kind == "mouseMoved" else {"button": "left", "clickCount": 1}
        tab.Input.dispatchMouseEvent(type=kind, x=box["x"], y=box["y"],
                                     **({"button": "none"} if kind == "mouseMoved" else extra))
