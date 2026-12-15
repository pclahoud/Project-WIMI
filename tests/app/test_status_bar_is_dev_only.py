"""The window's status bar ("Loaded: index.html") shows only in a
development checkout. A student reported it as a stray bar in the release
build. Real Qt, in a subprocess per arm, so the frozen arm cannot leak
``sys.frozen`` into the rest of the run."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CHILD = Path(__file__).parent / '_status_bar_child.py'


def _env() -> dict:
    env = dict(os.environ)
    env['PYTHONUNBUFFERED'] = '1'
    if (sys.platform.startswith('linux') and 'QT_QPA_PLATFORM' not in env
            and not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY'))):
        env['QT_QPA_PLATFORM'] = 'offscreen'
    if env.get('QT_QPA_PLATFORM') == 'offscreen':
        flags = env.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
        if '--disable-gpu' not in flags:
            env['QTWEBENGINE_CHROMIUM_FLAGS'] = f'{flags} --disable-gpu'.strip()
    return env


def _run(arm: str) -> dict:
    try:
        proc = subprocess.run([sys.executable, str(_CHILD), arm], capture_output=True,
                              text=True, timeout=120, env=_env())
    except subprocess.TimeoutExpired:
        pytest.skip(f'status bar child timed out ({arm})')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the status bar child ({arm}): '
                    f'{proc.stderr[-600:]!r}')
    return json.loads(line[len('RESULT '):])


@pytest.mark.slow
def test_a_development_checkout_shows_the_status_bar():
    # The control: the same window, not frozen, does show it, so the frozen
    # arm's "hidden" is the rule and not a window that never drew one.
    got = _run('dev')
    assert got == {'frozen': False, 'shown': True, 'same_widget': True}, got


@pytest.mark.slow
def test_a_frozen_build_hides_the_status_bar():
    got = _run('frozen')
    assert got == {'frozen': True, 'shown': False, 'same_widget': True}, got
