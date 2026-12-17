"""Child process for test_browser_pane_touch_stop.py (#1102 Wave 2). Not a test module.

Builds the real ``BrowserPaneController`` in a bare window beside a stand-in
for the app's view, serves one page from 127.0.0.1, and runs a sequence of
phases against the pane's :class:`app.browser_pane.PaneTouchWatcher`. Each
phase records what the watcher fired, what the page's own scripts saw, and
(through a second application event filter installed for the whole run)
every mouse and key event Qt delivered to a widget in the pane, with whether
the assistant's synthetic span was open at that moment and whether Qt
called the event spontaneous. Prints one ``RESULT`` JSON line.

The student is played through ``QTest`` on the window's ``QWindow``, which
goes in through ``QWindowSystemInterface``, the path a real mouse and
keyboard take: Qt picks the widget under the point (or with the focus)
itself, as it would for a press on the screen. A wheel has no such ``QTest``
entry, so the student's wheel is a ``QWheelEvent`` sent to the view's
focus proxy outside the assistant's span.

Usage: ``_browser_pane_touch_child.py [mutant]`` -- no argument runs the
shipped code. The mutants exist only so the test file can show each of its
assertions failing for the reason it names.
"""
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
from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWebEngineCore import QWebEngineScript
from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow, QSplitter

PAGE = """<!doctype html><html><head><title>Touch</title></head>
<body style="margin:0;font-size:16px">
<button id="btn" style="position:absolute;left:40px;top:40px;width:200px;height:60px">Next</button>
<input id="q" style="position:absolute;left:40px;top:140px;width:300px;height:30px">
<div id="blank" style="position:absolute;left:40px;top:220px;width:300px;height:200px"></div>
<div style="height:4000px"></div>
<script>
window.seen = [];
document.getElementById('btn').addEventListener('click', e => seen.push(['click', e.isTrusted]));
document.getElementById('blank').addEventListener('mousedown', e => seen.push(['blank', e.isTrusted]));
document.getElementById('q').addEventListener('keydown', e => seen.push(['key:' + e.key, e.isTrusted]));
</script>
</body></html>"""

_RECORDED = {
    QEvent.Type.MouseButtonPress: 'press',
    QEvent.Type.MouseButtonRelease: 'release',
    QEvent.Type.MouseButtonDblClick: 'dblclick',
    QEvent.Type.KeyPress: 'keypress',
    QEvent.Type.KeyRelease: 'keyrelease',
    QEvent.Type.Wheel: 'wheel',
}


def pump(app, until, timeout_s=20.0):
    end = time.monotonic() + timeout_s
    while not until() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return until()


def apply_mutant(name: str) -> None:
    """Break one thing, so the test can show an assertion catching it."""
    import app.browser_pane as bp
    import app.browser_pane_control as bpc
    from contextlib import nullcontext

    if name == 'no_click_flag':
        # The click sent without the assistant's span.
        real = bpc.PaneControl._send_click

        def send_click(self, point):
            saved = bpc.synthetic_input
            bpc.synthetic_input = nullcontext
            try:
                real(self, point)
            finally:
                bpc.synthetic_input = saved
        bpc.PaneControl._send_click = send_click
    elif name == 'no_key_flag':
        real = bpc.PaneControl._key

        def key(self, *a, **k):
            saved = bpc.synthetic_input
            bpc.synthetic_input = nullcontext
            try:
                real(self, *a, **k)
            finally:
                bpc.synthetic_input = saved
        bpc.PaneControl._key = key
    elif name == 'post_event':
        # The assistant's click queued rather than sent: delivered after the
        # span has closed.
        from PyQt6.QtCore import QEvent as E
        from PyQt6.QtGui import QMouseEvent

        def send_click(self, point):
            target = self._target_widget()
            left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
            for kind, button, buttons in ((E.Type.MouseMove, none, none),
                                          (E.Type.MouseButtonPress, left, left),
                                          (E.Type.MouseButtonRelease, left, none)):
                with bpc.synthetic_input():
                    QApplication.postEvent(target, QMouseEvent(
                        kind, point, point, button, buttons,
                        Qt.KeyboardModifier.NoModifier))
        bpc.PaneControl._send_click = send_click
    elif name == 'blind':
        # A filter that never fires.
        bp.PaneTouchWatcher.TOUCH_KINDS = {}
    elif name == 'no_exclude':
        real_init = bp.PaneTouchWatcher.__init__

        def init(self, root, exclude=(), parent=None):
            real_init(self, root, (), parent)
        bp.PaneTouchWatcher.__init__ = init
    elif name == 'no_scope':
        bp.PaneTouchWatcher._in_pane = lambda self, widget: True
    elif name == 'no_latch':
        bp.PaneTouchWatcher.disarm = lambda self: None
    elif name == 'no_abort':
        bp.BrowserPaneController._on_student_touch = lambda self, kind: None
    elif name == 'keys_any':
        # Key events judged whether Qt calls them spontaneous or not.
        real_filter = bp.PaneTouchWatcher.eventFilter

        class Spontaneous:
            def __init__(self, event):
                self._event = event

            def spontaneous(self):
                return True

            def __getattr__(self, attr):
                return getattr(self._event, attr)

        bp.PaneTouchWatcher.eventFilter = (
            lambda self, obj, event: real_filter(self, obj, Spontaneous(event)))
    elif name == 'eats':
        real_filter = bp.PaneTouchWatcher.eventFilter

        def eats(self, obj, event):
            was = self._armed
            real_filter(self, obj, event)
            return bool(was and not self._armed)
        bp.PaneTouchWatcher.eventFilter = eats
    elif name:
        raise SystemExit(f'unknown mutant {name!r}')


def main(mutant: str) -> None:
    app = QApplication(sys.argv[:1])
    apply_mutant(mutant)
    from app.browser_pane import BrowserPaneController
    from app.browser_pane_control import sending_synthetic_input

    work = Path(tempfile.mkdtemp())
    site = work / 'site'
    site.mkdir()
    (site / 'page.html').write_text(PAGE, encoding='utf-8')
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    handler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/page.html'

    window = QMainWindow()
    window.resize(1200, 800)
    splitter = QSplitter(window)
    app_side = QLabel('the app view')
    splitter.addWidget(app_side)
    window.setCentralWidget(splitter)
    window.show()
    controller = BrowserPaneController(
        window, run_js_in_app=lambda s: None, app_data_dir=str(work / 'pane'))
    controller.attach_to_splitter(splitter)
    controller.open_pane(url)
    loaded = []
    controller._view.loadFinished.connect(loaded.append)
    pump(app, lambda: loaded, 20)
    splitter.setSizes([400, 800])
    pump(app, lambda: False, 0.5)

    watcher = controller.touch_watcher
    pane = controller.widget()

    # Every mouse and key event Qt delivers to a widget in the pane.
    class Recorder(QObject):
        def __init__(self):
            super().__init__()
            self.log = []

        def eventFilter(self, obj, event):  # noqa: N802
            name = _RECORDED.get(event.type())
            if name and hasattr(obj, 'isWidgetType') and obj.isWidgetType() and (
                    obj is pane or pane.isAncestorOf(obj)):
                self.log.append([name, sending_synthetic_input(), event.spontaneous(),
                                 type(obj).__name__])
            return False

    recorder = Recorder()
    app.installEventFilter(recorder)

    fired = []
    signalled = []
    watcher.touched.connect(signalled.append)

    def arm():
        watcher.arm(fired.append)

    def js(script):
        box = []
        controller._view.page().runJavaScript(
            script, QWebEngineScript.ScriptWorldId.MainWorld, box.append)
        pump(app, lambda: box, 5)
        return box[0] if box else None

    def act(action, args=None, wait=True):
        box = []
        controller.assistant_action(action, args or {}, box.append)
        if wait:
            pump(app, lambda: box, 25)
        return box

    def window_point(selector):
        rect = js(f"(() => {{ const r = document.querySelector({json.dumps(selector)})"
                  ".getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        view = controller._view
        return view.mapTo(window, QPoint(int(rect[0]), int(rect[1])))

    def student_click(widget_point):
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, widget_point)
        pump(app, lambda: False, 0.4)

    def assistant_click(selector):
        found = act('resolve', {'target': {'selector': selector}})
        label = (found[0] if found else {}).get('label') or ''
        return act('click', {'expect_label': label})

    phases = {}

    def phase(name, **extra):
        phases[name] = {'fired': list(fired), 'signalled': list(signalled),
                        'events': list(recorder.log), 'seen': js('window.seen'),
                        'armed_after': watcher.armed,
                        'installed_after': watcher._installed, **extra}
        fired.clear()
        signalled.clear()
        recorder.log.clear()
        js('window.seen = []')
        watcher.disarm()

    # A. The assistant clicks, types and presses a key on a pane on screen.
    arm()
    click = assistant_click('#btn')
    act('resolve', {'target': {'selector': '#q'}})
    act('click', {'expect_label': ''})
    act('focus_target')
    typed = act('type', {'text': 'hello'})
    key = act('press_key', {'key': 'Tab'})
    pump(app, lambda: False, 1.0)  # anything queued would arrive by now
    phase('assistant_shown', click=click, typed=typed, key=key)

    # A2. Keys the page does not handle: QtWebEngine hands an unhandled key
    # back to the view, later, as a new event (measured below).
    arm()
    unhandled = [act('press_key', {'key': k}) for k in ('Escape', 'PageDown', 'End')]
    pump(app, lambda: False, 1.0)
    phase('assistant_unhandled_keys', keys=unhandled)

    # A3. A KeyPress shaped like QtWebEngine's hand-back of an unhandled key:
    # sent to the view's parent, outside the assistant's span, not
    # spontaneous. None was observed in A2; this pins what one would do.
    arm()
    from PyQt6.QtGui import QKeyEvent
    QApplication.sendEvent(controller._view.parentWidget(), QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier, '\x1b'))
    pump(app, lambda: False, 0.2)
    phase('echoed_keypress')

    # B. The same click on a hidden pane (the panel has the slot).
    controller.close_pane()
    pump(app, lambda: False, 0.3)
    arm()
    hidden_click = assistant_click('#btn')
    pump(app, lambda: False, 0.5)
    phase('assistant_hidden', click=hidden_click, hidden=pane.isHidden())
    controller._reveal_for_outside()
    pump(app, lambda: False, 0.5)

    # C. The student clicks the button: one touch, and the click still lands.
    arm()
    student_click(window_point('#btn'))
    after_one = list(fired)
    student_click(window_point('#btn'))
    phase('student_click', after_one=after_one)

    # D. The student types into the field (focused first, unwatched).
    student_click(window_point('#q'))
    phase('setup_focus')
    arm()
    QTest.keyClick(window.windowHandle(), Qt.Key.Key_A)
    pump(app, lambda: False, 0.4)
    phase('student_key')

    # E. The student's wheel.
    arm()
    target = controller._view.focusProxy() or controller._view
    centre = QPointF(200, 200)
    QApplication.sendEvent(target, QWheelEvent(
        centre, QPointF(target.mapToGlobal(centre.toPoint())), QPoint(0, 0),
        QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False))
    pump(app, lambda: False, 0.3)
    phase('student_wheel')

    # F. The activity bar is not the pane; the toolbar is.
    bar = controller.activity_bar
    bar.show()
    pump(app, lambda: False, 0.3)
    arm()
    student_click(bar.mapTo(window, bar.rect().center()))
    phase('activity_bar', bar_height=bar.height())
    bar.hide()
    url_field = getattr(controller, "_url_bar", None)
    arm()
    if url_field is not None:
        student_click(url_field.mapTo(window, url_field.rect().center()))
    phase('toolbar', has_url_field=url_field is not None)

    # G. The app's side of the window is not the pane.
    arm()
    student_click(app_side.mapTo(window, app_side.rect().center()))
    phase('app_side')

    # H. Disarmed: nothing fires, and the filter is gone.
    arm()
    watcher.disarm()
    student_click(window_point('#btn'))
    phase('disarmed')

    # I. A touch ends the assistant's action under way.
    assistant_click('#q')
    act('focus_target')
    js("document.getElementById('q').value = ''")
    arm()
    long_text = 'x' * 600
    # Look the point up before the typing starts (#1292): window_point is a
    # round trip to the page, and on macOS the typing had finished by the
    # time it answered, so the touch landed after the action it should end.
    blank = window_point('#blank')
    typing = act('type', {'text': long_text, 'highlight': False}, wait=False)
    pump(app, lambda: False, 0.15)
    student_click(blank)
    pump(app, lambda: typing, 5)
    value = js("document.getElementById('q').value")
    phase('touch_ends_action', typing=typing, typed_len=len(value or ''),
          wanted_len=len(long_text))

    print('RESULT ' + json.dumps({'mutant': mutant, 'phases': phases}), flush=True)
    controller.teardown()
    pump(app, lambda: False, 0.3)
    app.quit()


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '')
