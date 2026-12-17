"""Settle the data folder before WIMI opens anything (#1259 Wave 0).

Runs before the master database, the logger and any page exist, so its few
windows are plain Qt widgets. :func:`prepare` returns the folder to use, or
``None`` when WIMI should not go on.

Only a **release build** looks for old data. A checkout keeps its folder, a
test build must never touch a student's, and ``--app-data-dir`` is an answer
already.
"""
from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app import data_move
from app.data_folder import (is_test_build, program_folder,
                             resolve_app_data_dir, user_data_root)


@dataclass
class Prepared:
    app_data_dir: Path
    #: Held, not used: closing it lets a second WIMI open this folder.
    lock: data_move.FolderLock


def prepare(app_data_override: Optional[str] = None,
            windows: Optional['StartupWindows'] = None) -> Optional[Prepared]:
    windows = windows or StartupWindows()
    folder = resolve_app_data_dir(app_data_override)
    looks = (getattr(sys, 'frozen', False) and not is_test_build()
             and app_data_override is None)
    root = user_data_root()
    lock_home = root if looks else folder
    try:
        lock_home.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        windows.say("WIMI cannot open its data folder",
                    f"WIMI could not create {lock_home}: {exc.strerror or exc}.")
        return None

    lock = data_move.FolderLock(lock_home / data_move.LOCK_NAME)
    if not lock.acquire():
        windows.say("WIMI is already open",
                    "Another WIMI window is using the same data. Use that "
                    "window, or quit it first.")
        return None
    if looks:
        folder = _settle(root, windows)
        if folder is None:
            lock.release()
            return None
    folder.mkdir(parents=True, exist_ok=True)
    return Prepared(folder, lock)


def _settle(root: Path, windows: 'StartupWindows') -> Optional[Path]:
    """The folder to open: the per-user one, or the old one when a move
    failed. ``None`` when the student closed the question."""
    final = root / data_move.DATA_DIR
    data_move.remove_stale_staging(root)
    if data_move.holds_data(final) or data_move.started_fresh(root):
        return final
    old = data_move.find_old_data(
        data_move.old_data_candidates(program_folder(), Path.home()), root)
    if old is None:
        answer = windows.ask_for_old_folder(root)
        if answer is None:
            return None
        if answer == StartupWindows.FRESH:
            data_move.record_started_fresh(root)
            return final
        old = answer
    try:
        record = windows.move(old, root)
    except data_move.FolderInUse as exc:
        # An older WIMI (or an app connected to it) has the old folder open.
        # Opening it here would run two versions on one profile, the newer
        # migrating the databases under the older: refuse instead (owner,
        # 2026-12-17). Nothing was moved; the next launch tries again.
        windows.say(
            "Close the other WIMI first",
            f"Your data is still in {old}.\n\nWIMI could not move it because "
            f"{exc}\n\nNothing was lost. Close the other WIMI, then open "
            "this one again.")
        return None
    except data_move.MoveFailed as exc:
        windows.say(
            "Your data has not moved",
            f"Your data is still in {old}.\n\nWIMI could not move it because "
            f"{exc}\n\nNothing was lost. WIMI will use the old folder for now "
            "and try again next time you open it.")
        return old
    windows.say_moved(record)
    return final


def moved_text(record: data_move.MoveRecord) -> str:
    text = (f"WIMI now keeps your data in:\n{record.moved_to}\n\n"
            "Every profile was copied and checked. Nothing was deleted. ")
    if record.old_folder_renamed:
        text += f"The old folder is now called:\n{record.old_folder_now}\n\n"
    else:
        text += ("The old folder could not be renamed, so it is still:\n"
                 f"{record.old_folder_now}\nDo not open an older WIMI from "
                 "there, or your work will be split between two folders.\n\n")
    return text + ("You may need to sign in to your question banks again. If "
                   "another app starts WIMI's MCP server, copy its command "
                   "again from Settings, MCP Server.\n\nSettings, Data & "
                   "Backup shows where your data is.")


class StartupWindows:
    """The windows, apart from the decisions so tests can answer for them."""

    FRESH = 'fresh'

    def __init__(self):
        self._app = None

    def _ready(self):
        """``run_application`` reuses this QApplication: a process has one."""
        if self._app is None:
            from PyQt6.QtCore import Qt
            from PyQt6.QtWidgets import QApplication
            self._app = QApplication.instance()
            if self._app is None:
                # Must be set before the application exists, or the web
                # pages opened later cannot draw.
                QApplication.setAttribute(
                    Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
                self._app = QApplication(sys.argv)
                self._app.setApplicationName('WIMI')
        return self._app

    def _window(self, title: str, text: str):
        """A window with a heading and text. Not a ``QMessageBox``: macOS
        draws that 260 px wide, which breaks a folder path over many lines."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout
        self._ready()
        dialog = QDialog()
        dialog.setWindowTitle('WIMI')
        # Before show(): exec() cannot make a window modal that is up already.
        dialog.setModal(True)
        dialog.setFixedWidth(560)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)
        heading = QLabel(title)
        font = heading.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        heading.setFont(font)
        body = QLabel(text)
        for label in (heading, body):
            # Plain text: a folder's name is the student's, not markup.
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        return dialog, layout

    def _message_window(self, title: str, text: str):
        from PyQt6.QtWidgets import QHBoxLayout, QPushButton
        dialog, layout = self._window(title, text)
        row = QHBoxLayout()
        row.addStretch(1)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(dialog.accept)
        row.addWidget(ok)
        layout.addLayout(row)
        ok.setFocus()
        return dialog

    def say(self, title: str, text: str) -> None:
        dialog = self._message_window(title, text)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        dialog.exec()

    def say_moved(self, record: data_move.MoveRecord) -> None:
        self.say("Your data has moved", moved_text(record))

    def ask_for_old_folder(self, root: Path):
        """A ``Path``, :data:`FRESH`, or ``None`` when closed."""
        dialog, answer = self._question_window(root)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        dialog.exec()
        return answer[0] if answer else None

    def _question_window(self, root: Path):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPushButton
        dialog, layout = self._window(
            "Have you used WIMI on this computer before?",
            "If you have, choose the folder your old WIMI is in and WIMI will "
            "copy your work from it. Your old folder is kept.\n\n"
            "If you are new to WIMI, choose Start fresh. You can still bring "
            "old work in later: open your old WIMI, use Settings, Profile, "
            "Export profile, and import that file here.")
        problem = QLabel()
        problem.setObjectName('problem')
        problem.setTextFormat(Qt.TextFormat.PlainText)
        problem.setWordWrap(True)
        problem.hide()
        layout.addWidget(problem)
        buttons = QHBoxLayout()
        choose = QPushButton("Choose your old WIMI folder…")
        fresh = QPushButton("Start fresh")
        choose.setAutoDefault(False)
        fresh.setAutoDefault(False)
        buttons.addWidget(choose)
        buttons.addWidget(fresh)
        layout.addLayout(buttons)

        answer = []

        def on_choose():
            picked = QFileDialog.getExistingDirectory(
                dialog, "Choose your old WIMI folder", str(Path.home()))
            if not picked:
                return
            try:
                answer.append(data_move.chosen_data_folder(Path(picked), root))
            except ValueError as exc:
                problem.setText(str(exc))
                problem.show()
                return
            dialog.accept()

        def on_fresh():
            answer.append(self.FRESH)
            dialog.accept()

        choose.clicked.connect(on_choose)
        fresh.clicked.connect(on_fresh)
        return dialog, answer

    def move(self, old: Path, root: Path) -> data_move.MoveRecord:
        """Run the move on a thread behind a progress window."""
        from PyQt6.QtCore import QEventLoop, Qt, QTimer
        from PyQt6.QtWidgets import QProgressDialog
        self._ready()
        state = {'done': 0, 'total': 1}
        outcome = {}

        def work():
            try:
                outcome['record'] = data_move.move_data(
                    old, root, lambda d, t: state.update(done=d, total=t))
            except BaseException as exc:    # handed to the caller below
                outcome['error'] = exc

        dialog = QProgressDialog(
            "Moving your data to its new place. Please leave WIMI open.\n"
            "Your old folder is kept.", '', 0, 1000)
        dialog.setCancelButton(None)
        dialog.setWindowTitle('WIMI')
        dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumWidth(420)
        dialog.setMinimumDuration(400)

        worker = threading.Thread(target=work, name='wimi-data-move')
        loop, timer = QEventLoop(), QTimer()

        def tick():
            dialog.setValue(min(999, int(999 * state['done'] / state['total'])))
            if not worker.is_alive():
                loop.quit()

        timer.timeout.connect(tick)
        worker.start()
        timer.start(50)
        loop.exec()
        timer.stop()
        worker.join()
        dialog.close()
        if 'error' in outcome:
            error = outcome['error']
            if isinstance(error, data_move.MoveFailed):
                raise error
            raise data_move.MoveFailed(
                f"of an unexpected problem ({error}).") from error
        return outcome['record']
