"""#1153 Wave 2: the *Entered by the AI assistant* bubble on an image, and its
Undo, on the entry form.

Two images the assistant put on the entry, each with its own bubble on its
own thumbnail (the mark is on the image's place on THIS entry, the
``entry_media`` mapping, never on the image, which other entries share):

* an image it ADDED (``media.add``): Undo asks once, in place ("takes this
  image off the entry and deletes it, unless another entry uses it"), and
  on the second press the image leaves the grid, its row leaves the
  database and its file leaves the disk (the bridge's release after the
  undo);
* an image it PUT ON this entry from another (``media.attach``): the
  student renames it, which is an edit of that image here, so its bubble
  goes and its mark is cleared in the store (#1117 decision 3); the image
  itself stays.

Every press is a real, hit-tested click; the form never becomes dirty.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.assistant_image_seed import add_image, attach_image, mark_key
from _helpers.screen_driving import watch_dialogs
from _helpers.w114_form_ready import (
    centre_of, poll, real_click, real_type, wait_for_form_ready,
)


def _thumbs(page: WimiPage) -> list:
    return page.eval_js("Array.from(document.querySelectorAll("
                        "'.media-thumbnail')).map(t => Number(t.dataset.mediaId))")


@pytest.mark.slow
@pytest.mark.regression
def test_an_image_bubble_undoes_an_add_and_goes_when_the_student_edits(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W2 image undo")
    entry, other = (db.create_question_entry(
        review_session_id=seeded["session"].id, question_id=q, user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id]).id for q in ("HERE", "THERE"))

    added = add_image(wimi_session, db, entry)
    add_mapping, add_media = added["result"]["mapping_id"], added["result"]["media_id"]
    path = added["path"]
    assert path is not None and path.is_file()
    elsewhere = add_image(wimi_session, db, other, name="shared.png", color=(20, 160, 20))
    shared = elsewhere["result"]["media_id"]
    attached = attach_image(db, shared, entry)
    attach_mapping = attached["result"]["mapping_id"]

    wimi_page.goto("entry-form", query={"session_id": seeded["session"].id, "entry": entry})
    wait_for_form_ready(wimi_page)
    dialogs = watch_dialogs(wimi_page, wimi_session)
    assert poll(wimi_page, f"!!document.querySelector('{mark_key(add_mapping)}')"
                           f" && !!document.querySelector('{mark_key(attach_mapping)}')",
                timeout_ms=20000)
    assert sorted(_thumbs(wimi_page)) == sorted([add_media, shared])

    # -- Undo the add: it asks once, then the image, its row and its file go.
    undo = f"{mark_key(add_mapping)} [data-testid=assistant-mark-undo]"
    real_click(wimi_page, centre_of(wimi_page, undo))
    asked = wimi_page.eval_js(f"""(() => {{
        const b = document.querySelector('{mark_key(add_mapping)}');
        return {{status: b.querySelector('[data-testid=assistant-mark-status]').textContent,
                 button: b.querySelector('[data-testid=assistant-mark-undo]').textContent}};
    }})()""")
    assert asked == {"status": "Undo takes this image off the entry and deletes it,"
                               " unless another entry uses it.",
                     "button": "Take the image off"}, asked
    assert db.fetchone("SELECT 1 FROM entry_media WHERE id = ?", (add_media,)) is not None
    real_click(wimi_page, centre_of(wimi_page, undo))
    assert poll(wimi_page, f"!document.querySelector("
                           f"'.media-thumbnail[data-media-id=\"{add_media}\"]')",
                timeout_ms=15000)
    assert _thumbs(wimi_page) == [shared]
    assert db.fetchone("SELECT 1 FROM entry_media WHERE id = ?", (add_media,)) is None
    assert not path.exists(), "the undone image's file was left on disk"
    assert wimi_page.eval_js("EntryState.formData.media.map(m => m.id)") == [shared]
    # The other bubble was redrawn with the grid, not lost with it.
    assert poll(wimi_page, f"!!document.querySelector('{mark_key(attach_mapping)}')")

    # -- Rename the attached image: an edit of it here, so its bubble goes.
    rename = f'[data-testid="entry-form-media-thumbnail-{shared}-rename-button"]'
    real_click(wimi_page, centre_of(wimi_page, rename))
    assert poll(wimi_page, "(() => { const i = document.querySelector('#media-rename-input');"
                           " return !!i && i.offsetParent !== null; })()")
    wimi_page.eval_js("(() => { const i = document.querySelector('#media-rename-input');"
                      " i.focus(); i.select(); return true; })()")
    real_type(wimi_page, "my ecg")
    wimi_page.tab.Input.dispatchKeyEvent(type="keyDown", key="Enter", code="Enter",
                                         windowsVirtualKeyCode=13)
    wimi_page.tab.Input.dispatchKeyEvent(type="keyUp", key="Enter", code="Enter",
                                         windowsVirtualKeyCode=13)
    assert poll(wimi_page, f"!document.querySelector('{mark_key(attach_mapping)}')",
                timeout_ms=15000)
    assert db.get_assistant_marks("entry_media", [attach_mapping]) == []
    row = db.fetchone("SELECT user_filename FROM entry_media WHERE id = ?", (shared,))
    assert row["user_filename"].startswith("my ecg"), dict(row)
    assert _thumbs(wimi_page) == [shared]
    assert wimi_page.eval_js("EntryState.isDirty") is False
    assert dialogs == []
