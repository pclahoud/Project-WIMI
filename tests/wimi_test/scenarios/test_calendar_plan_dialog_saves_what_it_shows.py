"""The Calendar's Plan dialog saves what it shows (#1043 edit half, #1044,
#1047, #1048, #1050).

- **#1043**: *Edit* on an occurrence of a weekly series with no row of its
  own sent ``id`` null, which arrived as 0, and Save showed *"Planned
  session 0 does not exist"*. Edit now materialises that occurrence's row
  first, as Skip does, and edits only that date. (Start no longer
  materialises it; since #1058 the start itself does.)
- **#1044**: an occurrence's own row could be moved to another day, where
  the calendar (which finds it by series and day) drew it nowhere. The date
  field on an occurrence is now read-only and says why.
- **#1047**: a template's values came back after the student cleared them,
  and switching templates kept the first one's. A template now fills the
  form when chosen, and Save sends exactly the form.
- **#1048**: *Ends on* a date before the start, or *After 0 sessions*,
  closed the dialog and saved a series drawn nowhere. Both are refused with a
  sentence and nothing is saved.
- **#1050**: editing a 30-minute plan showed *Untimed* (30 is not a preset)
  and Save wrote NULL over the length.

Buttons are pressed with real (hit-tested) clicks; text goes in through the
locator's ``fill``. A ``<select>`` has no hit-testable option list under
CDP, so a choice is made by setting its value and dispatching ``change``,
which is what the browser does when a student picks an option.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_READY = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)
_OPEN = "!document.getElementById('cal-plan-modal').hidden"
_CLOSED = "document.getElementById('cal-plan-modal').hidden"


def _wait(page: WimiPage, expr: str, *, what: str, tries: int = 300) -> None:
    for _ in range(tries):
        if page.eval_js(expr):
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def _choose(page: WimiPage, select_id: str, value: str) -> None:
    page.eval_js(
        f"(() => {{ const s = document.getElementById('{select_id}'); s.value = '{value}';"
        " s.dispatchEvent(new Event('change', {bubbles: true})); })()")


def _open_calendar(page: WimiPage) -> None:
    page.goto("calendar")
    _wait(page, _READY, what="the calendar gate to release")


def _open_day(page: WimiPage, day: date) -> None:
    page.locator(css=f'#cal-grid td[data-date="{day.isoformat()}"]').click()
    _wait(page, "document.querySelectorAll('#cal-day-list .cal-day-actions').length > 0",
          what="the day panel to list the plan", tries=100)


def _press_edit(page: WimiPage) -> None:
    page.locator(css="#cal-day-list .cal-day-actions button:nth-child(2)").click()
    _wait(page, _OPEN, what="the Edit dialog", tries=50)
    assert page.eval_js("document.getElementById('cal-plan-title').textContent") == "Edit plan"


def _save(page: WimiPage) -> None:
    page.locator(css="#cal-plan-save").click()


@pytest.mark.slow
@pytest.mark.regression
def test_editing_an_occurrence_edits_that_date_and_cannot_move_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """#1043 (edit half) and #1044's dialog half."""
    db = wimi_session.user.db
    today = date.today()
    series = db.create_planned_session(today - timedelta(days=7), title="Weekly",
                                       recurrence_rule="FREQ=WEEKLY")
    assert db.get_calendar_range(today, today)["planned"][0]["id"] is None

    _open_calendar(wimi_page)
    _open_day(wimi_page, today)
    _press_edit(wimi_page)

    date_field = wimi_page.eval_js("""(() => { const d = document.getElementById('cal-plan-date');
        const h = document.getElementById('cal-plan-date-hint');
        return {readOnly: d.readOnly, describedBy: d.getAttribute('aria-describedby'),
                hint: h.classList.contains('hidden') ? null : h.textContent}; })()""")
    assert date_field["readOnly"] is True and date_field["describedBy"] == "cal-plan-date-hint", date_field
    assert "stays on its own day" in (date_field["hint"] or ""), date_field

    wimi_page.locator(css="#cal-plan-title-input").fill("Just today")
    _save(wimi_page)
    _wait(wimi_page, _CLOSED, what="the dialog to close after Save", tries=100)

    rows = db.fetchall("SELECT id, title, planned_date, recurrence_parent_id FROM planned_sessions ORDER BY id")
    assert [(r["title"], r["planned_date"], r["recurrence_parent_id"]) for r in rows] == [
        ("Weekly", (today - timedelta(days=7)).isoformat(), None),
        ("Just today", today.isoformat(), series["id"]),
    ], rows
    assert [p["title"] for p in db.get_calendar_range(today + timedelta(days=7), today + timedelta(days=7))["planned"]] == ["Weekly"]



@pytest.mark.slow
@pytest.mark.regression
def test_a_length_that_is_not_a_preset_survives_an_edit(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """#1050. Also #1044's control: a plain plan's date stays editable."""
    db = wimi_session.user.db
    day = date.today()
    plan = db.create_planned_session(day, title="AI block", planned_duration_minutes=30)

    _open_calendar(wimi_page)
    _open_day(wimi_page, day)
    _press_edit(wimi_page)
    assert wimi_page.eval_js("document.getElementById('cal-plan-duration').value") == "30"
    assert wimi_page.eval_js("""(() => ({ro: document.getElementById('cal-plan-date').readOnly,
        hidden: document.getElementById('cal-plan-date-hint').classList.contains('hidden')}))()""") == {
        "ro": False, "hidden": True}
    wimi_page.locator(css="#cal-plan-notes").fill("only the notes changed")
    _save(wimi_page)
    _wait(wimi_page, _CLOSED, what="the dialog to close after Save", tries=100)

    row = db.get_planned_session(plan["id"])
    assert (row["planned_duration_minutes"], row["notes"]) == (30, "only the notes changed")


@pytest.mark.slow
@pytest.mark.regression
def test_a_template_fills_the_form_and_save_sends_the_form(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    """#1047: switching templates replaces the first one's values, and a
    field cleared after choosing one stays cleared."""
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="Template Exam")
    morning = db.create_session_template("Morning UW", exam_context_id=exam.id,
                                         default_start_time="07:00", default_duration_minutes=60,
                                         default_questions=40)
    evening = db.create_session_template("Evening Amboss")
    day = date.today() + timedelta(days=2)

    _open_calendar(wimi_page)
    wimi_page.locator(css="#cal-plan").click()
    _wait(wimi_page, _OPEN, what="the Plan dialog", tries=50)
    wimi_page.locator(css="#cal-plan-date").fill(day.isoformat())

    _choose(wimi_page, "cal-plan-template", str(morning["id"]))
    _choose(wimi_page, "cal-plan-template", str(evening["id"]))
    form = wimi_page.eval_js("""(() => ({exam: document.getElementById('cal-plan-exam').value,
        time: document.getElementById('cal-plan-time').value,
        duration: document.getElementById('cal-plan-duration').value,
        questions: document.getElementById('cal-plan-questions').value,
        title: document.getElementById('cal-plan-title-input').value}))()""")
    assert form == {"exam": "", "time": "", "duration": "", "questions": "", "title": "Evening Amboss"}, form
    _save(wimi_page)
    _wait(wimi_page, _CLOSED, what="the dialog to close after Save", tries=100)
    first = db.fetchone("SELECT * FROM planned_sessions ORDER BY id DESC LIMIT 1")
    assert (first["template_id"], first["title"], first["planned_start_time"],
            first["planned_duration_minutes"], first["planned_questions"], first["exam_context_id"]) == (
        evening["id"], "Evening Amboss", None, None, None, None), dict(first)

    # A field cleared after choosing a template stays cleared.
    wimi_page.locator(css="#cal-plan").click()
    _wait(wimi_page, _OPEN, what="the Plan dialog again", tries=50)
    wimi_page.locator(css="#cal-plan-date").fill(day.isoformat())
    _choose(wimi_page, "cal-plan-template", str(morning["id"]))
    _wait(wimi_page, "document.getElementById('cal-plan-time').value === '07:00'",
          what="the template to fill the time", tries=50)
    wimi_page.locator(css="#cal-plan-time").fill("")
    _choose(wimi_page, "cal-plan-exam", "")
    wimi_page.locator(css="#cal-plan-title-input").fill("")
    _save(wimi_page)
    _wait(wimi_page, _CLOSED, what="the dialog to close after Save", tries=100)
    second = db.fetchone("SELECT * FROM planned_sessions ORDER BY id DESC LIMIT 1")
    assert (second["template_id"], second["exam_context_id"], second["planned_start_time"],
            second["title"], second["planned_duration_minutes"]) == (
        morning["id"], None, None, None, 60), dict(second)


@pytest.mark.slow
@pytest.mark.regression
@pytest.mark.parametrize("end, value, fragment", [
    ("until", -7, "cannot end before it starts"),
    ("count", 0, "1 to 520 sessions"),
])
def test_a_series_that_falls_on_no_day_is_refused_in_the_dialog(
    wimi_session: WimiTestSession, wimi_page: WimiPage, end: str, value: int, fragment: str,
) -> None:
    """#1048."""
    db = wimi_session.user.db
    start = date.today() + timedelta(days=7)

    _open_calendar(wimi_page)
    wimi_page.locator(css="#cal-plan").click()
    _wait(wimi_page, _OPEN, what="the Plan dialog", tries=50)
    wimi_page.locator(css="#cal-plan-date").fill(start.isoformat())
    wimi_page.locator(css="#cal-plan-repeat").click()
    _choose(wimi_page, "cal-repeat-end", end)
    if end == "until":
        wimi_page.locator(css="#cal-repeat-until").fill((start + timedelta(days=value)).isoformat())
    else:
        wimi_page.locator(css="#cal-repeat-count").fill(str(value))
    _save(wimi_page)
    _wait(wimi_page, "!document.getElementById('cal-plan-error').classList.contains('hidden')",
          what="the dialog to say why", tries=100)

    assert fragment in wimi_page.eval_js("document.getElementById('cal-plan-error').textContent")
    assert wimi_page.eval_js(_OPEN) is True
    assert db.fetchall("SELECT id FROM planned_sessions") == []
