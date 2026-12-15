"""Regression: the browser pane follows the entry form's session (#991).

Owner, 2026-11-12: with a session open the pane offers only that session's
exam's banks (every bank otherwise), and launching it opens the session's
bank, or the exam's first bank when the session has none.

The shortcut row is Qt chrome, so this reads it through
``getBrowserPaneStatus().shortcut_ids``. The banks point at a local HTTP
server so the pane's address is a real navigation, not a failed one.

Markers: ``slow`` and ``regression``. Fixtures: ``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import http.server
import threading
from datetime import date
from typing import Any

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


class _Quiet(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = f"<html><title>{self.path}</title>bank {self.path}</html>".encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def bank_server():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _status(wimi_page: WimiPage) -> dict:
    return wimi_page.eval_js(
        "(async () => await window.api.getBrowserPaneStatus())()",
        await_promise=True) or {}


def _wait(wimi_page: WimiPage, check, *, timeout_ms: int = 10000) -> Any:
    elapsed, last = 0, None
    while elapsed < timeout_ms:
        last = _status(wimi_page)
        if check(last):
            return last
        wimi_page.wait_for_timeout(100)
        elapsed += 100
    return last


def _open(wimi_page: WimiPage, url: str = '') -> None:
    wimi_page.eval_js(
        f"(async () => {{ await window.api.openBrowserPane({url!r}); }})()",
        await_promise=True)


@pytest.mark.slow
@pytest.mark.regression
def test_the_pane_follows_the_session(
    wimi_session: WimiTestSession,
    wimi_page: WimiPage,
    bank_server: str,
) -> None:
    db = wimi_session.user.db
    step1 = db.create_exam_context(exam_name='Pane 991 Step 1').id
    step2 = db.create_exam_context(exam_name='Pane 991 Step 2').id
    uw = db.create_question_source(
        source_name='UW 991', url=f'{bank_server}/uw',
        exam_ids=[step1, step2]).id
    amb = db.create_question_source(
        source_name='Amboss 991', url=f'{bank_server}/amb',
        exam_ids=[step1]).id
    nb = db.create_question_source(
        source_name='NBME 991', url=f'{bank_server}/nb',
        exam_ids=[step2]).id
    s1 = db.create_review_session(
        exam_context_id=step1, total_questions=3, total_incorrect=3,
        question_source_id=amb, date_encountered=date.today()).id
    s2 = db.create_review_session(
        exam_context_id=step2, total_questions=3, total_incorrect=3,
        date_encountered=date.today()).id  # no bank: lands on step2's first

    # Session 1: its exam's banks, and the session's own bank on open.
    wimi_page.goto('entry-form', query={'session_id': s1})
    st = _wait(wimi_page, lambda s: s.get('session_id') == s1)
    assert st.get('session_id') == s1, f'The form never named its session: {st!r}'
    assert sorted(st['shortcut_ids']) == sorted([uw, amb]), st
    _open(wimi_page)
    st = _wait(wimi_page, lambda s: s.get('url', '').endswith('/amb'))
    assert st.get('url', '').endswith('/amb'), f'Did not open the session bank: {st!r}'

    # Somewhere else in the same session, then close and reopen: kept.
    _open(wimi_page, f'{bank_server}/elsewhere')
    _wait(wimi_page, lambda s: s.get('url', '').endswith('/elsewhere'))
    wimi_page.eval_js("(async () => { await window.api.closeBrowserPane(); })()",
                      await_promise=True)
    _open(wimi_page)
    wimi_page.wait_for_timeout(500)
    st = _status(wimi_page)
    assert st.get('url', '').endswith('/elsewhere'), (
        f'Reopening in the same session lost the page: {st!r}')

    # A page with no session: every bank.
    wimi_page.goto('dashboard')
    st = _wait(wimi_page, lambda s: s.get('session_id') is None)
    assert st.get('session_id') is None, st
    assert {uw, amb, nb} <= set(st['shortcut_ids']), st

    # Session 2 has no bank: the first bank set on its exam, which is UW.
    wimi_page.goto('entry-form', query={'session_id': s2})
    st = _wait(wimi_page, lambda s: s.get('session_id') == s2)
    assert sorted(st['shortcut_ids']) == sorted([uw, nb]), st
    _open(wimi_page)
    st = _wait(wimi_page, lambda s: s.get('url', '').endswith('/uw'))
    assert st.get('url', '').endswith('/uw'), (
        f'A new session did not open its exam\'s first bank: {st!r}')
