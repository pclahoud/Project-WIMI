"""A release build never starts test mode (#144, owner's decision 2026-09-22).

``--test-mode`` starts a Chromium remote debugger. Release builds refuse it;
only a test build -- the same spec plus one runtime hook -- accepts it. This
checks the **artifact**, not the source: point ``WIMI_RELEASE_BINARY`` at a
release build (``build_windows.bat`` / ``./build_macos.sh`` -> ``dist/WIMI``)
and it asserts the refusal happens, and happens before any window opens.

The source-level behaviour is covered in ``tests/app/test_cli.py``; this is
the check that the build route really leaves the hook out.
"""
from __future__ import annotations

import os
import subprocess

import pytest

RELEASE = os.environ.get("WIMI_RELEASE_BINARY", "").strip()

pytestmark = pytest.mark.skipif(
    not RELEASE,
    reason="Set WIMI_RELEASE_BINARY to a release build (dist/WIMI/WIMI) to check it.",
)


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([RELEASE, *args], capture_output=True, text=True,
                          timeout=120, errors="replace")


@pytest.mark.parametrize("flags", [
    ("--test-mode",),
    ("--test-mode", "--debug-port", "12050"),
    ("--debug-port", "12050"),
])
def test_a_release_build_refuses_the_debugger_flags(flags):
    result = _run(*flags)
    assert result.returncode == 2, (
        f"a release build accepted {' '.join(flags)} (exit {result.returncode}):\n"
        f"{result.stdout}\n{result.stderr}")
    assert "not available in a release build" in result.stderr
    assert "TEST_MODE_READY" not in result.stdout, "it started test mode anyway"


def test_a_release_build_still_parses_its_command_line():
    """The gate must not break the binary: --help answers and exits 0."""
    result = _run("--help")
    assert result.returncode == 0, result.stderr
    assert "--app-data-dir" in result.stdout


@pytest.mark.parametrize("env", [
    {"QTWEBENGINE_REMOTE_DEBUGGING": "12051"},
    {"QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu --remote-debugging-port=12051"},
])
def test_the_environment_opens_no_debugger(env, tmp_path):
    """#1080: Qt WebEngine reads these itself, so the flag refusal above never
    sees them. The release build's runtime hook removes them. Starts the
    build on scratch data, waits, and asserts nothing answers on the port."""
    import socket
    import time
    full = {**os.environ, **env}
    proc = subprocess.Popen([RELEASE, "--app-data-dir", str(tmp_path / "data")],
                            env=full, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        opened = False
        while time.monotonic() < deadline and proc.poll() is None:
            with socket.socket() as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", 12051)) == 0:
                    opened = True
                    break
            time.sleep(0.5)
        assert not opened, f"a release build opened a remote debugger from {env}"
        # A build that died at startup would also open nothing; this check is
        # only evidence while the build is still running (machine B review).
        assert proc.poll() is None, (
            f"the release build exited ({proc.returncode}) before the wait ended")
    finally:
        proc.kill()
        proc.wait(10)
