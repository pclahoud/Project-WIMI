"""Where WIMI keeps its data, decided once for every entry path (#984 Wave 0).

Before this module the GUI resolved ``--app-data-dir`` and ``--test-mode``
in ``app.main`` while the MCP server computed its own folder at import
time, before any flag was read, so ``--mcp-server --app-data-dir X`` served
the real ``app_data/`` and ``--mcp-server --test-mode`` never reached
``app_data_test/``. Both now call :func:`resolve_app_data_dir`.

Pure path logic: nothing here creates a directory. The GUI creates its
folder; the MCP server must not, because a server that is only reading has
no business making an empty data folder where none existed.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

__all__ = ["project_root", "resolve_app_data_dir"]


def project_root() -> Path:
    """The folder ``app_data/`` sits in, in a checkout and in a bundle.

    Frozen: the folder holding the executable, or the folder holding
    ``WIMI.app`` on macOS. Checkout: the repository root.
    """
    if getattr(sys, 'frozen', False):
        exe_path = Path(sys.executable)
        if sys.platform == 'darwin' and '.app/Contents/MacOS' in str(exe_path):
            return exe_path.parents[3]
        return exe_path.parent
    # src/app/data_folder.py -> src/app -> src -> repository root
    return Path(__file__).resolve().parents[2]


def resolve_app_data_dir(
    app_data_override: Optional[str] = None,
    test_mode: bool = False,
    root: Optional[Path] = None,
) -> Path:
    """The data folder for these flags.

    ``--app-data-dir`` wins; a relative one is taken from ``root``. Without
    it, test mode uses ``app_data_test/`` and everything else ``app_data/``.
    """
    root = Path(root) if root is not None else project_root()
    if app_data_override is not None:
        app_data_dir = Path(app_data_override)
        if not app_data_dir.is_absolute():
            app_data_dir = (root / app_data_dir).resolve()
        return app_data_dir
    if test_mode:
        return root / 'app_data_test'
    return root / 'app_data'
