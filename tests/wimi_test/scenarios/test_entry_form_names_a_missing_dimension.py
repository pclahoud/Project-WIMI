"""Regression: the entry form names a required dimension the entry leaves empty (#442).

The tree editor's and the wizard's badges promised that "WIMI warns" about a
dimension, and the wizard said a Required axis "can't be skipped". Nothing
warned and nothing checked: `validate_entry_dimensions_complete` had no
caller. The owner's decision (2026-11-11): a NON-BLOCKING notice on the entry
form, drafts included. This drives it with real input on a two-axis exam
whose System axis is Required and whose Task axis is not:

* a primary subject from Task alone -> the notice names System;
* Save as Draft with the notice showing -> the row is in the database;
* a primary subject from System too -> the notice goes away.

Typing is ``Input.insertText`` and every click is the harness's hit-tested
click, so an inert or covered control would fail rather than pass. The
announcement is measured through CDP's ``Accessibility`` tree: the notice's
voice is a ``role="status"`` region outside the gated container, it is the
ONLY live region carrying the sentence (the painted notice is not one, and
nothing is toasted), and it stays exposed when ``.entry-page`` is ``inert``
-- with a positive control that the form's own button left the tree.
"""
from __future__ import annotations

import pytest

from _helpers.subject_search import open_entry_form, poll, seed_exam, subject
from _helpers.w114_form_ready import real_type
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

NOTICE = ("(() => { const n = document.getElementById('dimension-notice');"
          " return n && !n.hidden && n.getBoundingClientRect().height > 0"
          " ? n.innerText.replace(/\\s+/g, ' ').trim() : ''; })()")


def _live_texts(page: WimiPage) -> list[str]:
    """Text of every exposed status/alert node, read from the AX tree."""
    page.tab.Accessibility.enable()
    nodes = page.tab.Accessibility.getFullAXTree().get("nodes") or []
    by_id = {n["nodeId"]: n for n in nodes}

    def text(node: dict) -> str:
        out = []
        for cid in node.get("childIds") or []:
            child = by_id.get(cid)
            if not child or child.get("ignored"):
                continue
            if (child.get("role") or {}).get("value") == "StaticText":
                out.append((child.get("name") or {}).get("value") or "")
            else:
                out.append(text(child))
        return " ".join(s for s in out if s)

    return [text(n) for n in nodes
            if (n.get("role") or {}).get("value") in ("status", "alert")
            and not n.get("ignored")]


def _ax_has_name(page: WimiPage, fragment: str) -> bool:
    nodes = page.tab.Accessibility.getFullAXTree().get("nodes") or []
    return any(fragment in ((n.get("name") or {}).get("value") or "")
               for n in nodes if not n.get("ignored"))


def _pick_primary(page: WimiPage, query: str, subject_id: int) -> None:
    page.locator(testid="entry-form-subject-primary-search").click()
    real_type(page, query)
    option = f'#primary-subject-dropdown .subject-option[data-id="{subject_id}"]'
    shown = poll(page, lambda: page.eval_js(f"!!document.querySelector('{option}')"),
                 lambda v: v is True)
    assert shown, f"{query!r} did not offer subject {subject_id}"
    page.locator(css=option).click()
    chosen = poll(page, lambda: page.eval_js(
        "EntryState.formData.primarySubjects.map(s => s.id)"),
        lambda ids: ids and subject_id in ids)
    assert subject_id in (chosen or []), f"subject {subject_id} was not chosen"


@pytest.mark.slow
@pytest.mark.regression
def test_the_notice_names_the_missing_axis_and_never_blocks_a_save(
    wimi_session: WimiTestSession, wimi_page: WimiPage,
) -> None:
    db = wimi_session.user.db
    exam = "Axes 442"
    exam_id, _unused, session_id = seed_exam(db, exam)
    system = db.create_dimension(exam_id=exam_id, name="System", display_order=1,
                                 is_required=True, allow_multiple=False)
    task = db.create_dimension(exam_id=exam_id, name="Task", display_order=2,
                               is_required=False, allow_multiple=True)
    cardio = subject(db, exam, "Cardiomyopathy", level="System", dimension_id=system)
    diagnosis = subject(db, exam, "Diagnostic reasoning", level="System",
                        dimension_id=task)

    open_entry_form(wimi_page, session_id)
    assert wimi_page.eval_js("EntryState.examUsesDimensions") is True
    assert wimi_page.eval_js(NOTICE) == "", (
        "the notice must not paint before the student has done anything wrong"
        " (an empty box is still a box)")

    # A subject from the other axis only: System is now missing.
    _pick_primary(wimi_page, "Diagnostic", diagnosis)
    shown = poll(wimi_page, lambda: wimi_page.eval_js(NOTICE),
                 lambda t: bool(t) and "System" in t)
    assert "System" in shown and "required" in shown, shown
    assert "Task" not in shown, f"an optional axis was reported missing: {shown!r}"

    spoken = poll(wimi_page, lambda: _live_texts(wimi_page),
                  lambda ts: any("System" in t for t in ts))
    carriers = [t for t in spoken if "No subject yet from System" in t]
    assert len(carriers) == 1, (
        f"the notice must be announced by exactly one live region, got {spoken!r}")

    # Its voice survives a gated form: re-make the container inert, check the
    # form's own button really left the tree, then that the voice did not.
    wimi_page.eval_js("document.querySelector('.entry-page').setAttribute('inert', '')")
    try:
        assert not _ax_has_name(wimi_page, "Save as Draft"), (
            "positive control failed: inert did not remove the form from the tree")
        assert any("No subject yet from System" in t for t in _live_texts(wimi_page)), (
            "the notice's live region is inside the gated container")
    finally:
        wimi_page.eval_js("document.querySelector('.entry-page').removeAttribute('inert')")

    # Save as Draft with the notice showing: it is a reminder, not a gate.
    wimi_page.locator(testid="entry-form-save-draft-button").click()
    row = poll(wimi_page, lambda: db.fetchone(
        "SELECT qe.id FROM question_entries qe"
        " JOIN entry_subject_mappings esm ON esm.question_entry_id = qe.id"
        " WHERE qe.review_session_id = ? AND esm.subject_node_id = ?"
        "   AND esm.mapping_type = 'primary'", (session_id, diagnosis)),
        lambda r: r is not None)
    assert row is not None, "Save as Draft did not save an entry missing a required axis"
    assert "System" in wimi_page.eval_js(NOTICE), "the draft should still show the notice"

    # A subject from the required axis: the notice goes away, leaving no box.
    _pick_primary(wimi_page, "Cardiomyo", cardio)
    cleared = poll(wimi_page, lambda: wimi_page.eval_js(NOTICE), lambda t: t == "")
    assert cleared == "", f"the notice stayed after System was covered: {cleared!r}"
    assert wimi_page.eval_js(
        "document.getElementById('dimension-notice').hidden") is True

    # The all-clear is spoken here, where it is true...
    announcer = "document.getElementById('dimension-notice-announcer').textContent"
    said = poll(wimi_page, lambda: wimi_page.eval_js(announcer),
                lambda t: "Every required dimension" in (t or ""))
    assert "Every required dimension now has a subject" in (said or ""), said

    # ...and never when the notice empties for another reason (#442 review).
    # Show it again, then reset the form the way Save & Next does: a blank
    # entry has no subjects, so "every required dimension has a subject" is
    # false and must not be announced.
    wimi_page.eval_js(f"removeSubject({cardio}, 'primary')")
    poll(wimi_page, lambda: wimi_page.eval_js(NOTICE), lambda t: "System" in (t or ""))
    wimi_page.eval_js("resetFormForNewEntry()")
    poll(wimi_page, lambda: wimi_page.eval_js(NOTICE), lambda t: t == "")
    after = wimi_page.eval_js(announcer) or ""
    assert "Every required dimension" not in after, (
        f"a reset form announced an all-clear it has not earned: {after!r}")
