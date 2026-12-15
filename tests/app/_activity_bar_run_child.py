"""Child process for test_activity_bar_run_offer.py (#1102 Wave 3). Not a
test module.

Builds the real :class:`app.browser_pane_activity.ActivityBar` on a real
``QApplication`` (widgets only) with a real
:class:`app.outside_activity.OutsideActivity` whose ``loop_runs`` is a
recorder, offers a run from a worker thread, and presses the bar's own
buttons with ``click()``, the press a student makes. Prints one ``RESULT``
line as JSON.
"""
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))

from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

NAME = 'Claude <b>Desktop</b>'


def pump(app, until, timeout_s=5.0):
    end = time.monotonic() + timeout_s
    while not until() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return bool(until())


class Runs:
    def __init__(self):
        self.starts, self.declines, self.stopped = [], [], []
        self.refuse_next = True

    def start(self, run_id, mode):
        self.starts.append([run_id, mode])
        if self.refuse_next:
            self.refuse_next = False
            return {'ok': False, 'message': 'A run needs "Control the bank page" on.'}
        return {'ok': True}

    def decline(self, run_id):
        self.declines.append(run_id)
        return {'ok': True}

    def stop_client(self, client):
        self.stopped.append(client)


def offer(outside, run_id):
    threading.Thread(target=lambda: outside.offer_loop_run(NAME, {
        'run_id': run_id, 'instruction': 'Log each question <i>now</i>',
        'question_cap': 40, 'pause_seconds': 3, 'session_label': 'Step 1, 2026-12-03'}),
        daemon=True).start()


def main() -> None:
    app = QApplication(sys.argv[:1])
    from app.browser_pane_activity import ActivityBar
    from app.loop_run_panel import ACCOUNT_WARNING, TEXT_COPY_WARNING
    from app.outside_activity import OutsideActivity
    from PyQt6.QtCore import Qt

    host = QWidget()
    QVBoxLayout(host)
    host.hide()
    revealed = []

    def reveal():
        revealed.append(1)
        host.show()

    bar = ActivityBar(host, reveal=reveal)
    host.layout().addWidget(bar)
    outside = OutsideActivity(timeout_s=5.0)
    runs = Runs()
    outside.loop_runs = runs
    bar.attach(outside)
    out = {}

    offer(outside, 7)
    out['shown'] = pump(app, lambda: bar.run_offer.isVisible())
    out['revealed'] = bool(revealed)
    out['ask'] = bar.run_ask_label.text()
    out['warning_is_account'] = bar.run_warning_label.text() == ACCOUNT_WARNING
    out['text_warning'] = bar.run_text_warning.text() == TEXT_COPY_WARNING
    out['metadata_preselected'] = bar.run_metadata_choice.isChecked()
    out['plain'] = all(label.textFormat() == Qt.TextFormat.PlainText for label in (
        bar.run_ask_label, bar.run_warning_label, bar.run_text_warning, bar.run_message))
    out['hide_enabled'] = bar.hide_button.isEnabled()

    # The student chooses text copying and presses Start; it is refused.
    bar.run_text_choice.click()
    bar.run_start_button.click()
    pump(app, lambda: bar.run_message.isVisible())
    out['refused_message'] = bar.run_message.text() if bar.run_message.isVisible() else None
    out['still_offered'] = bar.run_offer.isVisible()
    # Start again, now allowed.
    bar.run_start_button.click()
    out['gone_after_start'] = pump(app, lambda: not bar.run_offer.isVisible())
    out['starts'] = runs.starts

    # A second offer starts on metadata only again; Don't declines it.
    offer(outside, 8)
    pump(app, lambda: bar.run_offer.isVisible())
    out['second_metadata'] = bar.run_metadata_choice.isChecked()
    bar.run_decline_button.click()
    out['gone_after_dont'] = pump(app, lambda: not bar.run_offer.isVisible())
    out['declines'] = runs.declines
    pump(app, lambda: any("Don't" in l['text'] for l in outside.lines(NAME)))
    out['lines'] = [l['text'] for l in outside.lines(NAME)]

    # The bar's Stop pauses that client's run.
    bar.stop_button.click()
    out['stopped'] = runs.stopped
    print('RESULT ' + json.dumps(out), flush=True)


if __name__ == '__main__':
    main()
