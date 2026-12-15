"""#1102 Wave 3: an outside client's run asks its risky clicks on the bar.

Owner, #1102 comment 15625: for a loop run an outside MCP client started,
the Allow / Don't prompt for a click that looks irreversible appears on the
question bank pane's activity bar (a panel run keeps it in the panel). The
#1079 rules hold: only the student's press lets the click through, and no
answer in 60 s is Don't, which fails the question (owner after Wave 1).

The client is a real MCP client over Streamable HTTP to the server WIMI
runs; the run's model is a local fake server; the question bank is a page
on 127.0.0.1 whose "Submit answers" button records each press. The bar is
Qt chrome, so it is pressed through ``pressActivityBarForTest``, a real
mouse press after a hit test.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import FakeModelServer, call, text_reply, tool_call_reply
from _helpers.loop_runs import prepare, seed_session
from _helpers.screen_driving import call_tool, in_app_server

PAGE = (b"<!doctype html><title>Block 7</title><p>Question 1 of 1</p>"
        b"<button onclick=\"fetch('/submitted')\">Submit answers</button>")


class Bank:
    def __init__(self):
        self.submitted = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path.startswith("/submitted"):
                    outer.submitted += 1
                body = PAGE
                self.send_response(200)
                self.send_header("content-type", "text/html")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def _bar(page, which="state"):
    return call(page, f"await api.pressActivityBarForTest({json.dumps(which)})")


def _wait(page, pred, seconds=30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = pred()
        if value:
            return value
        page.wait_for_timeout(200)
    return pred()


def _start_outside_run(wimi_session, wimi_page, model, bank, url_box):
    session = seed_session(wimi_session)
    prepare(wimi_page, session.id, model, control=True)
    assert call(wimi_page, f"await api.openBrowserPane({json.dumps(bank.url)})") is not None
    assert _wait(wimi_page, lambda: str((call(wimi_page, "await api.getBrowserPaneStatus()")
                                         or {}).get("url", "")).startswith(bank.url))
    reply = call_tool(url_box["url"], "start_loop_run", {
        "instruction": "Submit the block.", "session_id": session.id,
        "question_cap": 1, "pause_seconds": 1})
    assert reply["ok"] and reply["status"] == "waiting", reply
    assert _wait(wimi_page, lambda: _bar(wimi_page)["run_offer_shown"]), _bar(wimi_page)
    started = _bar(wimi_page, "start")
    assert started["pressed"] == "start", started
    return reply["run_id"]


@pytest.mark.slow
@pytest.mark.regression
def test_allow_on_the_bar_lets_an_outside_runs_click_through(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    bank = Bank()
    try:
        with FakeModelServer([tool_call_reply("c1", "bank_click", {"label": "Submit answers"}),
                              text_reply("Submitted.\nLOOP: last")]) as model:
            wimi_page.goto("dashboard")
            with in_app_server(wimi_page) as url:
                run_id = _start_outside_run(wimi_session, wimi_page, model, bank, {"url": url})
                asked = _wait(wimi_page, lambda: (lambda s: s if s["prompt_shown"] else None)(
                    _bar(wimi_page)))
                assert asked and "Submit answers" in asked["ask_text"], _bar(wimi_page)
                assert bank.submitted == 0, "nothing is pressed before the student's Allow"
                assert _bar(wimi_page, "allow")["pressed"] == "allow"
                db = wimi_session.user.db
                assert _wait(wimi_page, lambda: db.get_loop_run(run_id)["status"] == "finished")
                run = db.get_loop_run(run_id)
                assert run["items_done"] == 1 and run["items_failed"] == 0, run
                assert _wait(wimi_page, lambda: bank.submitted == 1, 5), bank.submitted
    finally:
        call(wimi_page, "await api.closeBrowserPane()")
        bank.close()


@pytest.mark.slow
@pytest.mark.regression
def test_no_answer_on_the_bar_clicks_nothing_and_fails_the_question(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    bank = Bank()
    try:
        with FakeModelServer([tool_call_reply("c1", "bank_click", {"label": "Submit answers"}),
                              text_reply("I could not submit.\nLOOP: last")]) as model:
            wimi_page.goto("dashboard")
            with in_app_server(wimi_page) as url:
                run_id = _start_outside_run(wimi_session, wimi_page, model, bank, {"url": url})
                assert _wait(wimi_page, lambda: _bar(wimi_page)["prompt_shown"])
                db = wimi_session.user.db
                # #1079: a minute with no answer is Don't.
                assert _wait(wimi_page, lambda: db.get_loop_run(run_id)["status"] != "running",
                             90), db.get_loop_run(run_id)
                run = db.get_loop_run(run_id)
                [item] = db.list_loop_items(run_id)
                assert item["status"] == "failed" and item["reason"] == "click_not_answered", item
                assert bank.submitted == 0
                assert not _bar(wimi_page)["prompt_shown"]
    finally:
        call(wimi_page, "await api.closeBrowserPane()")
        bank.close()
