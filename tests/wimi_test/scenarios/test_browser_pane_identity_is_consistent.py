"""Regression: the pane describes itself the same way everywhere (#993).

Owner, 2026-11-13: make the browser pane's user agent and client hints agree.
Before, "Desktop site" sent a fixed "Chrome 139 on Windows" user agent while
Sec-CH-UA and navigator.userAgentData reported the real engine (Chromium 140),
the real platform and no "Google Chrome" brand. A local server records what
the pane actually sends; nothing external is contacted.

Desktop site ON (a fresh pane's default), every source must agree:
User-Agent header == navigator.userAgent, its Chrome major == the
Sec-CH-UA "Google Chrome" and "Chromium" majors == the engine's, and its OS
token matches Sec-CH-UA-Platform. Desktop site OFF restores the engine's own
identity, so the "Google Chrome" brand must be gone again.

Markers: ``slow`` and ``regression``. Fixtures: ``wimi_session``, ``wimi_page``.
"""
from __future__ import annotations

import http.server
import json
import re
import sys
import threading
from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

PAGE = """<!doctype html><html><head><title>id</title></head><body>id<script>
(async () => {
  const d = navigator.userAgentData;
  const r = {ua: navigator.userAgent,
             brands: d ? d.brands.map(b => b.brand + '/' + b.version) : null,
             platform: d ? d.platform : null};
  await fetch('/report' + location.pathname, {method: 'POST', body: JSON.stringify(r)});
})();
</script></body></html>"""

#: What Chrome sends in Sec-CH-UA-Platform for each sys.platform.
_PLATFORM = {'win32': 'Windows', 'darwin': 'macOS'}
_OS_TOKEN = {'win32': 'Windows NT 10.0', 'darwin': 'Macintosh'}


class _Recorder(http.server.BaseHTTPRequestHandler):
    headers_by_path: dict = {}
    reports: dict = {}

    def do_GET(self):  # noqa: N802
        # Lower-cased: Chromium sends client-hint headers in lower case.
        _Recorder.headers_by_path[self.path] = {
            k.lower(): v for k, v in self.headers.items()}
        body = PAGE.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get('Content-Length') or 0)
        _Recorder.reports[self.path[len('/report'):]] = json.loads(self.rfile.read(n))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def recorder():
    _Recorder.headers_by_path, _Recorder.reports = {}, {}
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _wait(page: WimiPage, key: str, timeout_ms: int = 20000) -> dict:
    elapsed = 0
    while elapsed < timeout_ms:
        if key in _Recorder.reports:
            return _Recorder.reports[key]
        page.wait_for_timeout(200)
        elapsed += 200
    raise AssertionError(f'the pane never loaded {key}')


def _brands(header: str) -> dict:
    return {b: v for b, v in re.findall(r'"([^"]+)";v="([^"]+)"', header or '')}


def _major(ua: str) -> str:
    m = re.search(r'Chrome/(\d+)\.', ua)
    return m.group(1) if m else ''


@pytest.mark.slow
@pytest.mark.regression
def test_desktop_site_tells_one_story_and_off_restores_the_engines(
    wimi_session: WimiTestSession, wimi_page: WimiPage, recorder: str,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name='Pane identity 993').id
    off = db.create_question_source(
        source_name='Off 993', url=f'{recorder}/off', exam_ids=[exam]).id
    session = db.create_review_session(
        exam_context_id=exam, total_questions=1, total_incorrect=1,
        question_source_id=off, date_encountered=date.today()).id

    wimi_page.goto('dashboard')
    engine = wimi_page.eval_js("navigator.userAgent")
    engine_major = _major(engine)
    assert engine_major, f'cannot read the engine version from {engine!r}'

    # Desktop site ON: a fresh pane's default.
    wimi_page.eval_js(
        f"(async () => {{ await window.api.openBrowserPane('{recorder}/on'); }})()",
        await_promise=True)
    js = _wait(wimi_page, '/on')
    sent = _Recorder.headers_by_path['/on']
    ua = sent.get('user-agent', '')
    hint = _brands(sent.get('sec-ch-ua'))

    assert js['ua'] == ua, 'navigator.userAgent and the header must match'
    assert 'QtWebEngine' not in ua, ua
    assert _major(ua) == engine_major, (ua, engine)
    assert hint.get('Google Chrome') == engine_major, sent.get('sec-ch-ua')
    assert hint.get('Chromium') == engine_major, sent.get('sec-ch-ua')
    assert any(b.startswith('Google Chrome/') for b in js['brands']), js['brands']
    want_platform = _PLATFORM.get(sys.platform, 'Linux')
    assert sent.get('sec-ch-ua-platform') == f'"{want_platform}"', sent
    assert js['platform'] == want_platform, js
    assert _OS_TOKEN.get(sys.platform, 'Linux') in ua, (ua, sys.platform)

    # Desktop site OFF for this bank: the engine's own identity comes back.
    wimi_page.eval_js(
        f"(async () => {{ await window.api.setPaneDesktopSite({off}, false); }})()",
        await_promise=True)
    wimi_page.goto('entry-form', query={'session_id': session})
    elapsed = 0
    while elapsed < 15000:
        st = wimi_page.eval_js(
            "(async () => await window.api.getBrowserPaneStatus())()",
            await_promise=True) or {}
        if st.get('session_id') == session:
            break
        wimi_page.wait_for_timeout(100)
        elapsed += 100
    wimi_page.eval_js("(async () => { await window.api.openBrowserPane(''); })()",
                      await_promise=True)
    js_off = _wait(wimi_page, '/off')
    sent_off = _Recorder.headers_by_path['/off']
    assert 'QtWebEngine/' in sent_off.get('user-agent', ''), sent_off
    assert 'Google Chrome' not in _brands(sent_off.get('sec-ch-ua')), sent_off
    assert not any(b.startswith('Google Chrome/') for b in js_off['brands']), js_off
