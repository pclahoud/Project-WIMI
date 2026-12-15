"""#1117 Wave 4: a note an assistant wrote (``note.create``) carries
"Entered by the AI assistant" in Quick note -- on its Your notes row, and
above the editor while it is being edited -- with real presses and real
typing in the editor.

* **Undo works:** Undo on a note the assistant wrote deletes it, so it asks
  once in the bubble ("Delete the note", with "Keep it"); the first press
  deletes nothing, the second deletes the note. The press is the bubble's
  own: it does not open the row for editing.
* **An edit clears it:** the student opens the other note, types into the
  editor and saves; the store's mark is cleared and the row's bubble does
  not come back.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import apply_now
from _helpers.entry_header import press_header_action
from _helpers.quick_note import note_row, open_form, seed_entry, wait_dialog_open, wait_editor_ready
from _helpers.screen_driving import press
from _helpers.w114_form_ready import centre_of, poll, real_click, real_type

MINE = " And my own line."


def _row_bubble(note_id: int) -> str:
    return f'.assistant-mark[data-mark-key="quick-note-mark-{note_id}"]'


EDIT_BUBBLE = '.assistant-mark[data-mark-key="quick-note-edit-mark"]'


@pytest.mark.slow
@pytest.mark.regression
def test_a_note_bubble_undoes_and_clears_on_edit(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    world = seed_entry(db, name="W1117 QN")
    gone = apply_now(db, "note.create", {"content_html": "<p>Assistant note to undo</p>"})[
        "result"]["note_id"]
    kept = apply_now(db, "note.create", {"content_html": "<p>Assistant note to edit</p>"})[
        "result"]["note_id"]

    open_form(wimi_page, world["session_id"], world["entry_id"])
    wimi_page.eval_js("(() => { markClean(); return true; })()")
    press_header_action(wimi_page, "entry-form-quick-note-button")
    wait_dialog_open(wimi_page)
    press(wimi_page, '[data-testid="quick-note-tab-list"]')
    assert poll(wimi_page, f"!!document.querySelector('{_row_bubble(gone)}')"
                           f" && !!document.querySelector('{_row_bubble(kept)}')"), \
        "the Your notes rows carry no bubble"

    # Undo asks once, and its presses never open the row for editing.
    undo = f"{_row_bubble(gone)} [data-testid=assistant-mark-undo]"
    press(wimi_page, undo)
    asked = wimi_page.eval_js(
        f"(() => {{ const b = document.querySelector('{_row_bubble(gone)}');"
        " return [b.querySelector('[data-testid=assistant-mark-undo]').textContent,"
        " !b.querySelector('[data-testid=assistant-mark-keep]').hidden]; })()")
    assert asked == ["Delete the note", True], asked
    assert wimi_page.eval_js("document.getElementById('quick-note-panel-list').hidden === false"
                             " && document.getElementById('quick-note-panel-new').hidden === true"), \
        "the Undo press opened the note for editing"
    wimi_page.wait_for_timeout(400)
    assert note_row(db, gone) is not None, "the first press deleted it"
    press(wimi_page, undo)
    waited = 0
    while note_row(db, gone) is not None and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert note_row(db, gone) is None, "Undo did not delete the note"
    assert poll(wimi_page, f"!document.querySelector('[data-testid=\"quick-note-row-{gone}\"]')")

    # The student edits the other note: real typing in the editor, then Save.
    press(wimi_page, f'[data-testid="quick-note-row-{kept}-edit"]')
    wait_editor_ready(wimi_page)
    assert poll(wimi_page, f"!!document.querySelector('{EDIT_BUBBLE}')"), \
        "the note being edited shows no bubble above the editor"
    real_click(wimi_page, centre_of(wimi_page, "#quick-note-editor iframe"))
    wimi_page.wait_for_timeout(200)
    real_type(wimi_page, MINE)
    assert poll(wimi_page, f"QuickNote.editor().getContent().html.includes({MINE.strip()!r})")
    press(wimi_page, '[data-testid="quick-note-save-button"]')
    waited = 0
    while MINE.strip() not in (note_row(db, kept)["content_html"] or "") and waited < 10000:
        wimi_page.wait_for_timeout(200)
        waited += 200
    assert MINE.strip() in note_row(db, kept)["content_html"]
    assert db.get_assistant_marks("note", [kept]) == []
    assert poll(wimi_page, f"!!document.querySelector('[data-testid=\"quick-note-row-{kept}\"]')"
                           f" && !document.querySelector('{_row_bubble(kept)}')"
                           f" && !document.querySelector('{EDIT_BUBBLE}')"), \
        "the student's edit left the assistant's bubble up"
