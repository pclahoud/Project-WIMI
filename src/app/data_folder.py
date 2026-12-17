"""Where WIMI keeps its data, decided once for every entry path.

#984 Wave 0 put the rule here so the GUI and the MCP server could not pick
different folders. #1259 Wave 0 moved the folder for a **built** WIMI:

========== ============================================== =================
Run        Data root                                      Holds
========== ============================================== =================
macOS      ``~/Library/Application Support/WIMI``         ``app_data``, ``logs``
Windows    ``%LOCALAPPDATA%\\WIMI``                        ``app_data``, ``logs``
Checkout   the repository root                            the same, and ``app_data_test``
========== ============================================== =================

It used to be the folder beside the program. A downloaded macOS app that has
not been moved runs from a read-only mount (App Translocation), so a signed
build could not create ``app_data`` there and crashed on first open (#1280);
and an update that replaces the program must not be able to replace the data.

Nothing here creates, moves or opens anything. ``app.data_startup`` does that
for the GUI. The MCP server must not: a server that only reads has no business
making an empty data folder where none existed. The paths come from the
environment and not ``QStandardPaths``, because the MCP server has no
``QApplication``.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

__all__ = ["is_test_build", "program_folder", "resolve_app_data_dir",
           "user_data_root"]


def is_test_build() -> bool:
    """A frozen build made with ``test`` (#144), which is never distributed."""
    return bool(getattr(sys, 'frozen', False)
                and getattr(sys, '_wimi_test_build', False))


def program_folder() -> Path:
    """The folder the program sits in: where a build kept ``app_data`` before
    #1259. Frozen: beside ``WIMI.app`` or ``WIMI.exe``. Checkout: the
    repository root. Code that wants the data wants :func:`user_data_root`."""
    if getattr(sys, 'frozen', False):
        exe_path = Path(sys.executable)
        if sys.platform == 'darwin' and '.app/Contents/MacOS' in str(exe_path):
            return exe_path.parents[3]
        return exe_path.parent
    # src/app/data_folder.py -> src/app -> src -> repository root
    return Path(__file__).resolve().parents[2]


def user_data_root() -> Path:
    """The folder ``app_data/`` and ``logs/`` sit in.

    A test build gets a root of its own, so starting one by hand can never
    open, migrate or move a student's real data.
    """
    if not getattr(sys, 'frozen', False):
        return program_folder()
    name = 'WIMI-test' if is_test_build() else 'WIMI'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / name
    if sys.platform == 'win32':
        local = os.environ.get('LOCALAPPDATA')
        base = Path(local) if local else Path.home() / 'AppData' / 'Local'
        return base / name
    # No build ships for another platform; keep the old rule there.
    return program_folder()


def resolve_app_data_dir(
    app_data_override: Optional[str] = None,
    test_mode: bool = False,
    root: Optional[Path] = None,
) -> Path:
    """The data folder for these flags.

    ``--app-data-dir`` wins; a relative one is taken from ``root``. Without
    it, test mode uses ``app_data_test/`` and everything else ``app_data/``.
    """
    root = Path(root) if root is not None else user_data_root()
    if app_data_override is not None:
        app_data_dir = Path(app_data_override)
        if not app_data_dir.is_absolute():
            app_data_dir = (root / app_data_dir).resolve()
        return app_data_dir
    if test_mode:
        return root / 'app_data_test'
    return root / 'app_data'
