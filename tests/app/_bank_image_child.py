"""Child process for test_bank_page_images.py (#1153 Wave 5). Not a test module.

Builds the real ``BrowserPaneController`` and ``ScreenDriver`` in a bare
window with a real profile on disk and the panel's own MCP server
(``app.assistant.client.panel_context`` -> ``mcp_server.build_server``), with
stand-ins for the window's two GUI-thread hops (the change applied through
``apply_direct``, the file saved by a ``MediaManager``), as
``tests/app/test_mcp_images.py`` does. Three local HTTP servers: the bank
(the page, and its own images, which it sends only with the bank's session
cookie), another site with no CORS header, and a CDN answering
``Access-Control-Allow-Origin: *``. Every tool call runs from a worker
thread, as the panel's jobs thread does, while this main thread runs Qt.

``argv[1]`` is the mode, ``argv[2]`` a scratch folder whose ``home/Downloads``
is Qt's download folder (the parent sets ``HOME`` / ``XDG_CONFIG_HOME``):

* ``on`` -- both switches on: the list, then a copy of each kind of image
  and each refusal, a page-started download, and the Downloads folders and
  WIMI's own image_fetch folder watched throughout;
* ``off`` -- the reading and control switches off: both tools refused and
  no page script run.

Prints one ``RESULT`` line as JSON.
"""
import asyncio
import io
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

import PyQt6.QtWebEngineWidgets  # noqa: F401  (must precede QApplication)
from PyQt6.QtWidgets import QApplication, QMainWindow, QSplitter, QWidget


def png(width, height, colour):
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', (width, height), colour).save(out, format='PNG')
    return out.getvalue()


SAME = png(30, 20, (200, 10, 10))
CHOSEN = png(31, 21, (10, 200, 10))
FALLBACK = png(32, 22, (10, 10, 200))
CROSS = png(33, 23, (90, 90, 10))
CDN = png(34, 24, (10, 90, 90))
DATA = png(5, 4, (1, 2, 3))
#: More than the 10 MB cap: a PNG header, then padding (never decoded).
BIG = SAME[:16] + b'\0' * (10 * 1024 * 1024 + 10)
MARKER = b'WIMI-PAGE-DOWNLOAD-MARKER-1153'


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype='image/png', extra=()):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        srv = self.server
        path = self.path.split('?')[0]
        srv.hits.append(path)
        cookie = self.headers.get('Cookie') or ''
        if srv.role == 'bank':
            if path == '/page':
                import base64
                data = 'data:image/png;base64,' + base64.b64encode(DATA).decode()
                body = f"""<!doctype html><html><head><title>Question 7</title></head>
<body style="margin:0">
<p>A man of 54 with chest pain.</p>
<img id="same" alt="ECG strip" src="/ecg.png?sig=SECRET123" width="30" height="20">
<img id="data" alt="Tiny" src="{data}" width="5" height="4">
<img id="set" alt="Chosen" src="/fallback.png" srcset="/chosen.png 1x" width="31" height="21">
<img id="cross" alt="Other site" src="http://127.0.0.1:{srv.other}/cross.png" width="33" height="23">
<img id="cdn" alt="From the CDN" src="http://127.0.0.1:{srv.cdn}/cdn.png" width="34" height="24">
<img id="refused" alt="Refused" src="http://127.0.0.1:{srv.other}/forbidden.png" width="10" height="10">
<img id="big" alt="Huge" src="/big.png" width="10" height="10">
<img id="hidden" alt="Hidden" src="/ecg.png" style="display:none">
<div id="notimg" style="width:40px;height:40px">not an image</div>
</body></html>""".encode()
                self._send(200, body, 'text/html',
                           [('Set-Cookie', 'bank_session=s3cr3t; Path=/')])
                return
            if 'bank_session=s3cr3t' not in cookie:
                self._send(403, b'sign in first', 'text/plain')
                return
            if path == '/ecg.png':
                self._send(200, SAME)
            elif path == '/chosen.png':
                self._send(200, CHOSEN)
            elif path == '/fallback.png':
                self._send(200, FALLBACK)
            elif path == '/big.png':
                self._send(200, BIG)
            elif path == '/file.bin':
                self._send(200, MARKER, 'application/octet-stream',
                           [('Content-Disposition', 'attachment; filename="file.bin"')])
            else:
                self._send(404, b'', 'text/plain')
            return
        if srv.role == 'other':
            if path == '/cross.png':
                srv.cookies.append(cookie)
                self._send(200, CROSS)
            else:
                self._send(403, b'no', 'text/plain')
            return
        if path == '/cdn.png':  # the CDN
            self._send(200, CDN, extra=[('Access-Control-Allow-Origin', '*')])
        else:
            self._send(404, b'', 'text/plain')


def serve(role):
    server = ThreadingHTTPServer(('127.0.0.1', 0), Site)
    server.role, server.hits, server.cookies = role, [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Watch(threading.Thread):
    """Lists folders as fast as it can, recording every new name seen (a
    download's temp file lives for milliseconds, #1039)."""

    def __init__(self, folders):
        super().__init__(daemon=True)
        self.folders = [str(f) for f in folders]
        self.before = {f: set(self._names(f)) for f in self.folders}
        self.seen = {f: set() for f in self.folders}
        self.passes = 0
        self._done = threading.Event()

    @staticmethod
    def _names(folder):
        try:
            return set(os.listdir(folder))
        except OSError:
            return set()

    def run(self):
        while not self._done.is_set():
            for f in self.folders:
                self.seen[f] |= self._names(f) - self.before[f]
            self.passes += 1
            time.sleep(0.0005)

    def finish(self):
        self._done.set()
        self.join(5)
        left = {f: sorted(self._names(f) - self.before[f]) for f in self.folders}
        return {f: sorted(s) for f, s in self.seen.items()}, left


def pump(app, until, timeout_s=20.0):
    end = time.monotonic() + timeout_s
    while not until() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return until()


def main(mode: str, scratch: Path) -> None:
    app = QApplication(sys.argv[:1])
    from app.assistant.client import build_panel_server, panel_context
    from app.assistant.media_release import media_op
    from app.browser_pane import BrowserPaneController
    from app.media_manager import MediaManager
    from app.screen_driver import ScreenDriver
    from database import MasterDatabase, UserDatabase
    from database.proposal_ops_media import media_dir_for, set_media_dir_resolver
    from mcp_tools.context import ServedProfile
    from tests.app._mcp_seed import call_text_in_memory, seed_profile

    bank, other, cdn = serve('bank'), serve('other'), serve('cdn')
    bank.other, bank.cdn = other.server_port, cdn.server_port
    base = f'http://127.0.0.1:{bank.server_port}'

    data = scratch / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    seeded = seed_profile(master, 'copier')
    device_id = master.get_device_id()
    entry = seeded.entry_ids[0]
    on = 1 if mode == 'on' else 0

    def gui():
        return UserDatabase(seeded.db_path, seeded.user_id, 'copier', device_id=device_id)

    db = gui()
    try:
        db.update_device_settings(bank_page_read_enabled=on, browser_control_enabled=on,
                                  mcp_write_enabled=True)
    finally:
        db.close()
    served = ServedProfile(seeded.user_id, 'copier', seeded.db_path, device_id,
                           'open_in_wimi')

    def apply(proposal_id, _who):
        db = gui()
        try:
            return db.apply_direct(proposal_id)
        finally:
            db.close()

    def media(action, args):
        db = gui()
        try:
            manager = MediaManager(base_path=data, user_id=seeded.user_id, username='copier')
            return media_op(db, manager, action, args)
        finally:
            db.close()

    set_media_dir_resolver(media_dir_for(data))

    window = QMainWindow()
    window.resize(1200, 800)
    splitter = QSplitter(window)
    splitter.addWidget(QWidget())
    window.setCentralWidget(splitter)
    window.show()
    pane_dir = scratch / 'pane'
    controller = BrowserPaneController(
        window, run_js_in_app=lambda s: None, app_data_dir=str(pane_dir))
    controller.attach_to_splitter(splitter)

    class Bridge:
        user_db = None
        _browser_pane_controller = controller

    driver = ScreenDriver(Bridge())
    controller.open_pane(f'{base}/page')
    loaded = []
    controller._view.loadFinished.connect(loaded.append)
    pump(app, lambda: loaded, 20)
    pump(app, lambda: False, 0.5)  # the images load
    controller.close_pane()  # the panel has the slot, as when the student chats

    scripts = {'n': 0}
    page = controller._view.page()
    real_run = page.runJavaScript

    def counted(*a, **k):
        scripts['n'] += 1
        return real_run(*a, **k)

    page.runJavaScript = counted

    ctx = panel_context(app_data_dir=data, profile_resolver=lambda: served,
                        student_messages=lambda: [], screen=lambda: driver,
                        dev_tools=False, apply=apply, media=media)
    mcp = build_panel_server(ctx)

    def call(name, args=None):
        box = {}

        def run():
            try:
                box['reply'] = asyncio.run(call_text_in_memory(mcp, name, args or {}))
            except Exception as exc:  # noqa: BLE001
                box['reply'] = json.dumps({'error': repr(exc), 'code': 'child_error'})
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        pump(app, lambda: not worker.is_alive(), 120)
        return json.loads(box.get('reply') or '{}')

    downloads = scratch / 'home' / 'Downloads'
    downloads.mkdir(parents=True, exist_ok=True)
    fetch_dir = pane_dir / 'browser_pane' / 'image_fetch'
    fetch_dir.mkdir(parents=True, exist_ok=True)
    watch = Watch([downloads, fetch_dir])
    watch.start()

    out = {'mode': mode}
    if mode == 'off':
        out['list'] = call('bank_list_images')
        out['copy'] = call('add_bank_image_to_entry', {'selector': '#same', 'entry_id': entry})
        out['scripts'] = scripts['n']
    else:
        listed = call('bank_list_images')
        out['list'] = listed
        refs = {i['alt']: i['ref'] for i in listed.get('items', [])}
        out['same'] = call('add_bank_image_to_entry', {'ref': refs.get('ECG strip'),
                                                       'entry_id': entry})
        out['data'] = call('add_bank_image_to_entry', {'selector': '#data', 'entry_id': entry})
        out['set'] = call('add_bank_image_to_entry', {'selector': '#set', 'entry_id': entry})
        other.cookies.clear()
        out['cross'] = call('add_bank_image_to_entry', {'selector': '#cross',
                                                        'entry_id': entry})
        out['cross_cookies'] = list(other.cookies)
        out['cdn'] = call('add_bank_image_to_entry', {'selector': '#cdn', 'entry_id': entry})
        out['refused'] = call('add_bank_image_to_entry', {'selector': '#refused',
                                                          'entry_id': entry})
        out['big'] = call('add_bank_image_to_entry', {'selector': '#big', 'entry_id': entry})
        out['not_image'] = call('add_bank_image_to_entry', {'selector': '#notimg',
                                                            'entry_id': entry})
        out['hidden'] = call('add_bank_image_to_entry', {'selector': '#hidden',
                                                         'entry_id': entry})
        old_ref = refs.get('ECG strip')
        call('bank_list_images')
        out['stale'] = call('add_bank_image_to_entry', {'ref': old_ref, 'entry_id': entry})
        # A download the page starts is still refused, with the notice.
        refused_before = len(controller.refused_downloads)
        page.runJavaScript(
            "(() => { const a = document.createElement('a'); a.href = '/file.bin';"
            " a.download = 'file.bin'; document.body.appendChild(a); a.click(); })()")
        pump(app, lambda: len(controller.refused_downloads) > refused_before, 15)
        pump(app, lambda: False, 1.0)
        out['page_download_refused'] = controller.refused_downloads[refused_before:]
        out['notice'] = controller._last_notice
        out['accepted_image_downloads'] = list(controller.accepted_image_downloads)
        out['bank_hits'] = list(bank.hits)

    seen, left = watch.finish()
    out['watch_passes'] = watch.passes
    out['seen'] = {('downloads' if f == str(downloads) else 'image_fetch'): s
                   for f, s in seen.items()}
    out['left'] = {('downloads' if f == str(downloads) else 'image_fetch'): s
                   for f, s in left.items()}
    db = gui()
    try:
        out['media'] = [
            {'mime': m.mime_type, 'name': m.original_filename,
             'sha': __import__('hashlib').sha256(
                 (data / 'media' / 'user_{}_copier'.format(seeded.user_id)
                  / (m.file_uuid + {'image/png': '.png'}.get(m.mime_type, ''))
                  ).read_bytes()).hexdigest()}
            for m in db.get_entry_media_list(entry)]
        out['marks'] = [dict(r) for r in db.fetchall(
            "SELECT target_kind, field FROM assistant_marks")]
        mapping_ids = [r['id'] for r in db.fetchall(
            "SELECT id FROM entry_media_mapping WHERE question_entry_id = ?", (entry,))]
        out['bubble_notes'] = sorted({m.get('note') or '' for m in
                                      db.get_assistant_marks('entry_media', mapping_ids)})
    finally:
        db.close()
    import hashlib
    out['expected'] = {k: hashlib.sha256(v).hexdigest() for k, v in (
        ('same', SAME), ('data', DATA), ('set', CHOSEN), ('fallback', FALLBACK),
        ('cross', CROSS), ('cdn', CDN))}
    media_folder = data / 'media' / f'user_{seeded.user_id}_copier'
    out['media_files'] = sorted(p.name for p in media_folder.iterdir()) \
        if media_folder.exists() else []
    print('RESULT ' + json.dumps(out), flush=True)
    controller.teardown()
    pump(app, lambda: False, 0.3)
    app.quit()


if __name__ == '__main__':
    main(sys.argv[1], Path(sys.argv[2]))
