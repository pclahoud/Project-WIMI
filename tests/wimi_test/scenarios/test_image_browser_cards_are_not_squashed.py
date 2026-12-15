"""Regression: Browse Existing Images draws every card whole, however many.

Reported with a screenshot: with 50 images each card in the picker was a
strip about half a thumbnail tall, the file name gone and short images
showing nothing at all. The grid sits in a fixed-height dialog, and its
implicit rows were sized to share that height, so the more images there
were, the thinner each card. A card clips what does not fit
(``overflow: hidden``), which is why nothing looked broken, only empty.

It needs a SHORT viewport. The dialog has ``max-height: 85vh`` and no
height; at the suite's 1400x900 window (innerHeight 856) it never reaches the
cap, the grid's height stays indefinite and its rows size to content, so the
unfixed page passes there (measured). At 1130x689, the project's reference
viewport and Windows machine B's clamped size, the dialog hits the cap, the
grid's height becomes definite, and its rows were stretched to share it. So
the viewport is emulated at that size, with a control that it took.

The invariant measured: every card's content fits inside the card, and the
grid scrolls instead. Seeded with enough images to need more rows than the
dialog has room for, which is the condition the bug needs; a positive
control asserts the grid really does overflow, or the test proves nothing.
"""
from __future__ import annotations

from datetime import date

import pytest

from _helpers.subject_map import sel, wait_for
from _helpers.w114_form_ready import wait_for_form_ready
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

IMAGES = 50


def _seed(db) -> int:
    exam = db.create_exam_context(exam_name='Many images', exam_description='squash')
    subject = db.create_subject_node(exam.exam_name, 'Cardio', 'System')
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=5, total_incorrect=1,
        session_name='Images', date_encountered=date.today())
    entry = db.create_question_entry(session.id, 'a', 'b', reflection='<p>r</p>',
                                     primary_subject_ids=[subject.id])
    for i in range(IMAGES):
        db.add_entry_media(entry.id, f'no-such-file-{i}', original_filename=f'figure_{i:02d}.png',
                           mime_type='image/png', file_size_bytes=10,
                           linked_subject_ids=[subject.id])
    db.conn.commit()
    return session.id


@pytest.mark.slow
@pytest.mark.regression
def test_every_card_is_drawn_whole(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    session_id = _seed(wimi_session.user.db)
    wimi_page.tab._tab.Emulation.setDeviceMetricsOverride(
        width=1130, height=689, deviceScaleFactor=1, mobile=False)
    wimi_page.goto('entry-form', query={'session_id': session_id})
    wait_for_form_ready(wimi_page)
    wimi_page.locator(testid='entry-form-media-browse-existing-button').click()
    assert wait_for(wimi_page, f"document.querySelectorAll('.image-browser-card').length === {IMAGES}"), \
        'the picker did not list every seeded image'
    # Let the open animation finish before measuring boxes.
    wimi_page.wait_for_timeout(400)
    assert wimi_page.eval_js('window.innerHeight') == 689, 'the viewport override did not take'

    got = wimi_page.eval_js("""(() => {
        const grid = document.querySelector('.image-browser-grid');
        const cards = Array.from(grid.querySelectorAll('.image-browser-card'));
        const clipped = cards.filter(c => c.scrollHeight > c.clientHeight + 1);
        const thumb = cards[0].querySelector('.image-browser-thumb').getBoundingClientRect();
        const name = cards[0].querySelector('.image-browser-name');
        const card = cards[0].getBoundingClientRect();
        const nameBox = name.getBoundingClientRect();
        return {
            cards: cards.length,
            clipped: clipped.length,
            cardHeight: Math.round(card.height),
            thumbHeight: Math.round(thumb.height),
            nameInside: nameBox.bottom <= card.bottom + 1 && nameBox.height > 0,
            gridScrolls: grid.scrollHeight > grid.clientHeight + 1,
            // The condition the bug needs: the dialog is at its 85vh cap.
            atCap: Math.abs(grid.closest('.image-browser-container').getBoundingClientRect().height
                            - innerHeight * 0.85) <= 2,
        };
    })()""")

    # The condition the bug needs. Measured unfixed at this viewport: every
    # card 26 px tall against a 90 px thumbnail, and the grid NOT scrolling,
    # because the squashed rows fit -- so "the grid scrolls" cannot be the
    # control; it is what the fixed page must do instead.
    assert got['atCap'], f'the dialog is not at its height cap, so nothing was tested: {got}'
    assert got['clipped'] == 0, f'{got["clipped"]} of {got["cards"]} cards are cut short: {got}'
    assert got['gridScrolls'], f'50 whole cards should not fit; the grid must scroll: {got}'
    assert got['cardHeight'] >= got['thumbHeight'], got
    assert got['nameInside'], f'the file name is cut off: {got}'
