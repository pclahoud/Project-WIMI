"""#831 Wave 2: Edit Session deletes an entry from a list, never by a number.

A new (logged) session: the counts are text, not inputs. Delete on a row asks
once, in the row; confirming removes exactly that entry, the counts and the
card follow, and focus lands on the next row's Delete. All by keyboard after
the modal opens, so a keyboard user can do it.

An older (typed) session keeps its two numbers, and lowering Incorrect below
the entries logged is refused with a sentence, deleting nothing; after an
entry is deleted from the list the lower number saves. And 0 incorrect saves,
which a `min="1"` guard used to refuse with no message.
"""
from __future__ import annotations

from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.correct_entries import painted
from _helpers.entry_header import entries_of, press, seed_logged_session
from _helpers.plan_start import SETUP_READY, type_into
from _helpers.w114_form_ready import centre_of, poll, real_click

MODAL_OPEN = "document.getElementById('edit-session-modal').classList.contains('active')"


def _open_edit(page: WimiPage, exam_id: int, session_id: int) -> None:
    page.goto("session-setup", query={"exam_id": exam_id})
    assert poll(page, SETUP_READY, timeout_ms=30000)
    selector = (f"[data-testid='session-card-{session_id}'] .prev-session-actions"
                " [onclick^='editSession']")
    assert poll(page, f"!!document.querySelector({selector!r})", timeout_ms=10000)
    real_click(page, centre_of(page, selector))
    assert poll(page, MODAL_OPEN, timeout_ms=5000), "Edit did not open"
    assert poll(page, "document.querySelectorAll('#edit-session-entry-list li').length > 0",
                timeout_ms=10000), "the entries list never loaded"
    page.wait_for_timeout(300)   # the modal's own open animation (#117)


def _active_testid(page: WimiPage) -> str:
    return page.eval_js("document.activeElement && document.activeElement.getAttribute('data-testid')")


@pytest.mark.slow
@pytest.mark.regression
def test_a_new_session_deletes_one_entry_from_its_list(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    seeded = seed_logged_session(db, name="W831 Edit", mistakes=1, correct=2)
    sid = seeded["session_id"]
    rows = entries_of(db, sid)
    _open_edit(wimi_page, seeded["exam_id"], sid)

    # Painted state, not the attribute: .form-row's display beat `hidden`
    # and the two inputs were drawn and editable on a new session (#1069).
    assert not painted(wimi_page, "#edit-session-total-questions"), (
        "a new session's Edit shows a Total Questions input")
    assert not painted(wimi_page, "#edit-session-total-incorrect"), (
        "a new session's Edit shows a Questions Incorrect input")
    assert painted(wimi_page, "#edit-session-logged-counts")
    counts = wimi_page.eval_js("document.getElementById('edit-session-logged-counts').textContent")
    assert counts == "3 questions · 2 right · 1 wrong (counted from entries)", counts

    # By keyboard: focus the first row's Delete, Enter asks, Enter confirms.
    first, second = rows[0]["id"], rows[1]["id"]
    wimi_page.eval_js(f"document.querySelector('[data-testid=\"session-edit-entry-delete-{first}\"]').focus()")
    press(wimi_page, "Enter", settle_ms=200)
    assert _active_testid(wimi_page) == f"session-edit-entry-cancel-{first}", (
        "the confirm in the row should take focus on its Cancel")
    assert len(entries_of(db, sid)) == 3, "asking deleted something"
    press(wimi_page, "Tab", modifiers=8, settle_ms=100)   # Shift+Tab to Delete
    assert _active_testid(wimi_page) == f"session-edit-entry-confirm-{first}"
    press(wimi_page, "Enter", settle_ms=200)

    assert poll(wimi_page, f"!document.querySelector('[data-testid=\"session-edit-entry-{first}\"]')",
                timeout_ms=10000), "the deleted row is still listed"
    assert [r["id"] for r in entries_of(db, sid)] == [r["id"] for r in rows[1:]]
    assert poll(wimi_page, f"document.activeElement && document.activeElement.getAttribute("
                           f"'data-testid') === 'session-edit-entry-delete-{second}'",
                timeout_ms=5000), f"focus did not move to the next row: {_active_testid(wimi_page)}"
    counts = wimi_page.eval_js("document.getElementById('edit-session-logged-counts').textContent")
    assert counts == "2 questions · 2 right · 0 wrong (counted from entries)", counts
    card = wimi_page.eval_js(f"document.querySelector('[data-testid=\"session-card-{sid}\"]').innerText")
    assert "Questions\n2" in card or "Questions 2" in " ".join(card.split()), card

    # Saving never writes the totals, whatever the hidden inputs hold.
    wimi_page.eval_js("document.getElementById('edit-session-total-questions').value = '99';"
                      " document.getElementById('edit-session-total-incorrect').value = '50';")
    real_click(wimi_page, centre_of(wimi_page, "#edit-session-save"))
    assert poll(wimi_page, f"!({MODAL_OPEN})", timeout_ms=10000), "the new session's edit did not save"
    stored = db.conn.execute("SELECT total_questions, total_incorrect, totals_source"
                             " FROM review_sessions WHERE id = ?", (sid,)).fetchone()
    assert tuple(stored) == (1, 0, "logged"), (
        f"saving a new session's Edit wrote its totals: {tuple(stored)}")


@pytest.mark.slow
@pytest.mark.regression
def test_a_typed_session_refuses_to_go_below_its_entries(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W831 Typed Edit", exam_description="")
    subject = db.create_subject_node(exam_context=exam.exam_name, name="S", level_type="System")
    session = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                       total_incorrect=2, session_name="W831 typed edit",
                                       date_encountered=date.today())
    made = [db.create_question_entry(session.id, f"A{i}", "B", reflection="r", explanation="e",
                                     primary_subject_ids=[subject.id]).id for i in range(2)]
    db.conn.commit()
    _open_edit(wimi_page, exam.id, session.id)
    # The positive control for the new session's absence: drawn here.
    assert painted(wimi_page, "#edit-session-total-questions")
    assert painted(wimi_page, "#edit-session-total-incorrect")
    assert not painted(wimi_page, "#edit-session-logged-counts")

    type_into(wimi_page, "#edit-session-total-incorrect", "1")
    real_click(wimi_page, centre_of(wimi_page, "#edit-session-save"))
    assert poll(wimi_page, "document.getElementById('edit-session-error').style.display === 'flex'",
                timeout_ms=5000), "lowering below the entries logged was not refused"
    message = wimi_page.eval_js("document.getElementById('edit-session-error-text').textContent")
    assert message == "2 entries are logged. Delete entries from the list below to go lower.", message
    assert len(entries_of(db, session.id)) == 2, "a lower number deleted entries"
    assert db.get_review_session(session.id).total_incorrect == 2

    # Delete one from the list, and the lower number saves.
    real_click(wimi_page, centre_of(wimi_page, f"[data-testid='session-edit-entry-delete-{made[0]}']"))
    real_click(wimi_page, centre_of(wimi_page, f"[data-testid='session-edit-entry-confirm-{made[0]}']"))
    assert poll(wimi_page, f"!document.querySelector('[data-testid=\"session-edit-entry-{made[0]}\"]')",
                timeout_ms=10000)
    type_into(wimi_page, "#edit-session-total-incorrect", "1")
    real_click(wimi_page, centre_of(wimi_page, "#edit-session-save"))
    assert poll(wimi_page, f"!({MODAL_OPEN})", timeout_ms=10000), "the lower number did not save"
    assert db.get_review_session(session.id).total_incorrect == 1


@pytest.mark.slow
@pytest.mark.regression
def test_a_typed_session_with_no_mistakes_can_be_edited(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W831 Zero", exam_description="")
    session = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                       total_incorrect=0, session_name="W831 zero",
                                       date_encountered=date.today())
    db.conn.commit()
    wimi_page.goto("session-setup", query={"exam_id": exam.id})
    assert poll(wimi_page, SETUP_READY, timeout_ms=30000)
    selector = (f"[data-testid='session-card-{session.id}'] .prev-session-actions"
                " [onclick^='editSession']")
    assert poll(wimi_page, f"!!document.querySelector({selector!r})", timeout_ms=10000)
    real_click(wimi_page, centre_of(wimi_page, selector))
    assert poll(wimi_page, MODAL_OPEN, timeout_ms=5000)
    wimi_page.wait_for_timeout(300)
    type_into(wimi_page, "#edit-session-name", "Renamed zero")
    real_click(wimi_page, centre_of(wimi_page, "#edit-session-save"))
    assert poll(wimi_page, f"!({MODAL_OPEN})", timeout_ms=10000), (
        "a session with 0 incorrect could not be saved")
    after = db.get_review_session(session.id)
    assert (after.session_name, after.total_incorrect) == ("Renamed zero", 0)
