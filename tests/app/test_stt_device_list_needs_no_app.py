"""Listing microphones with no Qt application object exits cleanly (#993).

On Qt 6.11 / Linux, ``QMediaDevices.audioInputs()`` called before any
``QCoreApplication`` exists returns nothing and then segfaults when the
process exits: measured, a bare interpreter exits 139, the same call after
``QCoreApplication(...)`` exits 0, and on Qt 6.9 it exited 0 and listed the
device. The speech-to-text bridge tests reach it with no application, so the
whole unit scope printed a green summary and then exited 139.

``recorder._QtMediaDevices`` therefore answers "no devices" without asking Qt
when there is no application. This runs that path in a fresh interpreter,
because the crash happens at exit and an in-process test cannot see it.
Removing the guard makes this fail on Qt 6.11 / Linux (verified by forcing the
guard open: the bridge-test file then exited 139).

Run with: pytest tests/app/test_stt_device_list_needs_no_app.py --no-cov -v
"""
import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

PROBE = (
    "from app.stt.recorder import list_input_devices\n"
    "devices = list_input_devices()\n"
    "print('DEVICES', len(devices))\n"
)


def test_listing_devices_with_no_application_exits_cleanly():
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=str(SRC), env=env,
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (
        f"exit {proc.returncode}; stderr tail: {proc.stderr[-600:]}")
    assert "DEVICES 0" in proc.stdout, proc.stdout
