"""#1153 Wave 2: an image change's card on the Assistant changes page shows
the picture, and where it came from.

Seeded through the scenario's own connection, as the MCP server reaches the
file:

* an image an app sent, added at once (``media.add``, applied): its card
  draws the picture as an ``<img>`` that really decodes (the bridge's data
  URL, never bytes in the store's card), with the image's name as its alt,
  and says "Claude Desktop sent it";
* an image left pending, as a change filed over stdio is, whose file is
  not on this computer (a ``.wimi`` brought without its images): its card
  says so in a sentence instead of drawing a broken picture.
"""
from __future__ import annotations

import hashlib
import uuid

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_entry_seed import seed_exam
from _helpers.assistant_image_seed import add_image, png_bytes
from _helpers.w114_form_ready import poll

GATE = ("!document.querySelector('[data-page-gated]').hasAttribute('inert')"
        " && !!document.querySelector('.proposal-card')")

CARD_JS = """((pid) => {
    const card = document.querySelector('[data-proposal-id="' + pid + '"]');
    if (!card) return null;
    const img = card.querySelector('[data-testid=proposal-image-picture]');
    const missing = card.querySelector('[data-testid=proposal-image-missing]');
    return {
        decoded: !!(img && img.complete && img.naturalWidth > 0),
        src: img ? img.src.slice(0, 11) : null,
        alt: img ? img.alt : null,
        missing: missing ? missing.textContent : null,
        text: card.textContent,
    };
})(%d)"""


@pytest.mark.slow
@pytest.mark.regression
def test_an_image_card_shows_the_picture_or_says_it_is_not_here(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    seeded = seed_exam(db, "W2 image card")
    entry = db.create_question_entry(
        review_session_id=seeded["session"].id, question_id="Q-CARD", user_answer="A",
        correct_answer="C", reflection="r", explanation="e",
        primary_subject_ids=[seeded["subject"].id]).id

    applied = add_image(wimi_session, db, entry, name="ecg.png")["proposal_id"]
    data = png_bytes()
    pending = db.create_proposal("media.add", {
        "entry_id": entry, "file_uuid": str(uuid.uuid4()), "original_filename": "away.png",
        "mime_type": "image/png", "file_size": len(data), "width": 48, "height": 36,
        "sha256": hashlib.sha256(data).hexdigest(),
        "source": {"kind": "client", "client": "Claude Desktop"}})["proposal_id"]
    db.conn.commit()

    wimi_page.goto("assistant-proposals")
    assert poll(wimi_page, GATE, timeout_ms=20000)
    assert poll(wimi_page, f"(() => {{ const s = {CARD_JS % applied};"
                           " return !!(s && s.decoded); })()", timeout_ms=15000), (
        wimi_page.eval_js(CARD_JS % applied))
    shown = wimi_page.eval_js(CARD_JS % applied)
    assert shown["src"] == "data:image/" and shown["alt"] == "ecg.png", shown
    assert shown["missing"] is None
    assert "Claude Desktop sent it" in shown["text"], shown["text"]
    assert "Add an image to an entry." in shown["text"], shown["text"]

    away = wimi_page.eval_js(CARD_JS % pending)
    assert away is not None
    assert away["decoded"] is False and away["src"] is None, away
    assert away["missing"] == ("The image file is not on this computer,"
                               " so it cannot be shown."), away
    assert "away.png" in away["text"], away["text"]
