"""Child for test_assistant_jobs: the panel bridge's queued relay, and the
side slot keeping the bank and the assistant exclusive, with real Qt."""
import json
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from PyQt6.QtCore import QObject, QTimer, pyqtSignal  # noqa: E402
from PyQt6 import QtWebEngineWidgets  # noqa: E402,F401 - before the app
from PyQt6.QtWidgets import QApplication, QLabel, QSplitter  # noqa: E402

from app.bridge_domains.assistant_panel import AssistantPanelBridge  # noqa: E402
from app.side_slot import SideSlot  # noqa: E402

app = QApplication([])


class StubBridge(QObject):
    userDatabaseLoaded = pyqtSignal(int)
    user_db = None


panel = AssistantPanelBridge(StubBridge())
main = threading.get_ident()
got = []
panel.assistantPanelEvent.connect(lambda s: got.append((json.loads(s)["n"], threading.get_ident())))


def produce():
    for n in range(5):
        panel._from_jobs({"kind": "text", "n": n})


worker = threading.Thread(target=produce)
worker.start()
worker.join()
assert got == [], "a signal arrived before the GUI loop ran: not queued"
QTimer.singleShot(200, app.quit)
app.exec()
assert [n for n, _ in got] == [0, 1, 2, 3, 4], got
assert all(t == main for _, t in got), got

# The side slot: showing one page closes the other through its closer, and
# the slot hides itself when nothing is left.
splitter = QSplitter()
splitter.addWidget(QLabel("app"))
slot = SideSlot(splitter)
bank, helper = QLabel("bank"), QLabel("assistant")
closed = []
slot.add_page("bank", bank, "Question bank", opener=bank.show,
              closer=lambda: (closed.append("bank"), bank.hide()))
slot.add_page("assistant", helper, "Assistant", opener=helper.show,
              closer=lambda: (closed.append("assistant"), helper.hide()))
bank.hide(); helper.hide()
splitter.resize(1130, 600)
splitter.show()
assert slot.isHidden() and slot.current() is None
bank.show()
assert not slot.isHidden() and slot.current() == "bank"
helper.show()
assert closed == ["bank"] and slot.current() == "assistant", (closed, slot.current())
assert bank.isHidden()
helper.hide()
assert slot.isHidden() and slot.current() is None
print("RELAY OK")
