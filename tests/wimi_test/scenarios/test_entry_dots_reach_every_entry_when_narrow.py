"""Every entry dot can be scrolled to on a narrow entry form (owner 2026-11-21).

The owner logged a 40-question block with the assistant panel open. The
entry form, sharing the window with the panel, was under 768 px wide, and
the first dots could not be reached. Under 768 px `entry.css` gives
`.entry-nav-dots` (a horizontal scroll box) `justify-content: center`;
centred flex content that overflows spills past the START edge, which a
scroll box cannot scroll to. `safe center` centres only while the dots fit.

Measured at 600 px with 40 dots: scrolled fully left, the first dot is
inside the box; scrolled fully right, the last one is.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.entry_header import seed_session
from _helpers.w114_form_ready import poll, wait_for_form_ready

N = 40

EDGES = """(() => {
  const box = document.getElementById('entry-dots');
  const dots = box.querySelectorAll('button');
  const read = () => {
    const b = box.getBoundingClientRect();
    const first = dots[0].getBoundingClientRect(), last = dots[dots.length - 1].getBoundingClientRect();
    return {firstIn: first.left >= b.left - 0.5 && first.right <= b.right + 0.5,
            lastIn: last.left >= b.left - 0.5 && last.right <= b.right + 0.5};
  };
  box.style.scrollBehavior = 'auto';
  box.scrollLeft = 0;
  const atStart = read();
  box.scrollLeft = box.scrollWidth;
  const atEnd = read();
  return {count: dots.length, overflows: box.scrollWidth > box.clientWidth,
          width: innerWidth, firstAtStart: atStart.firstIn, lastAtEnd: atEnd.lastIn};
})()"""


@pytest.mark.slow
@pytest.mark.regression
def test_every_dot_is_reachable_at_600_px(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    session_id = seed_session(wimi_session.user.db, name="Narrow Dots",
                              answers=[f"A{i}" for i in range(N - 1)], slots=N)
    wimi_page.goto("entry-form", query={"session_id": session_id})
    wimi_page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=600, height=700, deviceScaleFactor=0, mobile=False)
    try:
        wait_for_form_ready(wimi_page)
        assert poll(wimi_page, f"document.querySelectorAll('#entry-dots button').length === {N}",
                    timeout_ms=8000), "the dots never rendered"
        got = wimi_page.eval_js(EDGES)
        # The control: at this width the row must overflow, or the test
        # proves nothing about scrolling.
        assert got["count"] == N and got["overflows"] and got["width"] <= 600, got
        assert got["firstAtStart"], f"the first dot cannot be scrolled to: {got}"
        assert got["lastAtEnd"], f"the last dot cannot be scrolled to: {got}"
    finally:
        wimi_page.tab._tab.Emulation.clearDeviceMetricsOverride()
