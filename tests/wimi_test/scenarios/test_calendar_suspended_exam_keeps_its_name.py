"""A suspended exam's plans and sessions keep their name and colour (#1054).

``loadExams`` read active exams only, while ``getCalendarRange`` returns
items of every exam, so a suspended exam's chips were labelled *No exam*
and painted the grey no-exam slot.

PR #1060 decided its items keep their name and colour and the legend names
it, marked "(suspended)", while it has something in view; it also left the
exam out of the Exam filter. The owner then decided (2026-11-17, on #1054,
"Filter only."): a suspended exam IS listed in the Exam filter, labelled
"(suspended)", so its existing plans can be viewed, and is NOT offered in
the Plan dialog's exam list, because it takes no new plans. The first test's
filter assertion moved with that decision; the second test drives it.

The active exam beside it is the control. A ``<select>`` has no
hit-testable option list under CDP, so the filter is operated as a keyboard
user does: focus it and press ArrowDown, real key events through
``Input.dispatchKeyEvent``, which change a closed select and fire
``change`` in Chromium on Linux and Windows. The Plan button gets a real
hit-tested click.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.calendar_grid import monday_of, open_calendar


@pytest.mark.slow
@pytest.mark.regression
def test_suspended_exam_items_are_labelled_and_coloured(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    kept = db.create_exam_context(exam_name="Active Exam")
    paused = db.create_exam_context(exam_name="Paused Exam")
    monday = monday_of(date.today() - timedelta(days=14))
    db.create_planned_session(monday, exam_context_id=paused.id, title="Paused plan")
    db.create_review_session(paused.id, 10, 3, date_encountered=monday + timedelta(days=1),
                             session_name="Paused session")
    db.create_planned_session(monday, exam_context_id=kept.id, title="Active plan")
    db.update_exam_context_settings(paused.id, is_active=False)

    open_calendar(wimi_session, wimi_page, day=monday.isoformat())
    chips = wimi_page.eval_js(
        "[...document.querySelectorAll('#cal-grid .cal-event')].map(c => ({"
        " text: c.textContent, series: c.getAttribute('data-series'),"
        " coloured: c.getAttribute('data-coloured') }))")
    by = {next(t for t in ("Paused plan", "Paused session", "Active plan") if t in c["text"]): c
          for c in chips}
    assert set(by) == {"Paused plan", "Paused session", "Active plan"}, chips
    for name in ("Paused plan", "Paused session"):
        assert "Paused Exam" in by[name]["text"] and "No exam" not in by[name]["text"], by[name]
        assert by[name]["series"] not in (None, "0") or by[name]["coloured"] == "exam", by[name]
    assert "Active Exam" in by["Active plan"]["text"]
    assert by["Paused plan"]["series"] != by["Active plan"]["series"], by

    options = wimi_page.eval_js(
        "[...document.querySelectorAll('#cal-exam-filter option')].map(o => o.textContent)")
    assert options == ["All exams", "Active Exam", "Paused Exam (suspended)"], options
    legend = wimi_page.eval_js(
        "[...document.querySelectorAll('#cal-legend-list li')].map(li => li.textContent.trim())")
    assert "Active Exam" in legend and "Paused Exam (suspended)" in legend, legend


def _press(page: WimiPage, key: str, code: str, keycode: int) -> None:
    page.tab.Input.dispatchKeyEvent(type="rawKeyDown", key=key, code=code,
                                    windowsVirtualKeyCode=keycode, nativeVirtualKeyCode=keycode)
    page.tab.Input.dispatchKeyEvent(type="keyUp", key=key, code=code,
                                    windowsVirtualKeyCode=keycode, nativeVirtualKeyCode=keycode)
    page.wait_for_timeout(80)


def _chip_texts(page: WimiPage) -> list:
    return page.eval_js(
        "[...document.querySelectorAll('#cal-grid .cal-event')].map(c => c.textContent)")


@pytest.mark.slow
@pytest.mark.regression
def test_a_suspended_exam_is_filtered_to_but_not_planned_for(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    kept = db.create_exam_context(exam_name="Active Exam")
    paused = db.create_exam_context(exam_name="Paused Exam")
    monday = monday_of(date.today() - timedelta(days=14))
    db.create_planned_session(monday, exam_context_id=paused.id, title="Paused plan")
    db.create_planned_session(monday, exam_context_id=kept.id, title="Active plan")
    db.update_exam_context_settings(paused.id, is_active=False)

    open_calendar(wimi_session, wimi_page, day=monday.isoformat())
    texts = _chip_texts(wimi_page)
    assert any("Paused plan" in t for t in texts) and any("Active plan" in t for t in texts), texts

    # Choose "Paused Exam (suspended)" in the filter from the keyboard.
    wimi_page.eval_js("document.getElementById('cal-exam-filter').focus()")
    target = "Paused Exam (suspended)"
    for _ in range(5):
        label = wimi_page.eval_js(
            "(() => { const s = document.getElementById('cal-exam-filter');"
            " return s.options[s.selectedIndex].textContent; })()")
        if label == target:
            break
        _press(wimi_page, "ArrowDown", "ArrowDown", 40)
    else:
        raise AssertionError(f"the Exam filter never reached {target!r}")
    for _ in range(100):
        state = wimi_page.eval_js(
            "({ filter: window.CalendarState.examFilter, loading: window.CalendarState.isLoading })")
        texts = _chip_texts(wimi_page)
        if state["filter"] == paused.id and not state["loading"] and not any("Active plan" in t for t in texts):
            break
        wimi_page.wait_for_timeout(100)
    assert state["filter"] == paused.id, state
    assert any("Paused plan" in t and "Paused Exam" in t for t in texts), texts
    assert not any("Active plan" in t for t in texts), texts

    # The Plan dialog does not offer it, even with the filter on it.
    wimi_page.locator(css="#cal-plan").click()
    for _ in range(50):
        if wimi_page.eval_js("!document.getElementById('cal-plan-modal').hidden"):
            break
        wimi_page.wait_for_timeout(100)
    dialog = wimi_page.eval_js(
        "(() => { const s = document.getElementById('cal-plan-exam');"
        " return { options: [...s.options].map(o => o.textContent), value: s.value }; })()")
    assert dialog["options"] == ["No exam", "Active Exam"], dialog
    assert dialog["value"] == "", dialog
