"""Regression: a chart the student switched off is not loaded (#204).

``loadAllData`` used to await every card's loader, and only afterwards did
``applyChartVisibility`` / ``applyPreferenceVisibility`` hide the switched-off
ones with CSS. So switching a chart off removed no bridge call, no SQL and no
DOM: the student kept paying for the card they had said they did not want.

What is asserted, all against the bridge call log WIMI records in test mode:

* **Off through the real Settings path** -> the chart's slot is never called
  on the dashboard. The checkbox is cleared and saved with hit-tested clicks on
  Settings -> Dashboard & Analytics -> Per-Exam Analytics Configuration. (The
  exam ``<select>`` is set by value plus a ``change`` event: a native select's
  popup is not DOM and cannot be hit-tested.)
* **On again** through the same path -> the slot IS called and the card draws,
  so switching a chart back on never shows a blank card.
* **Control** -> a chart that is still on has its slot called in the same run.
  Without it the first assertion would pass against a dashboard that loaded
  nothing at all.
* **The student-wide switch (#504)** hides the same chart for every exam, and
  the skip reads that answer too, not only the per-exam checkboxes.

The chart is Study Activity (``getActivityHeatmap``), which also draws the
streak cards: both live in the one section, so one switch hides both and the
loader has nothing left to draw.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers.page_gate import wait_for_release
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

HIDDEN_SLOT = "getActivityHeatmap"
CONTROL_SLOT = "getDifficultyDistribution"
CHART_KEY = "activity_heatmap"


@pytest.fixture
def exam_id(wimi_session: WimiTestSession) -> int:
    db = wimi_session.user.db
    exam = db.create_exam_context(
        exam_name="W204 Exam", exam_description="Issue #204",
        hierarchy_levels=["System", "Topic"],
    )
    node = db.create_subject_node(
        exam_context=exam.exam_name, name="Cardiology", level_type="System",
    )
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=2, total_incorrect=2,
        session_name="W204", date_encountered=date.today(),
    )
    for answer in ("a", "c"):
        db.create_question_entry(
            review_session_id=session.id, user_answer=answer,
            correct_answer="b", primary_subject_ids=[node.id],
        )
    db.conn.commit()
    return exam.id


def _wait(page: WimiPage, js: str, what: str, timeout_ms: int = 30000) -> None:
    waited = 0
    while waited < timeout_ms:
        if page.eval_js(js) is True:
            return
        page.wait_for_timeout(50)
        waited += 50
    raise AssertionError(f"timed out waiting for {what}")


def _set_chart_in_settings(page: WimiPage, exam_id: int, *, on: bool) -> None:
    page.goto("settings")
    wait_for_release(page)
    page.locator(css='.settings-nav-item[data-panel="dashboard_analytics"]').click()
    _wait(page, "document.querySelector('.settings-panel[data-panel=\"dashboard_analytics\"]')"
                ".classList.contains('active')", "the analytics panel to open")
    page.eval_js(
        "(() => { const s = document.getElementById('analytics_exam_selector');"
        " s.value = %s; s.dispatchEvent(new Event('change')); })()"
        % json.dumps(str(exam_id)))
    box = f'[data-testid="settings-analytics-chart-{CHART_KEY}"]'
    _wait(page, f"!!document.querySelector('{box}')", "the chart checkboxes to render")
    if page.eval_js(f"document.querySelector('{box}').checked") is not on:
        page.locator(testid=f"settings-analytics-chart-{CHART_KEY}").click()
    assert page.eval_js(f"document.querySelector('{box}').checked") is on, (
        "the hit-tested click did not change the checkbox")
    mark = page.mark_bridge_calls()
    page.locator(testid="settings-analytics-save-exam-config").click()
    page.wait_for_bridge_call("updateExamAnalyticsConfig", since_ts=mark,
                              timeout_ms=15000)


def _open_dashboard(page: WimiPage, exam_id: int) -> list[str]:
    """Open the dashboard and return the slots it called while loading."""
    mark = page.mark_bridge_calls()
    page.goto("analytics", query={"exam": exam_id})
    _wait(page, "!!(window.dashboard && window.dashboard.isReady)",
          "the dashboard to finish init()")
    return [c.get("method") for c in page.get_bridge_calls(since_ts=mark)]


HEATMAP_STATE = """
(() => {
  const sec = document.querySelector('.heatmap-section');
  const map = document.getElementById('activityHeatmap');
  const streak = document.getElementById('streakStats');
  return JSON.stringify({
    shown: !!sec && getComputedStyle(sec).display !== 'none'
           && sec.getBoundingClientRect().height > 0,
    heatmap_nodes: map ? map.querySelectorAll('*').length : -1,
    streak_text: streak ? streak.innerText.trim() : null,
  });
})()
"""


@pytest.mark.slow
@pytest.mark.regression
def test_a_chart_switched_off_in_settings_is_not_loaded(
    wimi_page: WimiPage, exam_id: int,
) -> None:
    _set_chart_in_settings(wimi_page, exam_id, on=False)
    called = _open_dashboard(wimi_page, exam_id)

    assert CONTROL_SLOT in called, (
        f"control: {CONTROL_SLOT} (a chart still switched on) was not called "
        f"while the dashboard loaded, so the log says nothing; saw {called}")
    assert HIDDEN_SLOT not in called, (
        f"Study Activity is switched off for this exam and the dashboard "
        f"still called {HIDDEN_SLOT} -- the card is loaded and then hidden "
        f"with CSS (#204). Calls: {called}")
    state = json.loads(wimi_page.eval_js(HEATMAP_STATE))
    assert not state["shown"], f"the switched-off section is displayed: {state}"
    assert state["heatmap_nodes"] == 0, (
        f"the switched-off heatmap was built anyway: {state}")


@pytest.mark.slow
@pytest.mark.regression
def test_switching_it_back_on_loads_and_draws_it(
    wimi_page: WimiPage, exam_id: int,
) -> None:
    _set_chart_in_settings(wimi_page, exam_id, on=False)
    _open_dashboard(wimi_page, exam_id)
    _set_chart_in_settings(wimi_page, exam_id, on=True)
    called = _open_dashboard(wimi_page, exam_id)

    assert HIDDEN_SLOT in called, (
        f"Study Activity was switched back on and {HIDDEN_SLOT} was not "
        f"called: the card would show blank. Calls: {called}")
    _wait(wimi_page,
          "document.querySelectorAll('#activityHeatmap *').length > 0",
          "the heatmap to draw")
    state = json.loads(wimi_page.eval_js(HEATMAP_STATE))
    assert state["shown"] and state["heatmap_nodes"] > 0 and state["streak_text"], (
        f"switched back on, the Study Activity card is not drawn: {state}")


@pytest.mark.slow
@pytest.mark.regression
def test_the_student_wide_switch_is_read_too(
    wimi_page: WimiPage, wimi_session: WimiTestSession, exam_id: int,
) -> None:
    """Settings' 'time analytics' master switch hides it for every exam (#504)."""
    db = wimi_session.user.db
    db.update_preferences(show_time_analytics=False)
    db.conn.commit()
    called = _open_dashboard(wimi_page, exam_id)

    assert CONTROL_SLOT in called, f"control: {CONTROL_SLOT} not called; saw {called}"
    assert HIDDEN_SLOT not in called, (
        f"show_time_analytics is off and {HIDDEN_SLOT} was still called. The "
        f"skip must read the same answer applyPreferenceVisibility hides with. "
        f"Calls: {called}")
