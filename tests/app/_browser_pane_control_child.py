"""Child process for test_browser_pane_control.py (#1079). Not a test module.

Builds the real ``BrowserPaneController`` and ``ScreenDriver`` in a bare
window, a real profile on disk and the panel's own MCP server
(``app.assistant.client.panel_context`` -> ``mcp_server.build_server``),
serves a small multi-page site from 127.0.0.1, then hides the pane (it is
hidden whenever the assistant panel has the shared slot). A worker thread
calls the ``bank_*`` tools through an in-memory MCP client, as the panel's
jobs thread does, while this main thread runs Qt. Prints one ``RESULT``
line: every reply, what the site's own scripts recorded (in
``localStorage``, so it survives navigation), and how many scripts the
pane's pages ran.

``mode``:

* ``drive`` -- navigate, find, click a link, back, type, Enter, scroll;
* ``allow`` / ``deny`` / ``timeout`` / ``stop`` -- click "Submit answers",
  with the student (played here on the GUI thread, as the panel would)
  pressing Allow, pressing Don't, not answering, or pressing Stop;
* ``off`` -- the switch off, then the same click;
* ``refuse`` -- ``javascript:`` and ``file:`` addresses;
* ``refs`` -- map the page, click a link by ref, then stale refs (a new
  page, an earlier map) and an irreversible button by ref (Don't);
* ``shown`` -- the pane left on screen: typing into a field, then a click,
  each outlined first (#1079 follow-up);
* ``unshown`` -- the pane never on screen this run (#1221): the assistant
  opens the page itself, maps it, clicks Next and reads it, and the page's
  viewport is recorded at the click;
* ``backdrop`` / ``modal`` / ``stuck`` / ``partial`` -- #1096: a drawer
  menu's click-away backdrop over the page (WIMI clicks it once, then Next);
  the same backdrop under an ``aria-modal`` dialog (refused, nothing
  clicked); a backdrop that does not go when clicked (refused, naming it);
  and a fixed panel over half the page (refused as covered, untouched). Each
  also types into the search field under the drawer (``bank_type`` shares
  the click), except ``stuck`` and ``partial``.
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
from PyQt6.QtCore import QTimer
from PyQt6.QtWebEngineCore import QWebEngineScript
from PyQt6.QtWidgets import QApplication, QMainWindow, QSplitter, QWidget

RECORD = """<script>
function rec(what, trusted) {
  const log = JSON.parse(localStorage.getItem('log') || '[]');
  log.push([what, trusted]);
  localStorage.setItem('log', JSON.stringify(log));
}
// #1079: what the page can see of WIMI's highlight (a closed shadow root).
new MutationObserver(ms => ms.forEach(m => {
  m.addedNodes.forEach(n => {
    if (n.nodeType === 1 && n.localName === 'wimi-highlight') {
      rec('highlight-added', n.shadowRoot === null && !n.textContent);
    }
  });
  m.removedNodes.forEach(n => {
    if (n.nodeType === 1 && n.localName === 'wimi-highlight') rec('highlight-removed', true);
  });
})).observe(document.documentElement, {childList: true});
</script>"""

SITE = {
    'page1.html': f"""<!doctype html><html><head><title>Page one</title>{RECORD}</head>
<body style="margin:0;font-size:16px">
<h1>Block 3</h1>
<p><a id="next" href="page2.html" onclick="rec('link', event.isTrusted); localStorage.setItem('viewport', innerWidth + 'x' + innerHeight)">Next page</a></p>
<form action="results.html" method="get">
  <label>Search <input id="q" name="q"></label>
  <button>Go</button>
</form>
<script>
document.getElementById('q').addEventListener('keydown', e => rec('key:' + e.key, e.isTrusted));
</script>
</body></html>""",
    'page2.html': f"""<!doctype html><html><head><title>Page two</title>{RECORD}</head>
<body style="margin:0;font-size:16px">
<h1>Question 12</h1>
<button id="submit" onclick="rec('submitted', event.isTrusted)">Submit answers</button>
<button id="rebuild" onclick="const b = document.getElementById('submit'); b.replaceWith(b.cloneNode(true));">Rebuild</button>
<div style="height:3000px"></div>
<p id="bottom">Bottom marker</p>
</body></html>""",
    # #1096: the drawer layout machine B met. A ~385 px menu, below it a
    # transparent full-viewport fixed backdrop whose click closes the menu,
    # and the page's Next button underneath. ?modal=1 adds an aria-modal
    # dialog, ?stuck=1 makes the backdrop ignore clicks, ?partial=1 replaces
    # the drawer with a fixed panel over half the page.
    'drawer.html': f"""<!doctype html><html><head><title>Drawer</title>{RECORD}
<style>
body {{ margin: 0; font-size: 16px; }}
#backdrop {{ position: fixed; inset: 0; z-index: 3; background: transparent; }}
#menu {{ position: fixed; top: 0; left: 0; bottom: 0; width: 385px; z-index: 4;
         background: #eee; overflow: auto; }}
#partial {{ position: fixed; top: 0; right: 0; bottom: 0; width: 50%; z-index: 3;
            background: #ddd; }}
#dialog {{ position: fixed; top: 40px; left: 420px; width: 200px; height: 120px;
           z-index: 5; background: white; }}
main {{ padding: 200px 0 0 450px; }}
</style></head>
<body>
<main>
  <h1>Question 7</h1>
  <button id="next" onclick="rec('next', event.isTrusted)">Next</button>
  <label>Search <input id="q" name="q"></label>
</main>
<div id="backdrop"></div>
<nav id="menu" aria-label="Question menu">
  <button onclick="rec('menu-item', event.isTrusted)">Question 1</button>
  <button onclick="rec('collapse', event.isTrusted)">Collapse menu</button>
</nav>
<script>
const params = new URLSearchParams(location.search);
const backdrop = document.getElementById('backdrop');
const menu = document.getElementById('menu');
backdrop.addEventListener('click', e => {{
  rec('backdrop', e.isTrusted);
  if (!params.get('stuck')) {{ backdrop.remove(); menu.remove(); }}
}});
if (params.get('partial')) {{
  backdrop.remove(); menu.remove();
  const p = document.createElement('div'); p.id = 'partial';
  p.addEventListener('click', e => rec('partial', e.isTrusted));
  document.body.appendChild(p);
}}
if (params.get('modal')) {{
  const d = document.createElement('div');
  d.id = 'dialog'; d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true');
  d.textContent = 'Session paused';
  document.body.appendChild(d);
}}
document.getElementById('q').addEventListener('keydown', e => rec('key:' + e.key, e.isTrusted));
</script>
</body></html>""",
    'results.html': f"""<!doctype html><html><head><title>Results</title>{RECORD}</head>
<body><script>
const q = new URLSearchParams(location.search).get('q') || '';
document.title = 'Results for ' + q;
rec('results:' + q, true);
</script></body></html>""",
}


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

    work = Path(tempfile.mkdtemp())
    site = work / 'site'
    site.mkdir()
    for name, body in SITE.items():
        (site / name).write_text(body, encoding='utf-8')
    (work / 'secret.html').write_text('<p>LOCAL-SECRET</p>', encoding='utf-8')
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'

    data = work / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    seeded = seed_profile(master, 'driver')
    device_id = master.get_device_id()
    db = UserDatabase(seeded.db_path, seeded.user_id, 'driver', device_id=device_id)
    try:
        db.update_device_settings(browser_control_enabled=0 if mode == 'off' else 1)
        if mode == 'unshown':
            db.update_device_settings(bank_page_read_enabled=1)
    finally:
        db.close()
    served = ServedProfile(seeded.user_id, 'driver', seeded.db_path, device_id,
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
    scripts = {'n': 0}

    first = 'page2.html' if mode in ('allow', 'deny', 'timeout', 'stop', 'off') else 'page1.html'
    drawer_query = {'backdrop': '', 'modal': '?modal=1', 'stuck': '?stuck=1',
                    'partial': '?partial=1'}
    if mode in drawer_query:
        first = 'drawer.html' + drawer_query[mode]
    if mode != 'unshown':
        controller.open_pane(f'{base}/{first}')
        loaded = []
        controller._view.loadFinished.connect(loaded.append)
        pump(app, lambda: loaded, 20)
        splitter.setSizes([400, 800])
        pump(app, lambda: False, 0.3)
        if mode != 'shown':
            controller.close_pane()  # the assistant panel has the slot
    pump(app, lambda: False, 0.3)

    if mode in ('dropped', 'misaimed'):
        # #1221: machine B saw one click on a pane never on screen report ok
        # while the page received nothing. Here that loss needs CPU load to
        # happen reliably (27-28 of 30 under eight busy loops, about 1 in 20
        # idle), which a test must not create, and the frame drawn before
        # each click now prevents it. So the two ways a click can fail to
        # land are made at the input boundary instead: nothing reaches the
        # page, or real input reaches it at the wrong place (a point off the
        # view, which Chromium still delivers, to <html>).
        from PyQt6.QtCore import QPointF
        from app import browser_pane_control as bpc
        real_send = bpc.PaneControl._send_click
        if mode == 'dropped':
            bpc.PaneControl._send_click = lambda self, point: None
        else:
            bpc.PaneControl._send_click = (
                lambda self, point: real_send(self, QPointF(-100.0, -100.0)))

    page = controller._view.page()
    real_run = page.runJavaScript

    def counted(*a, **k):
        scripts['n'] += 1
        return real_run(*a, **k)
    page.runJavaScript = counted

    # The student, played on the GUI thread, as the panel's slots run.
    asked = []
    broker = driver.confirmations
    if mode == 'timeout':
        broker.timeout_s = 1.0

    def notify(event):
        if event.get('kind') != 'browser_confirm':
            return
        asked.append(event)
        if mode == 'allow':
            QTimer.singleShot(0, lambda: broker.answer(event['id'], True))
        elif mode in ('deny', 'refs'):
            QTimer.singleShot(0, lambda: broker.answer(event['id'], False))
        elif mode == 'stop':
            QTimer.singleShot(0, broker.stop)
    # Called on the tool's thread; QTimer.singleShot from a thread with no
    # event loop never fires, so hand it to the GUI thread first.
    gui_calls = []
    broker.notify = lambda event: gui_calls.append(event)

    ctx = panel_context(app_data_dir=data, profile_resolver=lambda: served,
                        student_messages=lambda: [], screen=lambda: driver,
                        dev_tools=False)
    mcp = build_panel_server(ctx)
    steps = []

    def call(name, args=None):
        reply = asyncio.run(call_text_in_memory(mcp, name, args or {}))
        steps.append([name, args or {}, json.loads(reply)])

    def script():
        try:
            if mode == 'drive':
                call('bank_navigate', {'url': f'{base}/page1.html'})
                call('bank_find', {'text': 'next page'})
                call('bank_click', {'match': 1})
                call('bank_back')
                call('bank_type', {'text': 'beta blockers', 'label': 'Search'})
                call('bank_press_key', {'key': 'Enter'})
                call('bank_navigate', {'url': f'{base}/page2.html'})
                call('bank_scroll', {'where': 'down', 'pages': 1})
                call('bank_scroll', {'selector': '#bottom'})
                call('bank_reload')
            elif mode == 'refs':
                def ref_of(reply, name):
                    return next(i['ref'] for i in reply['items'] if i['name'] == name)
                call('bank_snapshot')
                link = ref_of(steps[-1][2], 'Next page')
                call('bank_click', {'ref': link})
                call('bank_click', {'ref': link})  # a new page: stale
                call('bank_snapshot')
                old = ref_of(steps[-1][2], 'Submit answers')
                call('bank_snapshot')
                new = ref_of(steps[-1][2], 'Submit answers')
                call('bank_click', {'ref': old})  # an earlier map: stale
                call('bank_click', {'ref': ref_of(steps[-2][2], 'Rebuild')})
                call('bank_click', {'ref': new})  # re-rendered since: stale
                call('bank_snapshot')
                call('bank_click', {'ref': ref_of(steps[-1][2], 'Submit answers')})
            elif mode == 'shown':
                call('bank_type', {'text': 'x', 'label': 'Search'})
                call('bank_click', {'label': 'Next page'})
            elif mode == 'unshown':
                call('bank_navigate', {'url': f'{base}/page1.html'})
                call('bank_snapshot')
                call('bank_click', {'label': 'Next page'})
                call('read_bank_page')
            elif mode in ('dropped', 'misaimed'):
                call('bank_click', {'label': 'Next page'})
                call('bank_find', {'text': 'Block 3'})  # the pane still answers after
            elif mode in ('backdrop', 'modal', 'stuck', 'partial'):
                call('bank_click', {'label': 'Next'})
                if mode in ('backdrop', 'modal'):
                    if mode == 'backdrop':
                        # The menu is gone now; open it again for the typing.
                        call('bank_navigate', {'url': f'{base}/drawer.html'})
                    call('bank_type', {'text': 'q', 'label': 'Search'})
            elif mode == 'refuse':
                call('bank_navigate', {'url': 'javascript:rec("js", false)'})
                call('bank_navigate', {'url': (work / 'secret.html').as_uri()})
            else:
                call('bank_click', {'label': 'Submit answers'})
                if mode == 'stop':
                    call('bank_find', {'text': 'Question'})
        except Exception as exc:  # noqa: BLE001
            steps.append(['error', {}, repr(exc)])

    worker = threading.Thread(target=script, daemon=True)
    worker.start()

    def until_done():
        while gui_calls:
            notify(gui_calls.pop(0))
        return not worker.is_alive()
    pump(app, until_done, 120)

    box = []
    page.runJavaScript("[localStorage.getItem('log'), location.href, document.title, "
                       "localStorage.getItem('viewport')]",
                       QWebEngineScript.ScriptWorldId.MainWorld, box.append)
    pump(app, lambda: box, 5)
    log, href, title, viewport = (box[0] if box else [None, None, None, None])
    print('RESULT ' + json.dumps({
        'mode': mode, 'steps': steps, 'log': json.loads(log or '[]'),
        'href': href, 'title': title, 'scripts': scripts['n'] - 1, 'viewport': viewport,
        'asked': asked, 'pane_hidden': controller.widget().isHidden(),
    }), flush=True)
    controller.teardown()
    pump(app, lambda: False, 0.3)
    app.quit()


if __name__ == '__main__':
    main(sys.argv[1])
