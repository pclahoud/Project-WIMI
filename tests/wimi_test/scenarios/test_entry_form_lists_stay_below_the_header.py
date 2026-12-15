"""An open list on the entry form never paints over the sticky header (#1133).

The subject lists, the error-type list and its palette sit at z-index 120 so
they draw over the sticky header and footer (z-index 100) when they open near
either one. Measured on the reported screen at 1400x856: with the error-type
palette open, the first wheel turn over it ran the palette to its end and
every later turn scrolled the page instead, carrying the open palette up and
over the header.

Two halves, one test each, because they fail for different reasons:

* the palette keeps a wheel turn that reaches its end (``overscroll-behavior:
  contain``), so the page does not move under it;
* a list whose field the page HAS scrolled under the header, by any other
  route, is closed (``initDropdownScrollGuard``).

The wheel is a real ``Input.dispatchMouseEvent`` ``mouseWheel`` at the
palette's centre, because a ``scrollTop`` assignment does not chain and would
pass against the unfixed page.
"""
from __future__ import annotations

import pytest

from _helpers.subject_search import (
    open_entry_form, poll, seed_exam, subject, type_query)
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

_GEOMETRY_JS = """(() => {
    const p = document.getElementById('tag-palette');
    const header = document.querySelector('.entry-header');
    const anchor = p.closest('.fact-dropdown-anchor');
    const r = p.getBoundingClientRect();
    return {
        open: !p.hidden,
        paletteTop: r.top,
        paletteCx: r.left + r.width / 2,
        paletteCy: r.top + Math.min(r.height, window.innerHeight - r.top) / 2,
        paletteScroll: p.scrollTop,
        paletteRoom: p.scrollHeight - p.clientHeight,
        anchorTop: anchor.getBoundingClientRect().top,
        headerBottom: header.getBoundingClientRect().bottom,
        docScroll: document.scrollingElement.scrollTop,
        docRoom: document.scrollingElement.scrollHeight - window.innerHeight,
    };
})()"""


def _geometry(wimi_page: WimiPage) -> dict:
    return wimi_page.eval_js(_GEOMETRY_JS)


def _open_palette(wimi_session: WimiTestSession, wimi_page: WimiPage) -> dict:
    db = wimi_session.user.db
    exam = "Header Overlap Exam 1133"
    _exam_id, _axis, session_id = seed_exam(db, exam)
    subject(db, exam, "Cardiology", level="System")
    open_entry_form(wimi_page, session_id)
    wimi_page.locator(testid="entry-form-tags-search-input").click()
    geo = poll(
        wimi_page, lambda: _geometry(wimi_page),
        lambda g: bool(g) and g["open"] and g["paletteRoom"] > 0)
    assert geo and geo["open"], f"the error-type palette did not open: {geo}"
    # Without room to scroll inside the palette, the first test measures
    # nothing: there would be no end for a wheel turn to run past.
    assert geo["paletteRoom"] > 0, f"the palette has nothing to scroll: {geo}"
    assert geo["paletteTop"] >= geo["headerBottom"], f"opened under the header: {geo}"
    return geo


def _wheel(wimi_page: WimiPage, x: float, y: float, dy: int = 240) -> None:
    wimi_page.tab.Input.dispatchMouseEvent(
        type="mouseWheel", x=x, y=y, deltaX=0, deltaY=dy)
    wimi_page.wait_for_timeout(150)


@pytest.mark.slow
@pytest.mark.regression
def test_a_wheel_over_the_palette_does_not_scroll_the_page(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    before = _open_palette(wimi_session, wimi_page)
    assert before["docRoom"] > before["docScroll"], (
        f"the page cannot scroll at all, so a still page proves nothing: {before}")

    for _ in range(8):
        _wheel(wimi_page, before["paletteCx"], before["paletteCy"])
    after = _geometry(wimi_page)

    assert after["docScroll"] == before["docScroll"], (
        f"wheel turns past the palette's end scrolled the page: {before} -> {after}")
    assert after["open"] and after["paletteTop"] >= after["headerBottom"], after
    # Positive control: the wheel did reach the palette. Read against the
    # room measured while it was open, since a hidden palette reports none.
    assert after["paletteScroll"] >= before["paletteRoom"] - 1, (
        f"the wheel never scrolled the palette to its end: {after}")


@pytest.mark.slow
@pytest.mark.regression
def test_a_list_whose_field_scrolls_under_the_header_closes(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    before = _open_palette(wimi_session, wimi_page)
    need = before["anchorTop"] - before["headerBottom"] + 40
    assert before["docRoom"] - before["docScroll"] >= need, (
        f"the page cannot scroll the field under the header here: {before}")

    # A wheel turn outside the palette, over the page's own margin, scrolls
    # the document: the route overscroll-behavior does not cover.
    x = 8
    while _geometry(wimi_page)["anchorTop"] >= before["headerBottom"]:
        _wheel(wimi_page, x, before["paletteCy"])
        if _geometry(wimi_page)["docScroll"] >= before["docRoom"]:
            break
    after = poll(wimi_page, lambda: _geometry(wimi_page), lambda g: not g["open"],
                 timeout_ms=2000)
    assert after["anchorTop"] < after["headerBottom"], (
        f"the field never reached the header, so nothing was tested: {after}")
    assert not after["open"], (
        f"the palette is still open over the header: {before} -> {after}")


# ---- the subject search lists ---------------------------------------------
# Reported 2026-11-27 on the primary subject search, on a build before this
# fix: the same overlap as the palette's. entry.css's rule and the guard both
# already name `.subject-dropdown`; these two measure that rather than
# assume it.

_SUBJECT_JS = """(() => {
    const d = document.getElementById('primary-subject-dropdown');
    const header = document.querySelector('.entry-header');
    const anchor = d.closest('.fact-dropdown-anchor');
    const r = d.getBoundingClientRect();
    return {
        open: d.classList.contains('visible'),
        listTop: r.top,
        listCx: r.left + r.width / 2,
        listCy: r.top + Math.min(r.height, window.innerHeight - r.top) / 2,
        listScroll: d.scrollTop,
        listRoom: d.scrollHeight - d.clientHeight,
        anchorTop: anchor.getBoundingClientRect().top,
        headerBottom: header.getBoundingClientRect().bottom,
        docScroll: document.scrollingElement.scrollTop,
        docRoom: document.scrollingElement.scrollHeight - window.innerHeight,
    };
})()"""


def _subject_geometry(wimi_page: WimiPage) -> dict:
    return wimi_page.eval_js(_SUBJECT_JS)


def _open_subject_list(wimi_session: WimiTestSession, wimi_page: WimiPage) -> dict:
    db = wimi_session.user.db
    exam = "Subject List Exam 1133"
    _exam_id, _axis, session_id = seed_exam(db, exam)
    for name in ("botulinum", "tetani", "difficile", "perfringens", "septicum",
                 "sordellii", "novyi", "histolyticum", "ramosum", "innocuum",
                 "tertium", "butyricum"):
        subject(db, exam, f"Clostridium {name}", level="System")
    open_entry_form(wimi_page, session_id)
    type_query(wimi_page, "primary", "Clostri")
    geo = poll(
        wimi_page, lambda: _subject_geometry(wimi_page),
        lambda g: bool(g) and g["open"] and g["listRoom"] > 0)
    assert geo and geo["open"], f"the subject list did not open: {geo}"
    assert geo["listRoom"] > 0, f"the subject list has nothing to scroll: {geo}"
    assert geo["listTop"] >= geo["headerBottom"], f"opened under the header: {geo}"
    return geo


@pytest.mark.slow
@pytest.mark.regression
def test_a_wheel_over_the_subject_list_does_not_scroll_the_page(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    before = _open_subject_list(wimi_session, wimi_page)
    assert before["docRoom"] > before["docScroll"], (
        f"the page cannot scroll at all, so a still page proves nothing: {before}")

    for _ in range(8):
        _wheel(wimi_page, before["listCx"], before["listCy"])
    after = _subject_geometry(wimi_page)

    assert after["docScroll"] == before["docScroll"], (
        f"wheel turns past the list's end scrolled the page: {before} -> {after}")
    assert after["open"] and after["listTop"] >= after["headerBottom"], after
    assert after["listScroll"] >= before["listRoom"] - 1, (
        f"the wheel never scrolled the subject list to its end: {after}")


@pytest.mark.slow
@pytest.mark.regression
def test_a_subject_list_whose_field_scrolls_under_the_header_closes(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    before = _open_subject_list(wimi_session, wimi_page)
    need = before["anchorTop"] - before["headerBottom"] + 40
    assert before["docRoom"] - before["docScroll"] >= need, (
        f"the page cannot scroll the field under the header here: {before}")

    while _subject_geometry(wimi_page)["anchorTop"] >= before["headerBottom"]:
        _wheel(wimi_page, 8, before["listCy"])
        if _subject_geometry(wimi_page)["docScroll"] >= before["docRoom"]:
            break
    after = poll(wimi_page, lambda: _subject_geometry(wimi_page),
                 lambda g: not g["open"], timeout_ms=2000)
    assert after["anchorTop"] < after["headerBottom"], (
        f"the field never reached the header, so nothing was tested: {after}")
    assert not after["open"], (
        f"the subject list is still open over the header: {before} -> {after}")
