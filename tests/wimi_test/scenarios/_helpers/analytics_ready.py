"""Open the analytics dashboard and wait until its own start-up has finished.

``goto`` returns once the bridge is ready, which is not when the page is.
``window.dashboard`` is only created on ``DOMContentLoaded`` and its
``init()`` then loads the exam filter, the per-exam config, the dimension
analytics and every card before setting ``isReady``. A scenario that drives
``window.dashboard`` before that either finds no global or has its own
``currentExamFilter`` / ``initializeDimensionAnalytics()`` overwritten by the
page's start-up still running. Measured while moving to Qt 6.11 (#993): two
scenarios failed that way 2 runs in 3 on Chromium 140 ("no dashboard global",
and "the dashboard did not see a dimensional exam"), never seen on 130.
"""
from __future__ import annotations

from wimi_test.page import WimiPage


def goto_analytics(page: WimiPage, *, timeout_ms: int = 30000, **goto_kwargs) -> None:
    # A second goto to the page already open returns before the new document
    # commits, so the OLD dashboard's isReady would answer. Mark the old
    # document and wait for the mark to be gone as well.
    try:
        page.eval_js("window.__wimiOldAnalyticsDoc = true")
    except Exception:
        pass
    page.goto("analytics", **goto_kwargs)
    elapsed = 0
    while elapsed < timeout_ms:
        if page.eval_js("!window.__wimiOldAnalyticsDoc"
                        " && !!(window.dashboard && window.dashboard.isReady)"):
            return
        page.wait_for_timeout(100)
        elapsed += 100
    raise AssertionError("the analytics dashboard never finished starting (isReady)")
