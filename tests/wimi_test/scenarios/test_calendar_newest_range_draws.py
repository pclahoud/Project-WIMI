"""Only the newest range load draws (#1055, #799's pattern).

``reload``/``loadRange`` kept no request token, so an older range's
response arriving after a newer one overwrote ``state.planned`` and the
newer view was drawn with the wrong week's data.

Forced, not hoped for: the page's ``api.getCalendarRange`` is wrapped so the
FIRST call after arming answers 1.5 s late. Next is pressed twice with real
clicks; the second week loads at once and draws its plan, then the first
week's late answer lands. The plan must still be on screen after that.
The positive control is the chip being drawn before the late answer lands,
so a page that never drew it cannot pass.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.calendar_grid import monday_of, open_calendar, wait

_ARM = """
(() => {
  const real = api.getCalendarRange.bind(api);
  window.__calCalls = [];
  let first = true;
  api.getCalendarRange = function (start, end, params) {
    const delay = first ? 1500 : 0;
    first = false;
    window.__calCalls.push(start);
    return real(start, end, params).then(data =>
      new Promise(resolve => setTimeout(() => {
        window.__calCalls.push('answered ' + start); resolve(data); }, delay)));
  };
  return true;
})()
"""


@pytest.mark.slow
@pytest.mark.regression
def test_a_late_older_range_does_not_overwrite_the_newer_view(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Race Exam")
    start = monday_of(date.today() + timedelta(days=21))
    target = start + timedelta(days=14)
    db.create_planned_session(target + timedelta(days=2), exam_context_id=exam.id, title="Two weeks on")

    open_calendar(wimi_session, wimi_page, day=start.isoformat())
    assert wimi_page.eval_js(_ARM) is True
    wimi_page.locator(css="#cal-next").click()
    wimi_page.locator(css="#cal-next").click()

    chip = (f"#cal-grid td[data-date=\"{(target + timedelta(days=2)).isoformat()}\"]"
            " .cal-event[data-kind=\"planned\"]")
    # Positive control: the newer week draws its plan before the late answer.
    wait(wimi_page, f"!!document.querySelector('{chip}')", what="the newer week's plan", tries=14)
    first_week = (start + timedelta(days=7)).isoformat()
    wait(wimi_page, f"window.__calCalls.includes('answered {first_week}')",
         what="the older week's late answer", tries=40)
    wimi_page.wait_for_timeout(300)
    assert wimi_page.eval_js(f"!!document.querySelector('{chip}')"), (
        "the older week's late answer overwrote the newer view: "
        + str(wimi_page.eval_js("window.__calCalls")))
    assert wimi_page.eval_js("window.CalendarState.rangeStart") == target.isoformat()
