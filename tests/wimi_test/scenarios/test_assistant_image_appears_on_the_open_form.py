"""#1153 Wave 2: an image an assistant adds shows on the open entry form at
once, even while the form holds the student's unsaved typing.

The image is saved the moment it is added (``media.add`` applies at once,
#1117), so it is not part of the form's unsaved state: the grid can be
redrawn without discarding anything. Every other kind of change still waits
for a clean form (``test_entry_form_shows_an_assistant_change_only_when_clean``).

* The student types into Your Answer (a real keystroke), so the form is
  dirty.
* The assistant adds an image. The grid shows its thumbnail (a real decoded
  picture), the *Entered by the AI assistant* bubble sits on that thumbnail
  with Undo, laid out inside it rather than clipped by it, and the
  student's typing and the dirty flag are untouched.
* The entry detail page, open on the same entry, shows a second image the
  assistant adds there, too.
"""
from __future__ import annotations

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.assistant_image_seed import add_image, announce, mark_key
from _helpers.screen_driving import watch_dialogs
from _helpers.w114_form_ready import (
    centre_of, poll, real_click, real_type, wait_for_form_ready,
)

THUMB_JS = """(() => {
    const thumb = document.querySelector('.media-thumbnail[data-mapping-id="%(m)s"]');
    if (!thumb) return null;
    const img = thumb.querySelector('.thumbnail-image-container img');
    const bubble = thumb.querySelector('%(key)s');
    const t = thumb.getBoundingClientRect();
    const b = bubble ? bubble.getBoundingClientRect() : null;
    return {
        decoded: !!(img && img.complete && img.naturalWidth > 0
                    && img.src.indexOf('data:image/') === 0),
        bubble: !!bubble,
        text: bubble ? bubble.querySelector('.assistant-mark-text').textContent : null,
        undo: !!(bubble && bubble.querySelector('[data-testid=assistant-mark-undo]')),
        inside: !!(b && b.height > 0 && b.top >= t.top - 1 && b.bottom <= t.bottom + 1),
    };
})()"""


@pytest.mark.slow
@pytest.mark.regression
def test_an_added_image_shows_on_a_dirty_form_without_losing_the_typing(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W2 image redraw")
    own = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="OWN", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id])

    wimi_page.goto("entry-form", query={"session_id": seeded["session"].id,
                                        "entry": own.id})
    wait_for_form_ready(wimi_page)
    assert poll(wimi_page, "typeof EntryState.mediaUpload === 'object'"
                           " && EntryState.mediaUpload !== null")
    dialogs = watch_dialogs(wimi_page, wimi_session)
    try:
        real_click(wimi_page, centre_of(wimi_page, "#user-answer"))
        real_type(wimi_page, "x")
        assert wimi_page.eval_js("EntryState.isDirty") is True

        added = add_image(wimi_session, db, own.id)
        mapping = added["result"]["mapping_id"]
        announce(wimi_page, added)

        probe = THUMB_JS % {"m": mapping, "key": mark_key(mapping)}
        assert poll(wimi_page, f"(() => {{ const s = {probe};"
                               " return !!(s && s.decoded && s.bubble); })()",
                    timeout_ms=15000), wimi_page.eval_js(probe)
        state = wimi_page.eval_js(probe)
        assert state == {"decoded": True, "bubble": True,
                         "text": "Entered by the AI assistant", "undo": True,
                         "inside": True}, state

        kept = wimi_page.eval_js("""(() => ({
            answer: document.getElementById('user-answer').value,
            dirty: EntryState.isDirty,
            media: EntryState.formData.media.map(m => m.id) }))()""")
        assert kept == {"answer": "Ax", "dirty": True,
                        "media": [added["result"]["media_id"]]}, kept
    finally:
        wimi_page.eval_js("EntryState.isDirty = false; stopAutoSave(); true")
    assert dialogs == []

    # The entry detail page reads the attachments again when one arrives.
    wimi_page.goto("entry-detail", query={"entry": own.id})
    assert poll(wimi_page, "document.getElementById('attachment-count')"
                           " && document.getElementById('attachment-count').textContent === '1'",
                timeout_ms=20000)
    second = add_image(wimi_session, db, own.id, name="cxr.png", color=(30, 30, 200))
    announce(wimi_page, second)
    assert poll(wimi_page, "document.getElementById('attachment-count').textContent === '2'",
                timeout_ms=15000), wimi_page.eval_js(
        "document.getElementById('attachment-count').textContent")
