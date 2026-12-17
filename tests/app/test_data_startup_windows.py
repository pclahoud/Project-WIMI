"""#1259 Wave 0: the startup windows themselves, pressed for real.

In a child process, because a ``QApplication`` outlives the test that makes
it and bridge tests rely on there being none.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
SRC = Path(__file__).resolve().parents[2] / 'src'

CHILD = r'''
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
tmp = Path(sys.argv[2])
from app import data_move
from app.data_startup import StartupWindows, moved_text
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QFileDialog, QLabel, QPushButton

w = StartupWindows()
w._ready()
def press(text):
    d = QApplication.activeModalWidget()
    next(b for b in d.findChildren(QPushButton) if b.text() == text).click()

QTimer.singleShot(50, lambda: press('OK'))
w.say('Title', 'Text')

QTimer.singleShot(50, lambda: press('Start fresh'))
assert w.ask_for_old_folder(tmp / 'root') == w.FRESH

QTimer.singleShot(50, lambda: QApplication.activeModalWidget().reject())
assert w.ask_for_old_folder(tmp / 'root') is None

good = tmp / 'old'; (good / 'app_data').mkdir(parents=True)
(good / 'app_data' / 'users.db').write_bytes(b'')
(tmp / 'empty').mkdir()
picks = [str(tmp / 'empty'), '', str(good)]
seen = []
def choose():
    press('Choose your old WIMI folder…')
    if picks:       # the last pick closes the window
        d = QApplication.activeModalWidget()
        seen.append(d.findChild(QLabel, 'problem').text())
        QTimer.singleShot(20, choose)
with patch.object(QFileDialog, 'getExistingDirectory', lambda *a: picks.pop(0)):
    QTimer.singleShot(50, choose)
    assert w.ask_for_old_folder(tmp / 'root') == good / 'app_data'
assert 'no WIMI data' in seen[0] and not picks

# The thread and the progress window hand both outcomes back.
try:
    w.move(good / 'app_data', tmp / 'nowhere')
except data_move.MoveFailed as exc:
    print('FAILED AS EXPECTED:', exc)
with patch.object(data_move, 'move_data', lambda o, r, p: (p(1, 2), 'record')[1]):
    assert w.move(good, tmp) == 'record'
print('ALL DONE')
'''


def test_the_windows_answer_presses(tmp_path):
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
    done = subprocess.run([sys.executable, '-c', CHILD, str(SRC), str(tmp_path)],
                          env=env, capture_output=True, text=True,
                          encoding='utf-8', timeout=90)
    assert done.returncode == 0 and 'ALL DONE' in done.stdout, \
        f'{done.returncode}\n{done.stdout}\n{done.stderr}'
    assert 'FAILED AS EXPECTED' in done.stdout
