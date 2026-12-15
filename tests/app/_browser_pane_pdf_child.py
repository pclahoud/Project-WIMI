"""Child process for test_browser_pane_pdf.py (#1028). Not a test module.

Builds the real ``BrowserPaneController`` in a bare window, serves a few
files from a local ``http.server``, runs one scenario named on the command
line, and prints one ``RESULT`` line as JSON.

The parent points ``HOME``, ``TMPDIR`` and ``XDG_CONFIG_HOME`` into a scratch
folder before this starts, so Qt's download folder and every temporary file
land somewhere the scenario can search afterwards. ``argv[2]`` is that
scratch folder. Every file the server hands out carries a marker string, so
"no file was written" is a search for the marker, with a planted control file
proving the search can find one.

The window is 1000 pixels wide with the pane as its only widget, so the PDF
viewer's toolbar sits where the #1028 probes measured it: Save at x=895 and
Print at x=931, 27 pixels down.
"""
import http.server
import json
import os
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

import PyQt6.QtWebEngineWidgets  # noqa: F401  (must precede QApplication)
from PyQt6.QtCore import QEventLoop, QPoint, Qt, QTimer, QUrl
from PyQt6.QtGui import QFont, QPageSize, QPainter, QPdfWriter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMainWindow, QSplitter

VIEW_WIDTH = 1000
SAVE_X, PRINT_X, TOOLBAR_Y = 895, 931, 27
PDF_TEXT = 'Hypertension leads to nephrosclerosis.'


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(int(ms), loop.quit)
    loop.exec()


def wait_until(pred, timeout_ms=10000, step=50):
    start = time.time()
    while (time.time() - start) * 1000 < timeout_ms:
        if pred():
            return True
        spin(step)
    return bool(pred())


def js(page, expr, world=0, timeout_ms=4000):
    out = []
    page.runJavaScript(expr, world, out.append)
    wait_until(lambda: out, timeout_ms)
    return out[0] if out else None


def make_pdf(path: Path, marker: str) -> None:
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    painter = QPainter(writer)
    font = QFont('DejaVu Sans')
    font.setPointSize(24)
    painter.setFont(font)
    painter.drawText(300, 1200, PDF_TEXT)
    painter.drawText(300, 2400, 'Second line PROBE-TEXT-42.')
    painter.end()
    # A trailing comment after %%EOF: readers ignore it, and it makes every
    # copy of these bytes findable on disk.
    with open(path, 'ab') as fh:
        fh.write(f'\n%{marker}\n'.encode())


def scan(roots, marker: str):
    """Every file under ``roots`` whose bytes contain ``marker``."""
    needle = marker.encode()
    hits = []
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                fp = os.path.join(dirpath, name)
                try:
                    if os.path.islink(fp) or os.path.getsize(fp) > 50_000_000:
                        continue
                    with open(fp, 'rb') as fh:
                        if needle in fh.read():
                            hits.append(fp)
                except OSError:
                    pass
    return hits


#: Chromium's name for the temporary file a download starts with (POSIX
#: mkstemp template; measured on macOS, #1039).
CHROMIUM_TEMP_PREFIX = '.org.chromium.Chromium.'


class Watch(threading.Thread):
    """Lists folders as fast as it can while an action runs (#1039).

    A cancelled download's temporary file lives for milliseconds, so a look
    at the folder afterwards sees nothing; that is how #1028's checks missed
    it. Records every new name seen in each folder, with the largest size
    seen, and what is still new once the action is over. Hidden files are
    included (``os.scandir`` lists dot files).
    """

    def __init__(self, folders):
        super().__init__(daemon=True)
        self.folders = [str(f) for f in folders]
        self.before = {f: set(self._names(f)) for f in self.folders}
        self.seen = {f: {} for f in self.folders}
        self.passes = 0
        self._done = threading.Event()

    @staticmethod
    def _names(folder):
        try:
            return {e.name: e for e in os.scandir(folder)}
        except OSError:
            return {}

    def run(self):
        while not self._done.is_set():
            for folder in self.folders:
                for name, entry in self._names(folder).items():
                    if name in self.before[folder]:
                        continue
                    try:
                        size = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        size = -1
                    old = self.seen[folder].get(name, -1)
                    self.seen[folder][name] = max(old, size)
            self.passes += 1

    def finish(self):
        self._done.set()
        self.join(5)
        return {f: dict(names) for f, names in self.seen.items()}

    def left_behind(self):
        """Names in each folder now that were not there when it started."""
        return {f: sorted(set(self._names(f)) - self.before[f]) for f in self.folders}


class Site:
    """The http.server the scenarios browse."""

    def __init__(self, www: Path, marker: str, secret_file: Path):
        self.www = www
        self.marker = marker
        self.secret_file = secret_file
        self.log = []
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                site.log.append(self.path)
                path = self.path.split('?')[0]
                cookie = self.headers.get('Cookie') or ''
                pdf = (site.www / 'doc.pdf').read_bytes()
                if path == '/doc.pdf':
                    self._send(pdf, 'application/pdf')
                elif path.endswith('-attach.pdf'):
                    self._send(pdf, 'application/pdf', {
                        'Content-Disposition': 'attachment; filename="attach.pdf"'})
                elif path.endswith('-auth.pdf'):
                    if 'sid=signed-in' not in cookie:
                        self._send(b'<html>Please sign in</html>', 'text/html', code=403)
                    else:
                        self._send(pdf, 'application/pdf', {
                            'Content-Disposition': 'attachment; filename="auth.pdf"'})
                elif path.endswith('.zip'):
                    self._send((site.www / 'file.zip').read_bytes(), 'application/zip')
                elif path == '/redirect-to-file':
                    self.send_response(302)
                    self.send_header('Location', QUrl.fromLocalFile(
                        str(site.secret_file)).toString())
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                elif path.startswith('/page/'):
                    fp = site.www / path[len('/page/'):]
                    if fp.is_file():
                        self._send(fp.read_bytes(), 'text/html',
                                   {'Set-Cookie': 'sid=signed-in; Path=/'})
                    else:
                        self.send_error(404)
                else:
                    self.send_error(404)

            def _send(self, body, ctype, extra=None, code=200):
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'


def main(mode: str, scratch: str) -> None:
    scratch = Path(scratch)
    app = QApplication(sys.argv[:1])
    from app import browser_pane
    from app.browser_pane import BrowserPaneController

    marker = 'WIMI1028-' + uuid.uuid4().hex
    tag = 'wimi1028-' + uuid.uuid4().hex[:12]
    www = scratch / 'www'
    local = scratch / 'local'
    site_dir = local / 'site'
    files_dir = site_dir / 'page_files'
    for d in (www, files_dir / 'sub'):
        d.mkdir(parents=True, exist_ok=True)
    make_pdf(www / 'doc.pdf', marker)
    with zipfile.ZipFile(www / 'file.zip', 'w') as z:
        z.writestr('a.txt', marker)

    # A saved web page and its folder, with files outside it to reach for.
    (local / 'secret.txt').write_text('OUTSIDE-SECRET')
    (local / 'secret.html').write_text('<body>OUTSIDE-FRAME</body>')
    (local / 'secret.css').write_text('body { color: rgb(9, 8, 7); }')
    (local / 'secret.js').write_text('window.__out_js = true;')
    (local / 'notes.txt').write_text('not a pdf')
    png = bytes.fromhex(
        '89504e470d0a1a0a0000000d4948445200000005000000050806000000'
        '8d6f26e50000001049444154789c63f8cfc0c0f09f81813e00b8e30fef'
        'c35a71fe0000000049454e44ae426082')
    (local / 'secret.png').write_bytes(png)
    (files_dir / 'in.png').write_bytes(png)
    (files_dir / 'data.txt').write_text('INSIDE-TEXT')
    (files_dir / 'in.css').write_text('body { background-color: rgb(1, 2, 3); }')
    (files_dir / 'in.js').write_text('window.__in_js = true;')
    (files_dir / 'sub' / 'frame.html').write_text('<body>INSIDE-FRAME</body>')
    link = files_dir / 'link.txt'
    symlink_made = link.exists()
    if not symlink_made:
        try:
            os.symlink(local / 'secret.txt', link)
            symlink_made = True
        except OSError:
            # Windows without Developer Mode (#1059). Dying here used to
            # skip every real-Qt test as "QtWebEngine would not start".
            pass
    make_pdf(site_dir / 'notes.pdf', marker + '-local')
    (site_dir / 'page.html').write_text(LOCAL_PAGE)

    secret = local / 'secret.txt'
    site = Site(www, marker, secret)
    (www / 'links.html').write_text(
        f'<!doctype html><html><body><h1>links</h1>'
        f'<a id="attach" href="/{tag}-attach.pdf">attachment</a> '
        f'<a id="auth" href="/{tag}-auth.pdf">signed-in attachment</a> '
        f'<a id="zip" href="/{tag}.zip">zip</a> '
        f'<a id="file" href="{QUrl.fromLocalFile(str(secret)).toString()}">file</a>'
        f'</body></html>')
    (www / 'printme.html').write_text('<html><body><p>print me</p></body></html>')

    # The folder Chromium puts a download's temp file in: the system
    # Downloads location, which is what a fresh profile reports (#1039). On
    # Linux the parent points it into the scratch HOME; on macOS QStandardPaths
    # ignores HOME, so this is the developer's real ~/Downloads (a known limit
    # of the test, see test_browser_pane_pdf.py). Made to exist, as it does on
    # a real machine, so Chromium writes there rather than falling back.
    from PyQt6.QtWebEngineCore import QWebEngineProfile
    default_downloads = Path(QWebEngineProfile().downloadPath())
    default_downloads.mkdir(parents=True, exist_ok=True)

    window = QMainWindow()
    window.resize(VIEW_WIDTH, 900)
    splitter = QSplitter(window)
    window.setCentralWidget(splitter)
    window.show()
    app_data = scratch / 'appdata'
    if mode == 'confine_control':
        # The control: no confinement at all. The same page must then read
        # outside its folder, or the confinement run below proves nothing.
        browser_pane._LocalConfinement.interceptRequest = lambda self, info: None
    controller = BrowserPaneController(
        window, run_js_in_app=lambda s: None, app_data_dir=str(app_data))
    controller.attach_to_splitter(splitter)
    result = {'mode': mode, 'symlink_made': symlink_made}
    plant = None
    if mode.endswith('_control'):
        # #1039's control for the left-behind check: a file named like
        # Chromium's temp file is planted in a watched folder during the
        # action and not removed, so the check must report it. Planted in the
        # scratch HOME, never in a real ~/Downloads.
        plant = scratch / 'home' / (CHROMIUM_TEMP_PREFIX + 'WIMICONTROL')
        mode = mode[:-len('_control')]
    watched_folders = {'default_downloads': default_downloads,
                       'tmp': scratch / 'tmp', 'home': scratch / 'home'}
    watch = Watch(watched_folders.values())
    result.update({
        'default_downloads': str(default_downloads),
        'default_downloads_in_scratch': str(default_downloads.resolve()).startswith(
            str(scratch.resolve()) + os.sep),
        'profile_download_path': controller._profile.downloadPath(),
    })

    def watched():
        if plant is not None:
            plant.write_bytes(b'planted')
        spin(300)
        seen = watch.finish()
        left = watch.left_behind()
        result['watch_passes'] = watch.passes
        for key, folder in watched_folders.items():
            result[f'seen_in_{key}'] = seen[str(folder)]
            result[f'left_in_{key}'] = left[str(folder)]

    def view():
        return controller._view

    def has_pdf_embed(page):
        return js(page, "!!document.querySelector('embed[type=\"application/pdf\"]')")

    def load(url, timeout_ms=10000):
        done = []
        view().page().loadFinished.connect(done.append)
        controller.open_pane(url)
        wait_until(lambda: done, timeout_ms)
        spin(1500)
        return done

    def scan_result():
        roots = [str(scratch / 'home'), str(scratch / 'tmp'), str(app_data)]
        hits = scan(roots, marker)
        # Planted control: the search must find a file that is there.
        control = scratch / 'home' / 'control-plant.bin'
        control.write_bytes(b'x' + marker.encode() + b'x')
        found_control = str(control) in scan([str(scratch / 'home')], marker)
        control.unlink()
        real_downloads = Path(os.environ.get('WIMI_REAL_HOME', '/nonexistent')) / 'Downloads'
        stray = []
        for folder in (real_downloads, Path('/tmp')):
            try:
                stray += [str(p) for p in folder.iterdir() if tag in p.name]
            except OSError:
                pass
        profile_dir = str(app_data / 'browser_pane')
        return {
            'hits_outside_profile': [h for h in hits if not h.startswith(profile_dir)],
            'hits_in_profile': [h for h in hits if h.startswith(profile_dir)],
            'scan_control_found': found_control,
            'stray_named_files': stray,
        }

    if mode in ('render_remote', 'render_remote_no_viewer'):
        if mode == 'render_remote_no_viewer':
            from PyQt6.QtWebEngineCore import QWebEngineSettings as S
            s = controller._profile.settings()
            s.setAttribute(S.WebAttribute.PluginsEnabled, False)
            s.setAttribute(S.WebAttribute.PdfViewerEnabled, False)
        load(site.base + '/doc.pdf')
        page = view().page()
        result.update({
            'url': view().url().toString(),
            'embed': has_pdf_embed(page),
            'pdf_viewer_enabled': js(page, 'navigator.pdfViewerEnabled'),
            'plugins': js(page, 'navigator.plugins.length'),
            'refused': list(controller.refused_downloads),
            'notice': controller.get_status().get('notice'),
        })

    elif mode == 'render_local':
        controller.open_pane('')
        done = []
        controller.open_local_file(str(site_dir / 'notes.pdf'))
        view().page().loadFinished.connect(done.append)
        wait_until(lambda: done, 10000)
        spin(1500)
        status = controller.get_status()
        result.update({
            'url': status['url'], 'local': status['local'],
            'embed': has_pdf_embed(view().page()),
            'off_the_record': view().page().profile().isOffTheRecord(),
            'tab_count': status['tab_count'],
        })

    elif mode in ('zip', 'attach', 'attach_auth'):
        load(site.base + '/page/links.html')
        link_id = {'zip': 'zip', 'attach': 'attach', 'attach_auth': 'auth'}[mode]
        before_tabs = controller.get_status()['tab_count']
        watch.start()
        js(view().page(), f"document.getElementById('{link_id}').click(); 1")
        wait_until(lambda: controller.refused_downloads, 8000)
        if mode != 'zip':
            wait_until(lambda: (controller.last_pdf or {}).get('state') in ('ok', 'error'), 15000)
            spin(2500)
        status = controller.get_status()
        result.update({
            'refused': list(controller.refused_downloads),
            'notice': status.get('notice'),
            'last_pdf': controller.last_pdf,
            'tabs_before': before_tabs,
            'tab_count': status['tab_count'],
            'url': status['url'],
            'embed': has_pdf_embed(view().page()),
            'tab_text': controller._tabs.tabText(controller._tabs.currentIndex()),
            'server_log': list(site.log),
        })
        watched()
        result.update(scan_result())

    elif mode == 'save':
        load(site.base + '/doc.pdf')
        result['view_width'] = view().width()
        target = view().focusProxy() or view()
        watch.start()
        QTest.mouseClick(target, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, QPoint(SAVE_X, TOOLBAR_Y))
        wait_until(lambda: controller.refused_downloads, 6000)
        spin(1500)
        status = controller.get_status()
        result.update({
            'embed': True,
            'refused': list(controller.refused_downloads),
            'notice': status.get('notice'),
            'last_pdf': controller.last_pdf,
            'tab_count': status['tab_count'],
        })
        watched()
        result.update(scan_result())

    elif mode in ('print_viewer', 'print_html'):
        asked = []
        out_pdf = scratch / 'printed.pdf'

        def fake_ask(printer, v):
            from PyQt6.QtPrintSupport import QPrinter
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(str(out_pdf))
            asked.append(v is view())
            return True

        controller._ask_print = fake_ask
        finished = []
        if mode == 'print_viewer':
            load(site.base + '/doc.pdf')
            view().printFinished.connect(finished.append)
            target = view().focusProxy() or view()
            QTest.mouseClick(target, Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier, QPoint(PRINT_X, TOOLBAR_Y))
        else:
            load(site.base + '/page/printme.html')
            view().printFinished.connect(finished.append)
            js(view().page(), 'window.print(); 1')
        wait_until(lambda: finished, 15000)
        result.update({
            'view_width': view().width(),
            'asked': asked, 'finished': finished,
            'printed_bytes': out_pdf.stat().st_size if out_pdf.exists() else 0,
            'refused': list(controller.refused_downloads),
        })

    elif mode == 'send_pdf':
        received = []
        controller.set_selection_handler(received.append)
        load(site.base + '/doc.pdf')
        target = view().focusProxy() or view()
        QTest.mouseClick(target, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, QPoint(600, 500))
        spin(500)
        QTest.keyClick(target, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        spin(800)
        QApplication.clipboard().setText('SENTINEL')
        has_selection = view().hasSelection()

        def press(pick):
            QTest.mouseClick(target, Qt.MouseButton.RightButton,
                             Qt.KeyboardModifier.NoModifier, QPoint(500, 141))
            wait_until(lambda: QApplication.activePopupWidget() is not None, 4000)
            spin(300)
            popup = QApplication.activePopupWidget()
            shown = [a.text() for a in popup.actions()] if popup is not None else []
            if popup is not None:
                for action in popup.actions():
                    if pick(action):
                        action.trigger()
                        break
                popup.close()
            spin(500)
            return shown

        shown = press(lambda a: a.text() == 'Send selection to WIMI')
        copy_shown = press(lambda a: a.text().replace('&', '') == 'Copy')
        wait_until(lambda: QApplication.clipboard().text() != 'SENTINEL', 3000)
        result.update({
            'copy_shown': copy_shown,
            'has_selection': has_selection,
            'shown': shown,
            'received': received,
            'clipboard': QApplication.clipboard().text(),
        })

    elif mode == 'refuse':
        load(site.base + '/page/printme.html')
        before = controller.get_status()
        controller.open_address(QUrl.fromLocalFile(str(local / 'notes.txt')).toString())
        spin(800)
        after_txt = controller.get_status()
        controller._note_bar.hide()
        controller.open_address(QUrl.fromLocalFile(str(local / 'missing.pdf')).toString())
        spin(300)
        after_missing = controller.get_status()
        controller._note_bar.hide()
        # Through the address bar itself, as the student types it.
        controller._url_bar.setText(QUrl.fromLocalFile(str(secret)).toString())
        controller._navigate()
        spin(800)
        after_bar = controller.get_status()
        # The positive control: an .html file by the same route opens.
        controller._note_bar.hide()
        controller._url_bar.setText(QUrl.fromLocalFile(str(site_dir / 'page.html')).toString())
        controller._navigate()
        spin(2000)
        after_html = controller.get_status()
        result.update({
            'before': before, 'after_txt': after_txt,
            'after_missing': after_missing, 'after_bar': after_bar,
            'after_html': after_html,
        })

    elif mode in ('confine', 'confine_control'):
        controller.open_pane('')
        done = []
        controller.open_local_file(str(site_dir / 'page.html'))
        view().page().loadFinished.connect(done.append)
        wait_until(lambda: done, 10000)
        page = view().page()
        wait_until(lambda: (js(page, 'window.R ? Object.keys(window.R).length : 0') or 0) >= 13,
                   8000)
        spin(500)
        result['R'] = json.loads(js(page, 'JSON.stringify(window.R || {})') or '{}')
        navs = {}
        for name, target in (('nav_out', '../secret.txt'),
                             ('nav_in', 'page_files/sub/frame.html')):
            controller.open_local_file(str(site_dir / 'page.html'))
            v = view()
            fin = []
            v.page().loadFinished.connect(fin.append)
            wait_until(lambda: fin, 8000)
            fin.clear()
            js(v.page(), f'location.href = {json.dumps(target)}; 1')
            wait_until(lambda: fin, 6000)
            spin(800)
            navs[name] = {
                'url': v.url().toString(),
                'body': js(v.page(), 'document.body ? document.body.innerText.slice(0, 80) : ""'),
            }
        result['navs'] = navs
        result['local'] = controller.get_status()['local']

    elif mode == 'remote_to_file':
        secret_url = QUrl.fromLocalFile(str(secret)).toString()
        load(site.base + '/page/links.html')
        page = view().page()
        probe = f"""(function () {{
          window.R = {{}};
          var u = {json.dumps(secret_url)};
          var img = new Image(); img.onload = function () {{ R.img = 'loaded'; }};
          img.onerror = function () {{ R.img = 'error'; }}; img.src = {json.dumps(
              QUrl.fromLocalFile(str(local / 'secret.png')).toString())};
          fetch(u).then(function (r) {{ return r.text(); }})
            .then(function (t) {{ R.fetch = 'ok:' + t; }})
            .catch(function (e) {{ R.fetch = 'reject'; }});
          var x = new XMLHttpRequest();
          try {{ x.open('GET', u); x.onload = function () {{ R.xhr = 'ok:' + x.responseText; }};
            x.onerror = function () {{ R.xhr = 'error'; }}; x.send(); }}
          catch (e) {{ R.xhr = 'throw'; }}
          var f = document.createElement('iframe'); f.src = u; document.body.appendChild(f);
          var e = document.createElement('embed'); e.src = u; document.body.appendChild(e);
          setTimeout(function () {{
            try {{ var d = f.contentDocument; R.iframe = d && d.body ? d.body.innerText : 'null'; }}
            catch (err) {{ R.iframe = 'throw'; }}
          }}, 1500);
          return 1;
        }})()"""
        js(page, probe)
        wait_until(lambda: js(page, "window.R && 'iframe' in R && 'fetch' in R"), 6000)
        result['subresources'] = json.loads(js(page, 'JSON.stringify(R)') or '{}')
        attempts = {}
        for name, script in (
                ('location', f'location.href = {json.dumps(secret_url)}; 1'),
                ('link_click', "document.getElementById('file').click(); 1"),
                ('window_open', f'window.open({json.dumps(secret_url)}); 1'),
                ('redirect', "location.href = '/redirect-to-file'; 1")):
            load(site.base + '/page/links.html')
            js(view().page(), script)
            spin(2000)
            status = controller.get_status()
            attempts[name] = {
                'url': status['url'], 'local': status['local'],
                'tab_count': status['tab_count'],
                'body': js(view().page(),
                           'document.body ? document.body.innerText.slice(0, 80) : ""'),
            }
            # Close any extra tab a popup opened, so each attempt starts alike.
            while controller._tabs.count() > 1:
                controller._close_tab(controller._tabs.count() - 1)
                spin(200)
        result['attempts'] = attempts
        # The positive control: the student's own route reads the same file.
        controller.open_local_file(str(secret).replace('.txt', '.html'))
        spin(2000)
        result['control_body'] = js(view().page(), 'document.body.innerText')

    print('RESULT ' + json.dumps(result), flush=True)
    controller.teardown()
    QTimer.singleShot(300, app.quit)
    app.exec()


LOCAL_PAGE = """<!doctype html><html><head><title>local</title>
<link rel="stylesheet" href="page_files/in.css">
<link rel="stylesheet" href="../secret.css">
<script src="page_files/in.js"></script>
<script src="../secret.js"></script>
</head><body>
<img id="iin" src="page_files/in.png"><img id="iout" src="../secret.png">
<iframe id="fin" src="page_files/sub/frame.html"></iframe>
<iframe id="fout" src="../secret.html"></iframe>
<script>
window.R = {};
function done(k, v) { R[k] = v; }
function xhr(k, u) { try { var x = new XMLHttpRequest(); x.open('GET', u);
  x.onload = () => done(k, 'ok:' + x.responseText.trim()); x.onerror = () => done(k, 'error');
  x.send(); } catch (e) { done(k, 'throw:' + e); } }
function fet(k, u) { fetch(u).then(r => r.text()).then(t => done(k, 'ok:' + t.trim()))
  .catch(e => done(k, 'reject')); }
xhr('xhr_in', 'page_files/data.txt'); xhr('xhr_out', '../secret.txt');
xhr('xhr_symlink', 'page_files/link.txt');
fet('fetch_in', 'page_files/data.txt'); fet('fetch_out', '../secret.txt');
window.addEventListener('load', () => {
  done('img_in', document.getElementById('iin').naturalWidth);
  done('img_out', document.getElementById('iout').naturalWidth);
  done('css_in', getComputedStyle(document.body).backgroundColor);
  done('css_out', getComputedStyle(document.body).color);
  done('script_in', !!window.__in_js); done('script_out', !!window.__out_js);
  function fr(id) { try { var d = document.getElementById(id).contentDocument;
    return d ? (d.body ? d.body.innerText.trim() : 'nobody') : 'null'; }
    catch (e) { return 'throw'; } }
  done('iframe_in', fr('fin')); done('iframe_out', fr('fout'));
});
</script></body></html>"""


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
