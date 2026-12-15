"""Where the main window opens, and how small it may get.

Students reported two things about the window: it could not be made small
enough to share the screen, and it opened at the same odd spot every time
instead of where they had left it.

Measured before this module, on master ``d2df6e2e``: the window asked for
1400x900 at (100, 100) on every launch and refused to go below 800x600.
On a 1280x720 logical screen (a 1920x1080 panel at 150%, the common laptop)
half the screen is 640 px wide, so snapping WIMI to one half could not work,
and 1400x900 is larger than the whole work area.

The rules here:

- **The size and place are remembered per installation**, in the master
  database's ``app_settings`` (key ``window.geometry``). Master is never packed
  into a ``.wimi`` archive, and a window position describes this machine's
  screens, so it must not travel with a profile (the device-id rule, #126).
  The value is Qt's own ``saveGeometry()`` blob, base64-encoded, so the
  maximised state and the screen it was on come back with it.
- **A remembered place that no longer reaches a screen is dropped**: an
  unplugged monitor must not open WIMI where nobody can see it. The test is
  that the top strip of the window, where the title bar is, lies on some
  screen, because that is what a student drags to bring it back.
- **The first launch fits the screen**: 90% of the available area, at most
  1400x900, centred. Never larger than the screen.
- **The floor is 600x400**, low enough for half of a 1280-wide screen.
- **Test mode uses none of this.** ``run_application`` turns it on;
  ``_run_test_mode`` does not, so every scenario still gets the fixed
  1400x900 request the suite's viewport figures are measured against.
"""

from __future__ import annotations

import base64
import binascii
import logging
from typing import Iterable, Optional, Tuple

from PyQt6.QtCore import QByteArray, QRect

logger = logging.getLogger(__name__)

SETTING_KEY = 'window.geometry'

MIN_WIDTH = 600
MIN_HEIGHT = 400

DEFAULT_MAX_WIDTH = 1400
DEFAULT_MAX_HEIGHT = 900
DEFAULT_SCREEN_FRACTION = 0.9

# How much of the window's top strip must lie on a screen for a remembered
# place to count as reachable. Enough to grab the title bar.
_TITLE_STRIP_HEIGHT = 30
_MIN_GRAB_WIDTH = 120


def default_rect(available: QRect) -> QRect:
    """The first-launch window: fits ``available``, centred, never too small.

    ``available`` is a screen's available geometry (the work area, without
    the taskbar or dock).
    """
    width = min(DEFAULT_MAX_WIDTH, int(available.width() * DEFAULT_SCREEN_FRACTION))
    height = min(DEFAULT_MAX_HEIGHT, int(available.height() * DEFAULT_SCREEN_FRACTION))
    # A screen smaller than the floor still gets the floor; the window
    # manager will clamp, which is better than an unusable window.
    width = max(width, MIN_WIDTH)
    height = max(height, MIN_HEIGHT)
    left = available.left() + max(0, (available.width() - width) // 2)
    top = available.top() + max(0, (available.height() - height) // 2)
    return QRect(left, top, width, height)


def is_reachable(frame: QRect, screens: Iterable[QRect]) -> bool:
    """Whether the top strip of ``frame`` lies on one of ``screens``.

    ``screens`` are available geometries. The strip is the title bar's
    height; a window whose title bar is off every screen cannot be dragged
    back by the student, even if part of its body shows.
    """
    strip = QRect(frame.left(), frame.top(), frame.width(), _TITLE_STRIP_HEIGHT)
    need = min(_MIN_GRAB_WIDTH, frame.width())
    for screen in screens:
        overlap = strip.intersected(screen)
        if overlap.width() >= need and overlap.height() >= _TITLE_STRIP_HEIGHT // 2:
            return True
    return False


def encode(blob: bytes) -> str:
    return base64.b64encode(bytes(blob)).decode('ascii')


def decode(text: Optional[str]) -> Optional[bytes]:
    if not text:
        return None
    try:
        return base64.b64decode(text.encode('ascii'), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None


def _screens(app) -> Tuple[list, Optional[QRect]]:
    screens = [s.availableGeometry() for s in app.screens()]
    primary = app.primaryScreen()
    return screens, (primary.availableGeometry() if primary is not None else None)


def restore(window, master_db, app) -> str:
    """Put ``window`` where it was last closed, or at the first-launch size.

    Call before ``window.show()``. Returns what it did, for logging and
    tests: ``'restored'``, ``'default'`` (nothing remembered) or
    ``'unreachable'`` (remembered, but off every screen now).
    """
    screens, primary = _screens(app)
    blob = None
    if master_db is not None:
        try:
            row = master_db.get_setting(SETTING_KEY)
            blob = decode(row.setting_value if row is not None else None)
        except Exception as exc:  # noqa: BLE001 - a bad row must not stop launch
            logger.warning("Could not read the saved window place: %s", exc)

    outcome = 'default'
    if blob is not None and window.restoreGeometry(QByteArray(blob)):
        if window.isMaximized() or window.isFullScreen():
            return 'restored'
        if is_reachable(window.geometry(), screens):
            return 'restored'
        outcome = 'unreachable'

    if primary is not None:
        window.setGeometry(default_rect(primary))
    return outcome


def save(window, master_db) -> bool:
    """Remember where ``window`` is. Never raises: closing must not fail."""
    if master_db is None or getattr(master_db, '_read_only', False):
        return False
    try:
        master_db.set_setting(
            SETTING_KEY,
            encode(window.saveGeometry().data()),
            description=(
                "The main window's size and place on this machine's screens. "
                "Kept in the master database so it never travels in a .wimi."
            ),
        )
        return True
    except Exception as exc:  # noqa: BLE001 - close must not raise
        logger.warning("Could not save the window place: %s", exc)
        return False
