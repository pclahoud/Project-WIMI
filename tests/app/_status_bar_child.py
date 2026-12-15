"""Child for test_status_bar_is_dev_only.py: builds a real MainWindow as a
development checkout or as a frozen build (argv[1]) and prints whether its
status bar is shown."""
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
if sys.argv[1] == 'frozen':
    # The frozen path reads its web assets from _MEIPASS/web.
    sys.frozen = True
    sys._MEIPASS = str(ROOT / 'src')

from app.main_window import MainWindow  # noqa: E402

w = MainWindow(app_data_dir=Path(tempfile.mkdtemp()))
w.show()
app.processEvents()
print('RESULT ' + json.dumps({
    'frozen': bool(getattr(sys, 'frozen', False)),
    'shown': w.statusBar().isVisible(),
    'same_widget': w.statusBar() is w.status_bar,
}), flush=True)
