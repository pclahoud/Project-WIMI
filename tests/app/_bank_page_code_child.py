"""Child process for test_bank_page_code.py (#1106). Not a test module.

The shape of ``_bank_page_read_child.py``: the real ``BrowserPaneController``
and ``ScreenDriver`` in a bare window, a real profile on disk, and the
panel's own MCP server, called from a worker thread while this main thread
runs Qt. It serves :data:`QUESTION_PAGE` over HTTP, counting every request
by path, and prints one ``RESULT`` line as JSON.

``mode``:

* ``on`` -- both switches on (reading, and control so ``bank_snapshot`` can
  hand out a ref), the pane hidden as it is whenever the assistant panel
  has the slot, then a sequence of ``read_bank_page_code`` calls (the whole
  page in parts, a selector, a ref, and the refusals); the result carries
  every reply, the request counts before and after the reads, and what the
  page's own world saw;
* ``off`` -- the reading switch off, one call: nothing may reach the window.
"""
import asyncio
import collections
import http.server
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

import PyQt6.QtWebEngineWidgets  # noqa: F401  (must precede QApplication)
from PyQt6.QtWidgets import QApplication, QMainWindow, QSplitter, QWidget

LONG = ''.join(f'<p>Line {i} of the explanation, about the renal tubule.</p>\n'
               for i in range(2500))

QUESTION_PAGE = f"""<!doctype html><html><head><title>Question 3</title>
<meta name="csrf-token" content="META-SECRET-1">
<meta name="description" content="A practice question">
<script src="/lib.js?sig=QUERY-SECRET"></script>
<link rel="stylesheet" href="/style.css?session=HREF-SECRET#frag-HREF-SECRET">
<style>.stem {{ font-weight: bold }}</style>
<script>window.qData = {{answer: 'B', marker: 'INLINE-SCRIPT-TEXT'}};</script>
</head><body>
<div id="question" class="stem">A 54-year-old man has flank pain.</div>
<form id="answers" action="/submit?nonce=ACTION-SECRET">
<input type="radio" name="choice" value="A" id="a"><label for="a">Alpha</label>
<input type="radio" name="choice" value="B" id="b"><label for="b">Bravo</label>
<input type="text" name="note" id="note" value="server value">
<input type="password" name="pw" id="pw" value="PW-SECRET">
<input type="hidden" name="authenticity_token" value="HIDDEN-SECRET">
<input type="hidden" name="question_id" value="Q-40213">
<textarea id="why">old text</textarea>
<button type="submit" id="submit">Submit answer</button>
</form>
<img src="/beacon.gif" width="1" height="1" alt="">
<img srcset="/pic.gif?sig=SRCSET-SECRET-1 1x, /pic2.gif?t=SRCSET-SECRET-2 2x" alt="">
<a href="/next.html?tok=ANCHOR-SECRET#ANCHOR-FRAGMENT">Next question</a>
<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=?keep#keep" alt="inline">
<div id="long">{LONG}</div>
<script>
document.getElementById('question').setAttribute('data-built', 'by-script');
document.getElementById('b').checked = true;
document.getElementById('note').value = 'typed by the student';
document.getElementById('pw').value = ['PW', 'LIVE', 'SECRET'].join('-');  // not a literal: inline scripts are read as written
document.getElementById('why').value = 'because of the loop';
</script>
</body></html>""".encode()

_GIF = bytes.fromhex('47494638396101000100800000ffffff00000021f90401000000002c'
                     '00000000010001000002024401003b')


def pump(app, until, timeout_s=20.0):
    end = time.monotonic() + timeout_s
    while not until() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return until()


def main(mode: str) -> None:
    app = QApplication(sys.argv[:1])
    from app.assistant.client import build_panel_server, panel_context
    from app.browser_pane import BrowserPaneController
    from app.screen_driver import ScreenDriver
    from database import MasterDatabase, UserDatabase
    from mcp_tools.context import ServedProfile
    from tests.app._mcp_seed import call_text_in_memory, seed_profile

    requests = collections.Counter()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            path = self.path.split('?', 1)[0]
            requests[path] += 1
            if path == '/question.html':
                body, kind = QUESTION_PAGE, 'text/html; charset=utf-8'
            elif path == '/lib.js':
                body, kind = b'window.libLoaded = (window.libLoaded || 0) + 1;', \
                    'text/javascript'
            elif path == '/beacon.gif':
                body, kind = _GIF, 'image/gif'
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'

    work = Path(tempfile.mkdtemp())
    data = work / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    seeded = seed_profile(master, 'reader')
    device_id = master.get_device_id()
    db = UserDatabase(seeded.db_path, seeded.user_id, 'reader', device_id=device_id)
    try:
        db.update_device_settings(bank_page_read_enabled=0 if mode == 'off' else 1,
                                  browser_control_enabled=1)
    finally:
        db.close()
    served = ServedProfile(seeded.user_id, 'reader', seeded.db_path, device_id,
                           'open_in_wimi')

    window = QMainWindow()
    window.resize(1200, 800)
    splitter = QSplitter(window)
    splitter.addWidget(QWidget())
    window.setCentralWidget(splitter)
    window.show()
    controller = BrowserPaneController(
        window, run_js_in_app=lambda s: None, app_data_dir=str(work / 'pane'))
    controller.attach_to_splitter(splitter)

    class Bridge:
        user_db = None
        _browser_pane_controller = controller

    driver = ScreenDriver(Bridge())
    calls = {'driver': 0, 'scripts': 0}
    real_read = driver.read_bank_page_code

    def counted_read(*a, **k):
        calls['driver'] += 1
        return real_read(*a, **k)

    driver.read_bank_page_code = counted_read

    controller.open_pane(f'{base}/question.html')
    view = controller._view
    loaded = []
    view.loadFinished.connect(loaded.append)
    pump(app, lambda: loaded, 20)
    pump(app, lambda: False, 0.5)
    controller.close_pane()
    before = dict(requests)

    page = view.page()
    real_js = page.runJavaScript

    def counted_js(*a, **k):
        calls['scripts'] += 1
        return real_js(*a, **k)

    page.runJavaScript = counted_js

    ctx = panel_context(app_data_dir=data, profile_resolver=lambda: served,
                        student_messages=lambda: [], screen=lambda: driver,
                        dev_tools=False)
    mcp = build_panel_server(ctx)
    box = {'replies': []}

    def call(name, args=None):
        reply = asyncio.run(call_text_in_memory(mcp, name, args or {}))
        box['replies'].append({'tool': name, 'args': args or {}, 'reply': reply})
        return json.loads(reply)

    def sequence():
        try:
            if mode == 'off':
                call('read_bank_page_code')
                return
            body = call('read_bank_page_code')
            parts = 1
            while body.get('cut') and parts < 30:
                body = call('read_bank_page_code', {'offset': body['next_offset']})
                parts += 1
            call('read_bank_page_code', {'selector': '#answers'})
            call('read_bank_page_code', {'selector': '##bad'})
            call('read_bank_page_code', {'selector': '#nothing-here'})
            snap = call('bank_snapshot')
            ref = next((i['ref'] for i in snap.get('items') or []
                        if 'Submit answer' in (i.get('name') or '')), None)
            box['ref'] = ref
            if ref:
                call('read_bank_page_code', {'ref': ref})
            call('read_bank_page_code', {'ref': 's999-1'})
            call('read_bank_page_code', {'selector': '#answers', 'ref': 's1-1'})
            call('read_bank_page_code', {'offset': 10_000_000})
        except Exception as exc:  # noqa: BLE001
            box['error'] = repr(exc)

    worker = threading.Thread(target=sequence, daemon=True)
    worker.start()
    pump(app, lambda: not worker.is_alive(), 90)

    seen = {}
    real_js("JSON.stringify({lib: window.libLoaded || 0, "
            "checked: document.getElementById('b').checked, "
            "note: document.getElementById('note').value, "
            "pw: document.getElementById('pw').value, "
            "noteAttr: document.getElementById('note').getAttribute('value')})",
            lambda r: seen.setdefault('main', r))
    pump(app, lambda: 'main' in seen, 5)
    pump(app, lambda: False, 0.5)
    print('RESULT ' + json.dumps({
        'mode': mode, 'replies': box['replies'], 'error': box.get('error'),
        'ref': box.get('ref'), 'driver_calls': calls['driver'],
        'scripts': calls['scripts'], 'requests_before': before,
        'requests_after': dict(requests),
        'main_world': json.loads(seen['main']) if seen.get('main') else None,
        'pane_hidden': controller.widget().isHidden(),
    }), flush=True)
    controller.teardown()
    pump(app, lambda: False, 0.3)
    app.quit()


if __name__ == '__main__':
    main(sys.argv[1])
