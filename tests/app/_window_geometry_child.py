"""Child process for test_window_geometry_real_qt.py.

Builds real MainWindows against a real MasterDatabase in a temporary
directory, closes them the way a student does, and prints one RESULT line
of JSON describing what each launch did. Run by the test, not by pytest.
"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

import PyQt6.QtWebEngineWidgets  # noqa: F401  (must precede QApplication)
from PyQt6.QtWidgets import QApplication

app = QApplication(sys.argv)

from app import window_geometry  # noqa: E402
from app.main_window import MainWindow  # noqa: E402
from database import MasterDatabase  # noqa: E402


def rect(r):
    return [r.x(), r.y(), r.width(), r.height()]


data = Path(tempfile.mkdtemp())
out = {'available': rect(app.primaryScreen().availableGeometry())}


def launch(remember=True):
    master = MasterDatabase(data_dir=data)
    w = MainWindow(master_db=master, app_data_dir=data)
    outcome = None
    if remember:
        w.remember_geometry = True
        outcome = window_geometry.restore(w, master, app)
    w.show()
    app.processEvents()
    return w, outcome


def saved():
    master = MasterDatabase(data_dir=data)
    row = master.get_setting(window_geometry.SETTING_KEY)
    master.close()
    return row.setting_value if row is not None else None


# 1. First launch: nothing remembered.
w, outcome = launch()
out['first'] = {'outcome': outcome, 'geometry': rect(w.geometry())}

# The floor: 600x400 is allowed, smaller is not.
w.resize(600, 400); app.processEvents()
out['at_floor'] = [w.width(), w.height()]
w.resize(500, 300); app.processEvents()
out['below_floor'] = [w.width(), w.height()]

# 2. The student moves and resizes it, then closes it.
w.setGeometry(50, 60, 700, 500); app.processEvents()
out['moved_to'] = rect(w.geometry())
w.close(); app.processEvents()
out['saved_after_close'] = saved() is not None

# 3. The next launch opens there.
w, outcome = launch()
out['second'] = {'outcome': outcome, 'geometry': rect(w.geometry())}

# 4. A place on a screen that is gone: the next launch must not use it.
w.setGeometry(5000, 5000, 700, 500); app.processEvents()
w.close(); app.processEvents()
w, outcome = launch()
out['off_screen'] = {'outcome': outcome, 'geometry': rect(w.geometry())}
w.close(); app.processEvents()

# 5. Test mode (remember_geometry left False) never writes a place.
before = saved()
w, _ = launch(remember=False)
w.setGeometry(70, 80, 650, 450); app.processEvents()
w.close(); app.processEvents()
out['test_mode_left_setting_alone'] = saved() == before

# 6. A damaged value falls back to the default.
master = MasterDatabase(data_dir=data)
master.set_setting(window_geometry.SETTING_KEY, 'not base64 !!')
master.close()
w, outcome = launch()
out['damaged'] = {'outcome': outcome, 'geometry': rect(w.geometry())}
w.close(); app.processEvents()

print('RESULT ' + json.dumps(out), flush=True)
