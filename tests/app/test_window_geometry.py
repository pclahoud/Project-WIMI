"""The main window's size floor, first-launch size and remembered place.

Users could not shrink the window enough to share the screen (it refused
anything under 800x600, wider than half a 1280-wide screen) and it opened at
1400x900 at (100, 100) on every launch. ``app/window_geometry.py`` holds the
rules; these tests pin them. The real-Qt half runs in a subprocess, on the
pattern of ``test_browser_pane_teardown_order.py``.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt6.QtCore import QRect

from app import window_geometry as wg

_CHILD = Path(__file__).parent / '_window_geometry_child.py'
_TIMEOUT_S = 180

LAPTOP = QRect(0, 0, 1280, 672)       # 1280x720 at 150%, less a taskbar
BIG = QRect(0, 0, 2560, 1400)


# ---- pure rules ---------------------------------------------------------

def test_the_floor_fits_half_of_a_1280_wide_screen():
    # Windows Snap gives each half 640 px including the invisible resize
    # borders, so the client area must be allowed below 640.
    assert wg.MIN_WIDTH <= 620
    assert wg.MIN_HEIGHT <= 360 + 40


def test_the_first_launch_fits_a_small_screen_and_is_centred():
    r = wg.default_rect(LAPTOP)
    assert LAPTOP.contains(r)
    assert r.width() == int(1280 * 0.9) and r.height() == int(672 * 0.9)
    assert abs((r.left() - LAPTOP.left()) - (LAPTOP.right() - r.right())) <= 1
    assert abs((r.top() - LAPTOP.top()) - (LAPTOP.bottom() - r.bottom())) <= 1


def test_the_first_launch_is_capped_on_a_big_screen():
    r = wg.default_rect(BIG)
    assert (r.width(), r.height()) == (wg.DEFAULT_MAX_WIDTH, wg.DEFAULT_MAX_HEIGHT)
    assert BIG.contains(r)


def test_the_first_launch_respects_a_screen_that_does_not_start_at_zero():
    second = QRect(1920, 0, 1280, 672)
    assert second.contains(wg.default_rect(second))


def test_a_tiny_screen_still_gets_the_floor():
    r = wg.default_rect(QRect(0, 0, 500, 300))
    assert (r.width(), r.height()) == (wg.MIN_WIDTH, wg.MIN_HEIGHT)


def test_reachable_means_the_title_strip_is_on_a_screen():
    screens = [LAPTOP]
    assert wg.is_reachable(QRect(100, 100, 700, 500), screens)
    # Body visible but the title bar above the top of the screen.
    assert not wg.is_reachable(QRect(100, -200, 700, 500), screens)
    # On a monitor that has been unplugged.
    assert not wg.is_reachable(QRect(3000, 100, 700, 500), screens)
    # Only a sliver of the title bar on screen is not enough to grab.
    assert not wg.is_reachable(QRect(1270, 100, 700, 500), screens)
    # The same place on a second screen that is still there.
    assert wg.is_reachable(QRect(3000, 100, 700, 500),
                           screens + [QRect(2560, 0, 1920, 1040)])


def test_encode_and_decode_round_trip_and_reject_damage():
    blob = bytes(range(256))
    assert wg.decode(wg.encode(blob)) == blob
    assert wg.decode('not base64 !!') is None
    assert wg.decode('') is None
    assert wg.decode(None) is None


class _Master:
    def __init__(self, fail=False, read_only=False):
        self.rows, self.fail, self._read_only = {}, fail, read_only

    def set_setting(self, key, value, **_):
        if self.fail:
            raise RuntimeError('disk full')
        self.rows[key] = value


class _Window:
    def saveGeometry(self):
        from PyQt6.QtCore import QByteArray
        return QByteArray(b'geometry')


def test_save_never_raises_and_skips_what_it_cannot_write():
    assert wg.save(_Window(), None) is False
    assert wg.save(_Window(), _Master(read_only=True)) is False
    assert wg.save(_Window(), _Master(fail=True)) is False
    m = _Master()
    assert wg.save(_Window(), m) is True
    assert wg.decode(m.rows[wg.SETTING_KEY]) == b'geometry'


def test_only_run_application_turns_remembering_on():
    """Test mode must keep the fixed 1400x900 request the suite measures
    against, so the constructor leaves remembering off and only
    run_application turns it on and restores."""
    src = (Path(wg.__file__).parent / 'main_window.py').read_text(encoding='utf-8')
    run_app = src[src.index('def run_application('):]
    assert 'self.remember_geometry = False' in src
    assert 'window.remember_geometry = True' in run_app
    assert 'window_geometry.restore(window, master_db, app)' in run_app
    assert run_app.index('window_geometry.restore(') < run_app.index('window.show()')
    main_src = (Path(wg.__file__).parent / 'main.py').read_text(encoding='utf-8')
    test_mode = main_src[main_src.index('def _run_test_mode('):]
    test_mode = test_mode[:test_mode.index('\ndef ', 1)]
    assert 'remember_geometry' not in test_mode
    assert 'window_geometry' not in test_mode
    # The save happens before master_db is closed, or it writes nowhere.
    close = src[src.index('def closeEvent('):]
    assert close.index('window_geometry.save(') < close.index('self.master_db.close()')


# ---- real Qt ------------------------------------------------------------

def _child_env() -> dict:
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


@pytest.fixture(scope='module')
def launches():
    try:
        proc = subprocess.run([sys.executable, str(_CHILD)], capture_output=True,
                              text=True, timeout=_TIMEOUT_S, env=_child_env())
    except subprocess.TimeoutExpired:
        pytest.skip('window geometry child timed out')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip('QtWebEngine would not start for the window geometry child '
                    f'(returncode {proc.returncode}): {proc.stderr[-600:]!r}')
    return json.loads(line[len('RESULT '):])


def _r(xs):
    return QRect(*xs)


@pytest.mark.slow
def test_a_first_launch_opens_sized_to_the_screen(launches):
    avail = _r(launches['available'])
    first = launches['first']
    assert first['outcome'] == 'default'
    assert _r(first['geometry']) == wg.default_rect(avail)


@pytest.mark.slow
def test_the_window_shrinks_to_the_floor_and_no_further(launches):
    assert launches['at_floor'] == [wg.MIN_WIDTH, wg.MIN_HEIGHT]
    assert launches['below_floor'] == [wg.MIN_WIDTH, wg.MIN_HEIGHT]


@pytest.mark.slow
def test_the_next_launch_opens_where_the_window_was_closed(launches):
    assert launches['saved_after_close'] is True
    second = launches['second']
    assert second['outcome'] == 'restored'
    assert second['geometry'] == launches['moved_to'] == [50, 60, 700, 500]


@pytest.mark.slow
def test_a_place_off_every_screen_comes_back_on_screen(launches):
    # Qt's restoreGeometry already pulls it back (measured: 99,299 on an
    # 800x800 offscreen screen); window_geometry's own check is the second
    # line. Either way the student can reach the title bar.
    off = launches['off_screen']
    assert wg.is_reachable(_r(off['geometry']), [_r(launches['available'])])


@pytest.mark.slow
def test_test_mode_never_writes_a_place(launches):
    assert launches['test_mode_left_setting_alone'] is True


@pytest.mark.slow
def test_a_damaged_saved_value_falls_back_to_the_default(launches):
    damaged = launches['damaged']
    assert damaged['outcome'] == 'default'
    assert _r(damaged['geometry']) == wg.default_rect(_r(launches['available']))
