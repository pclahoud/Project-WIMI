"""Regression (#1142): rename an error type in Manage Error Types.

Owner 2026-11-27: types and groups can be renamed; a name already taken in
the same place is refused with a sentence and nothing changes. The rename is
one row in the shared library, so the chip on the open entry, the picker and
the database all show the new name, and the editor says beforehand how many
exams and entries will.

Real input: hit-tested clicks, ``Input.insertText`` and real Enter/Escape
keys (#114). Escape matters twice: it must cancel the rename and must NOT
close the modal around it.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.entry_header import press
from _helpers.w114_form_ready import poll, wait_for_form_ready
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession


def _seed(db) -> dict:
    exam = db.create_exam_context(exam_name="Rename Exam 1142")
    db.seed_default_tags(exam.exam_name)
    other = db.create_exam_context(exam_name="Other Exam 1142")
    db.seed_default_tags(other.exam_name)
    careless = db.fetchone("SELECT id FROM tags WHERE tag_name = 'Careless Mistake'")["id"]
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=3, total_incorrect=2,
        session_name="rename session", date_encountered=date.today())
    subject = db.create_subject_node(exam.exam_name, "Cardiology", "System")
    entry = db.create_question_entry(session.id, "a", "b", reflection="<p>r</p>",
                                     explanation="<p>e</p>",
                                     primary_subject_ids=[subject.id],
                                     tag_ids=[careless])
    db.conn.commit()
    return {"session": session.id, "entry": entry.id, "careless": careless}


def _text(page: WimiPage, testid: str) -> str:
    return page.eval_js(
        f"(document.querySelector(\"[data-testid='{testid}']\") || {{}}).textContent || ''")


@pytest.mark.slow
@pytest.mark.regression
def test_rename_a_type_refuse_a_clash_and_escape_cancels(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    db = wimi_session.user.db
    ids = _seed(db)
    tid = ids["careless"]
    chip = f"[data-testid='entry-form-tags-chip-{tid}']"
    rename = f"manage-tag-rename-{tid}"
    box = f"manage-tag-rename-input-{tid}"
    note = f"manage-tag-rename-note-{tid}"

    wimi_page.goto("entry-form", query={"session_id": ids["session"], "entry": ids["entry"]})
    wait_for_form_ready(wimi_page)
    assert poll(wimi_page, f"!!document.querySelector(\"{chip}\")"), (
        "premise: the entry opens carrying Careless Mistake")
    wimi_page.eval_js("openManageTagsModal()")
    assert poll(wimi_page, f"!!document.querySelector(\"[data-testid='{rename}']\")"), (
        "Manage Error Types offers no Rename for the type")

    # ---- Escape cancels the rename and leaves the modal open --------------
    wimi_page.locator(testid=rename).click()
    assert poll(wimi_page, f"document.activeElement === document.querySelector(\"[data-testid='{box}']\")"), (
        "Rename did not put the cursor in the name box")
    assert poll(wimi_page, f"/2 exams and 1 entry/.test({_js_text(note)})"), (
        f"the editor did not say where the new name shows: {_text(wimi_page, note)!r}")
    wimi_page.tab.Input.insertText(text="Typo")
    press(wimi_page, "Escape", settle_ms=200)
    assert wimi_page.eval_js(f"!document.querySelector(\"[data-testid='{box}']\")"), (
        "Escape did not cancel the rename")
    assert wimi_page.eval_js("document.getElementById('manage-tags-modal')"
                             ".classList.contains('active')"), "Escape closed the whole modal"
    assert db.fetchone("SELECT tag_name FROM tags WHERE id = ?", (tid,))["tag_name"] == "Careless Mistake"

    # ---- A name taken in the same group is refused, nothing changes -------
    wimi_page.locator(testid=rename).click()
    assert poll(wimi_page, f"!!document.querySelector(\"[data-testid='{box}']\")")
    wimi_page.eval_js(f"document.querySelector(\"[data-testid='{box}']\").select()")
    wimi_page.tab.Input.insertText(text="Calculation Error")
    press(wimi_page, "Enter", settle_ms=200)
    assert poll(wimi_page, f"/already exists in this group/.test({_js_text(note)})"), (
        f"the clash was not refused with a sentence: {_text(wimi_page, note)!r}")
    assert db.fetchone("SELECT tag_name FROM tags WHERE id = ?", (tid,))["tag_name"] == "Careless Mistake"

    # ---- A free name is saved, everywhere ---------------------------------
    wimi_page.eval_js(f"document.querySelector(\"[data-testid='{box}']\").select()")
    wimi_page.tab.Input.insertText(text="Slip")
    wimi_page.locator(testid=f"manage-tag-rename-save-{tid}").click()
    assert poll(wimi_page, f"!document.querySelector(\"[data-testid='{box}']\")"), (
        "the editor stayed open after a good name")
    assert db.fetchone("SELECT tag_name FROM tags WHERE id = ?", (tid,))["tag_name"] == "Slip"
    assert poll(wimi_page, f"/Slip/.test(document.querySelector(\"{chip}\").textContent)"), (
        "the chip on the open entry still shows the old name")
    assert wimi_page.eval_js(
        f"!!Array.from(document.querySelectorAll('#manage-tags-list .manage-tag-name'))"
        f".find(n => n.textContent === 'Slip')"), "the modal's list still shows the old name"
    # Still one type, still on the entry.
    assert db.fetchone("SELECT 1 FROM entry_tags WHERE question_entry_id = ? AND tag_id = ?",
                       (ids["entry"], tid))


def _js_text(testid: str) -> str:
    return f"((document.querySelector(\"[data-testid='{testid}']\") || {{}}).textContent || '')"
