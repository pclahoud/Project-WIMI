"""Child process for test_browser_pane_activity_bar.py (#1104). Not a test
module.

Builds the real :class:`app.browser_pane_activity.ActivityBar` on a real
``QApplication`` (widgets only, no web engine) with a real
:class:`app.outside_activity.OutsideActivity`, plays an outside client from a
worker thread -- an action line, then a click that looks irreversible --
and presses the bar's own buttons with ``QPushButton.click()``, the press a
student makes. Prints one ``RESULT`` line as JSON.
"""
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout  # noqa: E402

NAME = 'Claude <i>Code</i>'


def pump(app, until, timeout_s=5.0):
    end = time.monotonic() + timeout_s
    while not until() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return bool(until())


def main() -> None:
    app = QApplication(sys.argv[:1])
    from app.browser_pane_activity import ActivityBar
    from app.outside_activity import OutsideActivity

    host = QWidget()
    QVBoxLayout(host)
    host.hide()  # the pane is hidden, as when the assistant panel has the slot
    revealed = []

    def reveal():
        revealed.append(1)
        host.show()

    bar = ActivityBar(host, reveal=reveal)
    host.layout().addWidget(bar)
    aborted = []
    outside = OutsideActivity(abort=lambda: aborted.append(1), timeout_s=5.0)
    bar.attach(outside)
    out = {}

    # 1. an action line from a worker thread
    threading.Thread(target=lambda: outside.record(
        NAME, 'The assistant clicked “Next” on bank.example', session='s1'),
        daemon=True).start()
    out['shown'] = pump(app, lambda: bar.isVisible())
    out['revealed'] = bool(revealed)
    out['client_text'] = bar.client_label.text()
    out['line_text'] = bar.line_label.text()
    out['plain'] = all(label.textFormat() == Qt.TextFormat.PlainText for label in (
        bar.client_label, bar.line_label, bar.ask_label, bar.state_label))

    # 2. Allow on the bar
    box = {}

    def ask(key):
        box[key] = outside.confirmations_for(NAME).request(
            action='click', label='Submit answers', host='bank.example')
    worker = threading.Thread(target=ask, args=('first',), daemon=True)
    worker.start()
    out['prompt_shown'] = pump(app, lambda: bar.prompt.isVisible())
    out['ask_text'] = bar.ask_label.text()
    out['hide_enabled_while_asking'] = bar.hide_button.isEnabled()
    out['trust_visible_on_click'] = bar.trust_button.isVisible()
    bar.allow_button.click()
    pump(app, lambda: not worker.is_alive())
    out['first'] = box.get('first')
    out['prompt_gone'] = pump(app, lambda: not bar.prompt.isVisible())

    # 3. Don't on the bar
    worker = threading.Thread(target=ask, args=('second',), daemon=True)
    worker.start()
    pump(app, lambda: bar.prompt.isVisible())
    bar.deny_button.click()
    pump(app, lambda: not worker.is_alive())
    out['second'] = box.get('second')
    pump(app, lambda: "Don't" in bar.line_label.text())
    out['after_deny_line'] = bar.line_label.text()

    # 4. Stop on the bar, while a prompt waits: the prompt ends "stopped",
    #    the client is stopped until Resume, and the button says so.
    worker = threading.Thread(target=ask, args=('third',), daemon=True)
    worker.start()
    pump(app, lambda: bar.prompt.isVisible())
    bar.stop_button.click()
    pump(app, lambda: not worker.is_alive())
    out['third'] = box.get('third')
    out['stopped'] = outside.stopped(NAME)
    pump(app, lambda: bar.stop_button.text() == 'Resume')
    out['stop_button_after_stop'] = bar.stop_button.text()
    out['state_text'] = bar.state_label.text() if bar.state_label.isVisible() else ''
    out['after_stop_request'] = outside.confirmations_for(NAME).request(
        action='click', label='Submit', host='bank.example')
    bar.stop_button.click()  # Resume
    out['stopped_after_resume'] = outside.stopped(NAME)
    out['stop_button_after_resume'] = bar.stop_button.text()
    out['aborted'] = len(aborted)

    # 5. Show all lists every line.
    bar.show_all_button.click()
    pump(app, lambda: bar.list.isVisible())
    out['list'] = [bar.list.item(i).text() for i in range(bar.list.count())]

    # 6. #1153 Wave 4: a file read, with the trust button, answered with a
    #    trust; the folder trusted is the prompt's own.
    trusted = []
    outside.trust_folder = lambda folder: trusted.append(folder) or {'ok': True}

    def ask_file(key, extra):
        box[key] = outside.confirmations_for(NAME).request(
            action='read_file', label='heart.png', host='',
            text='/data/pictures/heart.png', wait_forever=True, extra=extra)
    worker = threading.Thread(target=ask_file, args=('file', {'folder': '/data/pictures'}),
                              daemon=True)
    worker.start()
    pump(app, lambda: bar.prompt.isVisible())
    out['file_ask_text'] = bar.ask_label.text()
    out['trust_visible_on_file'] = bar.trust_button.isVisible()
    bar.trust_button.click()
    pump(app, lambda: not worker.is_alive())
    out['file'] = box.get('file')
    out['trusted'] = trusted
    pump(app, lambda: not bar.prompt.isVisible())
    worker = threading.Thread(target=ask_file, args=('file2', {}), daemon=True)
    worker.start()
    pump(app, lambda: bar.prompt.isVisible())
    out['trust_visible_without_folder'] = bar.trust_button.isVisible()
    bar.deny_button.click()
    pump(app, lambda: not worker.is_alive())
    out['file2'] = box.get('file2')

    print('RESULT ' + json.dumps(out), flush=True)
    app.quit()


if __name__ == '__main__':
    main()
