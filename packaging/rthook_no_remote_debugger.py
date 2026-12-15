"""PyInstaller runtime hook: a release build opens no remote debugger (#1080).

#144 made a release build refuse ``--test-mode`` and ``--debug-port``. Qt
WebEngine also reads two environment variables itself, before WIMI's code
runs, and either one opens a Chromium remote debugger:

* ``QTWEBENGINE_REMOTE_DEBUGGING`` (a port, or ``host:port``);
* ``--remote-debugging-port`` / ``--remote-debugging-pipe`` /
  ``--remote-debugging-address`` inside ``QTWEBENGINE_CHROMIUM_FLAGS``.

Measured on Windows machine B on 2026-11-21: a release ``WIMI.exe`` started
with ``QTWEBENGINE_REMOTE_DEBUGGING=12050`` answered CDP on 12050. So
"nothing at runtime can open the gate" was true of WIMI's flags and false of
Qt's environment.

This hook runs in every build, after ``rthook_test_build.py`` when that one
is present (hooks run in list order). In a test build it does nothing, so
``WIMI_TEST_BINARY`` can still drive the bundle. In a release build it
removes the variable and the debugger flags from this process's
environment before anything imports Qt. Other Chromium flags, such as
``--disable-gpu``, are kept.
"""
import os
import sys

_FLAGS_VAR = 'QTWEBENGINE_CHROMIUM_FLAGS'
_DEBUG_VAR = 'QTWEBENGINE_REMOTE_DEBUGGING'
_DEBUG_FLAG_PREFIX = '--remote-debugging'


def strip_debugger(environ, is_test_build: bool) -> list:
    """Remove the remote-debugger settings from ``environ`` unless this is a
    test build. Returns what was removed (names or flags)."""
    if is_test_build:
        return []
    removed = []
    if _DEBUG_VAR in environ:
        del environ[_DEBUG_VAR]
        removed.append(_DEBUG_VAR)
    flags = environ.get(_FLAGS_VAR)
    if flags:
        tokens = flags.split()
        kept = [t for t in tokens if not t.startswith(_DEBUG_FLAG_PREFIX)]
        removed += [t for t in tokens if t.startswith(_DEBUG_FLAG_PREFIX)]
        if len(kept) != len(tokens):
            if kept:
                environ[_FLAGS_VAR] = ' '.join(kept)
            else:
                del environ[_FLAGS_VAR]
    return removed


if getattr(sys, 'frozen', False):
    strip_debugger(os.environ, bool(getattr(sys, '_wimi_test_build', False)))
