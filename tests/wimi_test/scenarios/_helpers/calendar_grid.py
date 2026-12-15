"""Shared driving for the calendar grid scenarios (#1049, #1051, #1053-#1056).

Opening the page on a pinned day with ``?date=`` (so a scenario never
depends on what weekday today is), waiting for the gate, and the few reads
every one of them makes. ``window.CalendarState`` is a window property on
purpose (calendar.js); every other probe reads the DOM.
"""
from __future__ import annotations

from datetime import date, timedelta

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

READY = (
    "(() => { const g = document.querySelector('[data-page-gated]');"
    " return !!g && !g.hasAttribute('inert') && !!window.CalendarState"
    " && window.CalendarState.isLoading === false; })()"
)

ACTIVE = ("(() => { const a = document.activeElement;"
          " if (!a || a === document.body) return {tag: 'BODY'};"
          " return {tag: a.tagName, id: a.id || null, text: (a.textContent || '').trim().slice(0, 40),"
          "  date: a.getAttribute('data-date'), visible: a.offsetParent !== null,"
          "  inPlan: !!a.closest('#cal-plan-modal'), inRemove: !!a.closest('#cal-remove-modal'),"
          "  plannedId: (a.closest('[data-planned-id]') || {getAttribute: () => null})"
          "    .getAttribute('data-planned-id') }; })()")


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def wait(page: WimiPage, expr: str, *, what: str, tries: int = 300):
    for _ in range(tries):
        value = page.eval_js(expr)
        if value:
            return value
        page.wait_for_timeout(100)
    raise AssertionError(f"timed out waiting for {what}")


def open_calendar(session: WimiTestSession, page: WimiPage, *, view: str = "week",
                  weekends: bool = True, day: str | None = None) -> None:
    session.user.db.update_preferences(calendar_default_view=view,
                                       show_weekend_in_calendar=weekends)
    page.goto("calendar", query={"date": day} if day else None)
    wait(page, READY, what="the calendar gate to release")


def active(page: WimiPage) -> dict:
    return page.eval_js(ACTIVE)


def wait_active(page: WimiPage, predicate, *, what: str, tries: int = 50) -> dict:
    got = None
    for _ in range(tries):
        got = active(page)
        if predicate(got):
            return got
        page.wait_for_timeout(100)
    raise AssertionError(f"focus is on {got!r}, expected {what}")


def cell(page: WimiPage, day: str) -> dict:
    """What one day's cell shows: chip kinds and texts, buttons, its label."""
    return page.eval_js(
        "(() => { const td = document.querySelector('#cal-grid td[data-date=\"%s\"]');"
        " if (!td) return null;"
        " const chips = [...td.querySelectorAll('.cal-event')];"
        " return { kinds: chips.map(c => c.getAttribute('data-kind')),"
        "   texts: chips.map(c => c.textContent.trim()),"
        "   sessionIds: chips.map(c => c.getAttribute('data-session-id')).filter(Boolean),"
        "   more: [...td.querySelectorAll('.cal-more')].map(b => b.textContent.trim()),"
        "   label: td.getAttribute('aria-label'), tabindex: td.tabIndex,"
        "   hidden: td.hidden }; })()" % day)


def click_at(page: WimiPage, x: float, y: float) -> None:
    """A real mouse click at viewport coordinates (the locator's own shape)."""
    tab = page.tab
    tab.Input.dispatchMouseEvent(type="mouseMoved", x=x, y=y, button="none")
    tab.Input.dispatchMouseEvent(type="mousePressed", x=x, y=y, button="left", clickCount=1)
    tab.Input.dispatchMouseEvent(type="mouseReleased", x=x, y=y, button="left", clickCount=1)
    page.wait_for_timeout(80)
