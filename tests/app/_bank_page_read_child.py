"""Child process for test_bank_page_read.py (#1078). Not a test module.

Builds the real ``BrowserPaneController`` and the real ``ScreenDriver`` in a
bare window, a real profile on disk, and the panel's own MCP server
(``app.assistant.client.panel_context`` -> ``mcp_server.build_server``). It
calls ``read_bank_page`` through an in-memory MCP client on a worker thread,
as the assistant panel's jobs thread does, while this main thread runs Qt,
and prints one ``RESULT`` line as JSON: the reply, how many page scripts the
pane's page ran and how many times the tool reached the window.

``mode``:

* ``on`` -- the switch on, a local results page in the pane (icons only for
  right and wrong), the pane then hidden, as it is whenever the assistant
  panel has the slot;
* ``off`` -- the same page with the switch off;
* ``blank`` -- the switch on, the pane never opened;
* ``file`` -- the switch on, a local ``.html`` file opened in a local tab;
* ``pdf`` -- the switch on, a PDF served over HTTP shown in the viewer;
* ``outside`` -- as ``on``, but through the in-app server's context (an
  outside client, #1104) named ``OUTSIDE_NAME``, with the pane's activity bar
  attached: the result says what the bar shows and whether the pane was
  shown for it.
"""
import asyncio
import functools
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

_GIF = 'data:image/gif;base64,R0lGODlhAQABAAAAACw='
RESULTS_PAGE = f"""<!doctype html><html><head><title>Block 7 results</title></head>
<body style="margin:0;font-size:16px">
<h1>Block 7 results</h1>
<table>
<tr><th>#</th><th>Question</th><th>Result</th><th>Subject</th></tr>
<tr><td>1</td><td>Q-40211</td><td><img alt="Correct" src="{_GIF}" width="12" height="12"></td><td>Cardiology</td></tr>
<tr><td>2</td><td>Q-40212</td><td><span role="img" aria-label="Incorrect"></span></td><td>Renal</td></tr>
</table>
<p style="display:none">HIDDEN-TEXT</p>
<script>window.pageScriptsSeen = 0;</script>
</body></html>""".encode()


#: An outside client's clientInfo.name: markup, a newline and a bidi override,
#: all of which the bar must draw as plain text on one line.
OUTSIDE_NAME = 'Claude <b>Desktop</b>\n\u202eevil'


def pump(app, until, timeout_s=20.0):
    end = time.monotonic() + timeout_s
    while not until() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return until()


def make_pdf(path: Path) -> None:
    from PyQt6.QtGui import QPageSize, QPainter, QPdfWriter
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    painter = QPainter(writer)
    painter.drawText(300, 1200, 'A PDF the assistant cannot read.')
    painter.end()


def main(mode: str) -> None:
    app = QApplication(sys.argv[:1])
    from app.assistant.client import build_panel_server, panel_context
    from app.browser_pane import BrowserPaneController
    from app.screen_driver import ScreenDriver
    from database import MasterDatabase, UserDatabase
    from mcp_tools.context import ServedProfile
    from tests.app._mcp_seed import call_text_in_memory, seed_profile

    work = Path(tempfile.mkdtemp())
    site = work / 'site'
    site.mkdir()
    (site / 'results.html').write_bytes(RESULTS_PAGE)
    make_pdf(site / 'notes.pdf')
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'

    data = work / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    seeded = seed_profile(master, 'reader')
    device_id = master.get_device_id()
    db = UserDatabase(seeded.db_path, seeded.user_id, 'reader', device_id=device_id)
    try:
        db.update_device_settings(bank_page_read_enabled=0 if mode == 'off' else 1)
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

    bridge = Bridge()
    driver = ScreenDriver(bridge)
    calls = {'driver': 0, 'scripts': 0}
    real_read = driver.read_bank_page

    def counted_read(*a, **k):
        calls['driver'] += 1
        return real_read(*a, **k)

    driver.read_bank_page = counted_read

    def count_scripts(view):
        page = view.page()
        real = page.runJavaScript

        def counted(*a, **k):
            calls['scripts'] += 1
            return real(*a, **k)

        page.runJavaScript = counted

    if mode == 'outside':
        controller.attach_outside_activity(driver.outside)
    if mode in ('on', 'off', 'pdf', 'outside'):
        url = f'{base}/notes.pdf' if mode == 'pdf' else f'{base}/results.html'
        controller.open_pane(url)
        view = controller._view
        loaded = []
        view.loadFinished.connect(loaded.append)
        pump(app, lambda: loaded, 20)
        if mode == 'pdf':
            pump(app, lambda: False, 2.0)  # let the viewer settle
        else:
            # Hide the pane: the assistant panel and the pane share one slot,
            # so the pane is hidden whenever the student is in the panel.
            controller.close_pane()
        count_scripts(controller._view)
    elif mode == 'file':
        local = work / 'local'
        local.mkdir()
        (local / 'mine.html').write_bytes(b'<!doctype html><p>LOCAL-SECRET</p>')
        controller.open_pane('')
        view = controller.open_local_file(str(local / 'mine.html'))
        pump(app, lambda: controller._view.url().isLocalFile(), 10)
        pump(app, lambda: False, 0.5)
        count_scripts(controller._view)
    else:  # blank: the pane never opened
        count_scripts(controller._view)

    if mode == 'outside':
        from mcp_tools.context import ServerContext
        ctx = ServerContext(app_data_dir=data, profile_resolver=lambda: served,
                            transport='in-app', screen=lambda: driver, dev_tools=False)
    else:
        ctx = panel_context(app_data_dir=data, profile_resolver=lambda: served,
                            student_messages=lambda: [], screen=lambda: driver,
                            dev_tools=False)
    mcp = build_panel_server(ctx)
    box = {}
    client = OUTSIDE_NAME if mode == 'outside' else None

    def call():
        try:
            box['reply'] = asyncio.run(call_text_in_memory(mcp, 'read_bank_page',
                                                           client_name=client))
        except Exception as exc:  # noqa: BLE001
            box['error'] = repr(exc)

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    pump(app, lambda: not worker.is_alive(), 30)
    bar = {}
    if mode == 'outside':
        from PyQt6.QtCore import Qt
        activity = controller.activity_bar
        pump(app, lambda: activity.isVisible()
             and activity.line_label.text().startswith('WIMI read'), 5)
        bar = {
            'visible': activity.isVisible(),
            'client_text': activity.client_label.text(),
            'line_text': activity.line_label.text(),
            'plain': all(label.textFormat() == Qt.TextFormat.PlainText for label in (
                activity.client_label, activity.line_label, activity.ask_label,
                activity.state_label)),
            'at_top': controller.widget().layout().itemAt(0).widget() is activity,
            'lines': driver.outside.lines(),
            'panel_pending': driver.confirmations.pending(),
        }
    print('RESULT ' + json.dumps({
        'mode': mode, 'reply': box.get('reply'), 'error': box.get('error'),
        'driver_calls': calls['driver'], 'scripts': calls['scripts'],
        'pane_hidden': controller.widget().isHidden(), 'bar': bar,
    }), flush=True)
    controller.teardown()
    pump(app, lambda: False, 0.3)
    app.quit()


if __name__ == '__main__':
    main(sys.argv[1])
