"""Child process for test_browser_pane_clipboard.py. Not a test module.

Builds the real ``BrowserPaneController`` in a bare window, serves one local
page with a Copy button that calls ``navigator.clipboard.writeText``, clicks
it with real mouse events (the clipboard API needs a user gesture), and
prints one ``RESULT`` line as JSON.

``mode`` is ``handler`` (the shipped page) or ``no_handler`` (the page's
permission handler disconnected: the negative control, which must reproduce
the pre-fix hang), or ``link_menu``: select a paragraph, right-click the
link inside it, and report the stock menu and the pane's menu. ``send_menu``
does the same with a selection handler set (#1024), presses *Send selection
to assistant* in the menu the real handler showed, and reports what the
handler received; ``send_menu_unset`` leaves the handler unset (the control).
``send_icons`` selects :data:`RESULTS_PAGE`'s table, presses the same item
and waits for the asynchronous page script (#831 Wave 4); it also reports
Qt's own ``selectedText()`` for that selection, the negative control.
"""
import functools
import http.server
import json
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

import PyQt6.QtWebEngineWidgets  # noqa: F401  (must precede QApplication)
from PyQt6.QtCore import QPointF, Qt, QTimer
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QMainWindow, QSplitter, QWidget

PAGE = b"""<!doctype html><html><body style="margin:0">
<button id="b" style="position:absolute;left:0;top:0;width:120px;height:40px">Copy</button>
<script>
window.r = 'not clicked';
b.onclick = () => { window.r = 'pending';
  navigator.clipboard.writeText('COPIED_BY_THE_SITE').then(
    () => { window.r = 'ok'; }, e => { window.r = 'rejected: ' + e.name; }); };
</script></body></html>"""

LINK_PAGE = b"""<!doctype html><html><body style="margin:0;font-size:20px">
<p id="p" style="position:absolute;left:0;top:0;width:600px">Mitochondria are
<a id="a" href="/elsewhere">organelles</a> found in most cells.</p>
</body></html>"""

# A question bank's results table, shaped like one: the right/wrong result is
# shown ONLY as an icon (an <img alt>, or a <span role="img" aria-label> with
# no text, as icon fonts are), never as text. This is a local fixture written
# for the test; real UWorld, AMBOSS or NBME pages sit behind a login and
# cannot be loaded here, so their exact markup is untested. The OUTSIDE image
# precedes the table and is never selected: it must not be sent. The hidden
# image inside the table must not be sent either.
# Row 4 is shaped like NBME's results grid (measured on machine B): the
# status cell's only label is its title attribute. Row 5 is a tooltip on a
# link around a labelled image: the image's alt must win.
_GIF = 'data:image/gif;base64,R0lGODlhAQABAAAAACw='
RESULTS_PAGE = f"""<!doctype html><html><body style="margin:0;font-size:16px">
<p><img alt="OUTSIDE" src="{_GIF}" width="8" height="8"> Results</p>
<table id="t" style="position:absolute;left:0;top:60px">
<tr><th>#</th><th>Question</th><th>Result</th><th>Subject</th></tr>
<tr><td>1</td><td>Q-40211</td><td><img alt="Correct" src="{_GIF}" width="12" height="12"></td><td>Cardiology</td></tr>
<tr><td>2</td><td>Q-40212</td><td><img alt="Incorrect" src="{_GIF}" width="12" height="12"><img alt="HIDDEN" style="display:none" src="{_GIF}"></td><td>Renal</td></tr>
<tr><td>3</td><td>Q-40213</td><td><span role="img" aria-label="Correct" class="icon-check"></span></td><td>Pulmonology</td></tr>
<tr><td>4</td><td>Q-40214</td><td><div title="Incorrect"><div aria-hidden="true"></div><i><svg role="image" viewBox="0 0 12 12" width="12" height="12"><path d="M0 0h12v12H0z"/></svg></i></div></td><td>Neurology</td></tr>
<tr><td>5</td><td>Q-40215</td><td><a href="#" title="Open question"><img alt="Correct" src="{_GIF}" width="12" height="12"></a></td><td>Endocrine</td></tr>
</table></body></html>""".encode()


def main(mode: str) -> None:
    app = QApplication(sys.argv[:1])
    from app.browser_pane import BrowserPaneController

    site = Path(tempfile.mkdtemp())
    (site / 'copy.html').write_bytes(PAGE)
    (site / 'link.html').write_bytes(LINK_PAGE)
    (site / 'results.html').write_bytes(RESULTS_PAGE)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    menu_mode = mode in ('link_menu', 'send_menu', 'send_menu_unset', 'send_icons')
    name = ('results.html' if mode == 'send_icons'
            else 'link.html' if menu_mode else 'copy.html')
    url = f'http://127.0.0.1:{server.server_port}/{name}'

    window = QMainWindow()
    window.resize(1200, 800)
    splitter = QSplitter(window)
    splitter.addWidget(QWidget())
    window.setCentralWidget(splitter)
    window.show()
    controller = BrowserPaneController(
        window, run_js_in_app=lambda s: None, app_data_dir=tempfile.mkdtemp())
    controller.attach_to_splitter(splitter)
    controller.open_pane(url)
    received = []
    if mode in ('send_menu', 'send_icons'):
        # Set after the first tab exists: the open tab must get it too.
        controller.set_selection_handler(received.append)

    def view():
        return controller._view

    def finish(state):
        print('RESULT ' + json.dumps({
            'mode': mode, 'page': state, 'clipboard': QApplication.clipboard().text(),
        }), flush=True)
        controller.teardown()
        QTimer.singleShot(300, app.quit)

    def click():
        page = view().page()
        if mode == 'no_handler':
            page.permissionRequested.disconnect(page._on_permission_requested)
        QApplication.clipboard().setText('SENTINEL')
        target = view().focusProxy() or view()
        point = QPointF(60, 20)
        for kind, buttons in (
            (QMouseEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
            (QMouseEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
        ):
            QApplication.sendEvent(target, QMouseEvent(
                kind, point, point, Qt.MouseButton.LeftButton, buttons,
                Qt.KeyboardModifier.NoModifier))
        QTimer.singleShot(2000, lambda: view().page().runJavaScript('window.r', finish))

    def link_menu():
        page = view().page()
        if mode == 'send_icons':
            page.runJavaScript(
                "(()=>{const r=document.createRange();r.selectNode(document.getElementById('t'));"
                "const s=getSelection();s.removeAllRanges();s.addRange(r);"
                "const b=document.querySelector('#t td').getBoundingClientRect();"
                "return [b.x+3,b.y+3]})()",
                right_click)
            return
        page.runJavaScript(
            "(()=>{const r=document.createRange();r.selectNodeContents(document.getElementById('p'));"
            "const s=getSelection();s.removeAllRanges();s.addRange(r);"
            "const b=document.getElementById('a').getBoundingClientRect();return [b.x+5,b.y+5]})()",
            right_click)

    def right_click(xy):
        target = view().focusProxy() or view()
        point = QPointF(xy[0], xy[1])
        for kind, buttons in (
            (QMouseEvent.Type.MouseButtonPress, Qt.MouseButton.RightButton),
            (QMouseEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
        ):
            QApplication.sendEvent(target, QMouseEvent(
                kind, point, point, Qt.MouseButton.RightButton, buttons,
                Qt.KeyboardModifier.NoModifier))
        QTimer.singleShot(600, report_menu)

    def report_menu():
        import gc
        from PyQt6.QtWebEngineCore import QWebEnginePage
        gc.collect()   # a menu nothing references must not survive this
        popup = QApplication.activePopupWidget()
        shown = popup is not None and popup.isVisible()
        shown_actions = [a.text() for a in popup.actions()] if shown else []
        menu_text = view().menu_selection_text()
        if shown:
            for action in popup.actions():
                if action.text() == 'Send selection to WIMI':
                    action.trigger()
        if popup is not None:
            popup.close()
        if mode == 'send_icons':
            QTimer.singleShot(0, lambda: wait_for_received(shown, shown_actions))
            return
        if mode == 'send_menu':
            # Since #831 Wave 4 the press asks the page first and hands the
            # text over in a callback: wait for it.
            wait_then(lambda: report_rest(shown, shown_actions, menu_text))
            return
        report_rest(shown, shown_actions, menu_text)

    def wait_then(then, tries=[0]):
        tries[0] += 1
        if not received and tries[0] < 50:
            QTimer.singleShot(100, lambda: wait_then(then))
        else:
            then()

    def report_rest(shown, shown_actions, menu_text):
        from PyQt6.QtWebEngineCore import QWebEnginePage
        request = view().lastContextMenuRequest()
        copy = view().pageAction(QWebEnginePage.WebAction.Copy)
        stock = view().createStandardContextMenu()
        ours = view().build_context_menu()
        print('RESULT ' + json.dumps({
            'mode': mode,
            'on_link': bool(request and request.linkUrl().toString()),
            'has_selection': view().hasSelection(),
            'stock_has_copy': copy in stock.actions(),
            'pane_has_copy': copy in ours.actions(),
            'pane_first_is_copy': bool(ours.actions()) and ours.actions()[0] is copy,
            'menu_shown': shown,
            'shown_first': shown_actions[0] if shown_actions else None,
            'shown': shown_actions,
            'received': received,
            'menu_text': menu_text,
        }), flush=True)
        controller.teardown()
        QTimer.singleShot(300, app.quit)

    def wait_for_received(shown, shown_actions):
        # The page script answers asynchronously: wait for the handler.
        wait_then(lambda: report_icons(shown, shown_actions))

    def report_icons(shown, shown_actions):
        print('RESULT ' + json.dumps({
            'mode': mode,
            'has_selection': view().hasSelection(),
            'qt_selected_text': view().selectedText(),
            'menu_shown': shown,
            'shown': shown_actions,
            'received': received,
        }), flush=True)
        controller.teardown()
        QTimer.singleShot(300, app.quit)

    def wait_for_load(tries=[0]):
        tries[0] += 1
        if view() is not None and view().page().url().toString() == url:
            QTimer.singleShot(1200, link_menu if menu_mode else click)
        elif tries[0] < 100:
            QTimer.singleShot(200, wait_for_load)

    QTimer.singleShot(500, wait_for_load)
    QTimer.singleShot(60_000, app.quit)
    app.exec()


if __name__ == '__main__':
    main(sys.argv[1])
