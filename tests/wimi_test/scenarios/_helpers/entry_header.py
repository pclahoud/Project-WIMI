"""The entry form's compact header and keyboard navigation (#1029, #1030).

Real input only. Every press here goes through CDP ``Input.dispatchKeyEvent``,
which is delivered to whatever frame holds focus -- the TinyMCE iframe
included -- because ``el.click()`` and a synthetic ``KeyboardEvent`` both pass
against a control a keyboard user cannot reach (#304, #114).
"""
from __future__ import annotations

import json
from datetime import date

from wimi_test.page import WimiPage

from _helpers.w114_form_ready import poll

#: CDP modifier bits.
ALT, CTRL, META, SHIFT = 1, 2, 4, 8

#: key -> (code, windowsVirtualKeyCode, text)
_KEYS: dict[str, tuple[str, int, str | None]] = {
    "Tab": ("Tab", 9, None),
    "Enter": ("Enter", 13, "\r"),
    " ": ("Space", 32, " "),
    "Escape": ("Escape", 27, None),
    "ArrowLeft": ("ArrowLeft", 37, None),
    "ArrowUp": ("ArrowUp", 38, None),
    "ArrowRight": ("ArrowRight", 39, None),
    "ArrowDown": ("ArrowDown", 40, None),
    "Home": ("Home", 36, None),
    "End": ("End", 35, None),
    "PageUp": ("PageUp", 33, None),
    "PageDown": ("PageDown", 34, None),
    # Ctrl+Shift+G, Got it right (#831 Wave 2). Pressed with modifiers, so
    # it goes as a rawKeyDown with no text, as a real chord does.
    "G": ("KeyG", 71, None),
}


def press(page: WimiPage, key: str, *, modifiers: int = 0, settle_ms: int = 60) -> None:
    """Press ``key`` for real, with CDP ``modifiers`` (ALT, CTRL, META, SHIFT)."""
    code, vk, text = _KEYS[key]
    down = {"type": "keyDown" if text and not modifiers else "rawKeyDown",
            "key": key, "code": code, "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk, "modifiers": modifiers}
    if text and not modifiers:
        down["text"] = text
    page.tab.Input.dispatchKeyEvent(**down)
    page.tab.Input.dispatchKeyEvent(
        type="keyUp", key=key, code=code, windowsVirtualKeyCode=vk,
        nativeVirtualKeyCode=vk, modifiers=modifiers)
    page.wait_for_timeout(settle_ms)


def set_viewport(page: WimiPage, width: int, height: int) -> None:
    """Pin the CSS viewport, and prove it took."""
    page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=width, height=height, deviceScaleFactor=0, mobile=False)
    got = json.loads(page.eval_js(
        "JSON.stringify({w: window.innerWidth, h: window.innerHeight})"))
    assert (got["w"], got["h"]) == (width, height), (
        f"the viewport override did not apply: asked for {width}x{height}, got {got}")
    page.wait_for_timeout(150)


def is_compact(page: WimiPage) -> bool:
    return page.eval_js("EntryMoreMenu.isCompact()") is True


def press_header_action(page: WimiPage, testid: str) -> None:
    """Press a header action wherever the layout put it (#1029).

    In the compact header + Add Entries, Quick note and Open question bank are
    under More, so a hit-tested click on them lands on nothing. Which layout a
    run gets depends on the window the machine grants (1130x689 on Windows
    machine B is compact; offscreen's 1400x856 is not), so a scenario that
    presses one of them goes through here rather than assuming either.
    """
    if is_compact(page):
        page.locator(testid="entry-form-more-button").click()
        assert poll(page, "EntryMoreMenu.isOpen()", timeout_ms=3000), (
            "More did not open its menu")
    page.locator(testid=testid).click()


def active(page: WimiPage) -> dict:
    return json.loads(page.eval_js(
        "JSON.stringify((() => { const a = document.activeElement;"
        " return {tag: a && a.tagName, id: a && a.id || null,"
        " testid: a && a.getAttribute && a.getAttribute('data-testid'),"
        " inReflection: !!(a && a.closest && a.closest('#reflection-editor'))}; })())"))


def seed_session(db, *, name: str, answers: list[str], slots: int,
                 duration_minutes: int | None = None) -> int:
    """A session of ``slots`` entry slots, the first ``len(answers)`` filled
    and complete (so the dots are not drafts and loading one leaves the form
    clean). Returns the session id."""
    exam = db.create_exam_context(exam_name=f"{name} Exam", exam_description="")
    subject = db.create_subject_node(
        exam_context=exam.exam_name, name=f"{name} Subject", level_type="System")
    kwargs = {}
    if duration_minutes:
        kwargs["session_duration_minutes"] = duration_minutes
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=40, total_incorrect=slots,
        session_name=f"{name} session", date_encountered=date.today(), **kwargs)
    for i, answer in enumerate(answers):
        db.create_question_entry(
            review_session_id=session.id, user_answer=answer,
            correct_answer=f"CORRECT-{i}", question_id=f"Q{i}",
            reflection=f"<p>R{i}</p>", explanation=f"<p>E{i}</p>",
            primary_subject_ids=[subject.id])
    db.conn.commit()
    return session.id


def seed_logged_session(db, *, name: str, mistakes: int = 0, correct: int = 0,
                        drafts: int = 0, duration_minutes: int | None = None) -> dict:
    """A NEW session (#831 Wave 2): created with no totals, so it is counted
    from its entries (``totals_source='logged'``). ``mistakes`` finished
    mistakes, ``correct`` correct answers and ``drafts`` draft mistakes, in
    that order. Returns the ids the scenarios need."""
    exam = db.create_exam_context(exam_name=f"{name} Exam", exam_description="")
    subject = db.create_subject_node(
        exam_context=exam.exam_name, name=f"{name} Subject", level_type="System")
    other = db.create_subject_node(
        exam_context=exam.exam_name, name=f"{name} Other", level_type="System")
    kwargs = {}
    if duration_minutes:
        kwargs["session_duration_minutes"] = duration_minutes
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        totals_source="logged", session_name=f"{name} session",
        date_encountered=date.today(), **kwargs)
    for i in range(mistakes):
        db.create_question_entry(
            review_session_id=session.id, user_answer=f"A{i}",
            correct_answer=f"B{i}", question_id=f"M{i}",
            reflection=f"<p>R{i}</p>", explanation=f"<p>E{i}</p>",
            primary_subject_ids=[subject.id])
    for i in range(correct):
        db.create_question_entry(
            review_session_id=session.id, user_answer="", correct_answer="",
            question_id=f"C{i}", is_correct=True, primary_subject_ids=[subject.id])
    for i in range(drafts):
        db.create_question_entry(
            review_session_id=session.id, user_answer=f"D{i}", correct_answer="",
            question_id=f"D{i}", primary_subject_ids=[subject.id])
    db.conn.commit()
    return {"session_id": session.id, "exam_id": exam.id,
            "subject_id": subject.id, "subject": subject.name,
            "other_id": other.id, "other": other.name}


def entries_of(db, session_id: int) -> list[dict]:
    """The session's rows, read after the page is done with them."""
    rows = db.conn.execute(
        "SELECT id, is_correct, is_draft, question_id, user_answer FROM question_entries"
        " WHERE review_session_id = ? ORDER BY entry_order", (session_id,)).fetchall()
    return [dict(zip(("id", "is_correct", "is_draft", "question_id", "user_answer"), r))
            for r in rows]


CURRENT = ("JSON.stringify({index: EntryState.currentEntryIndex,"
           " answer: document.getElementById('user-answer').value,"
           " dirty: EntryState.isDirty === true,"
           " navigating: EntryState.isNavigating === true})")


def current(page: WimiPage) -> dict:
    return json.loads(page.eval_js(CURRENT))


def wait_index(page: WimiPage, index: int, *, timeout_ms: int = 8000) -> dict:
    """Wait for the form to settle on ``index``; return what it shows."""
    poll(page, f"EntryState.currentEntryIndex === {index} && !EntryState.isNavigating",
         timeout_ms=timeout_ms)
    page.wait_for_timeout(150)
    return current(page)
