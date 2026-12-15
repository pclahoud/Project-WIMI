"""Regression: an image's caption, in all four places it shows (#1031).

The owner's decisions: one caption per image, shared by every entry it is on
(1); shown under the thumbnail on the entry form, in the full-size viewer,
on the entry detail page and in both image pickers (2); and it is the
image's alt text, the file name when there is none (3).

The caption is the student's typed text, so it is seeded with markup that
would run if any of those places interpolated it into HTML (#548/#588):
each place must show it as text, draw no extra ``<img>``, and fire no
handler. The edit dialog is driven with hit-tested clicks and real key
events; it says how many entries share the caption, saves, redraws the
thumbnail, and puts focus back on the button that opened it.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from _helpers import a11y
from _helpers.subject_map import box, hit_click, sel, wait_for
from _helpers.w114_form_ready import poll, wait_for_form_ready
from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

CAPTION = 'ST elevation "V1" <img src=x onerror=window.__cap_fired=1> & more'
SECOND = 'Delta <b onmouseover=window.__cap_fired=2>wave</b>'
NEW_CAPTION = 'Anterior STEMI, as I read it'


def _seed(db) -> dict:
    exam = db.create_exam_context(exam_name='Captions', exam_description='#1031')
    subject = db.create_subject_node(exam.exam_name, 'Cardio', 'System')
    here = db.create_review_session(
        exam_context_id=exam.id, total_questions=5, total_incorrect=2,
        session_name='Caption session', date_encountered=date.today())
    there = db.create_review_session(
        exam_context_id=exam.id, total_questions=5, total_incorrect=1,
        session_name='Other session', date_encountered=date.today())
    entry = db.create_question_entry(here.id, 'a', 'b', reflection='<p>r</p>',
                                     primary_subject_ids=[subject.id])
    other = db.create_question_entry(there.id, 'a', 'b', reflection='<p>r</p>',
                                     primary_subject_ids=[subject.id])
    shared = db.add_entry_media(entry.id, 'no-such-file-1', original_filename='ecg.png',
                                mime_type='image/png', file_size_bytes=10,
                                linked_subject_ids=[subject.id])
    db.attach_existing_media_to_entry(shared.id, other.id)
    db.update_media_caption(shared.id, CAPTION)
    # Only on the other entry, tagged with the same subject: a candidate in
    # this entry's "+ Add existing" picker.
    candidate = db.add_entry_media(other.id, 'no-such-file-2', original_filename='delta.png',
                                   mime_type='image/png', file_size_bytes=10,
                                   linked_subject_ids=[subject.id])
    db.update_media_caption(candidate.id, SECOND)
    db.conn.commit()
    return {'session': here.id, 'entry': entry.id, 'other': other.id,
            'shared': shared.id, 'candidate': candidate.id}


def _no_markup_ran(page: WimiPage) -> None:
    page.wait_for_timeout(300)   # a broken <img>'s onerror fires async
    assert page.eval_js('window.__cap_fired === undefined'), (
        'a caption was interpolated into markup and its handler ran')


#: The image's description: an <img>'s alt, or -- where the seeded file is
#: missing and the page draws a placeholder -- the placeholder's label.
ALT_JS = """
const ALT = el => {
    const img = el.querySelector('img');
    if (img) return img.alt;
    const ph = el.querySelector('[role="img"]');
    return ph ? ph.getAttribute('aria-label') : null;
};
"""


def _read(page: WimiPage, js: str) -> dict:
    return json.loads(page.eval_js(f'(() => {{ {ALT_JS} return JSON.stringify(({js})()); }})()'))


def _click(page: WimiPage, testid: str) -> None:
    page.eval_js(f"document.querySelector('{sel(testid)}').scrollIntoView({{block: 'center'}})")
    page.wait_for_timeout(150)
    point = box(page, testid)
    assert point, f'{testid} is not on the page'
    # A dialog that just closed can still be on top for a frame or two while
    # its fade runs (measured on the native arm): wait until the point is the
    # target's before pressing, so a press never lands on something else.
    wait_for(page, f"""(() => {{
        const el = document.elementFromPoint({point['x']}, {point['y']});
        const t = el && el.closest('[data-testid]');
        return !!t && t.getAttribute('data-testid') === '{testid}';
    }})()""")
    hit = hit_click(page, point['x'], point['y'])
    assert hit == testid, f'the click at {testid} hit {hit!r}'


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_form_shows_the_caption_and_edits_it(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    s = _seed(wimi_session.user.db)
    wimi_page.goto('entry-form', query={'session_id': s['session']})
    wait_for_form_ready(wimi_page)
    thumb = f"entry-form-media-thumbnail-{s['shared']}"
    assert poll(wimi_page, f"!!document.querySelector('{sel(thumb + '-caption')}')",
                timeout_ms=20000), 'the thumbnail never drew its caption'

    # ---- under the thumbnail, and as its alt text
    got = _read(wimi_page, f"""() => {{
        const t = document.querySelector('{sel(thumb)}');
        return {{
            caption: t.querySelector('.thumbnail-caption').textContent,
            alt: t.querySelector('.thumbnail-image-container img').alt,
            imgs: t.querySelectorAll('img').length,
            name: t.querySelector('.thumbnail-name').textContent.trim(),
        }};
    }}""")
    assert got == {'caption': CAPTION, 'alt': CAPTION, 'imgs': 1, 'name': 'ecg.png'}, got
    _no_markup_ran(wimi_page)

    # ---- the full-size viewer
    _click(wimi_page, thumb + '-fullscreen-button')
    got = _read(wimi_page, """() => ({
        line: document.querySelector('#media-modal-caption').textContent,
        alt: document.querySelector('#media-modal-image').alt,
        shown: getComputedStyle(document.querySelector('#media-modal')).display,
    })""")
    assert got == {'line': CAPTION, 'alt': CAPTION, 'shown': 'flex'}, got

    # ---- Edit caption from the viewer: the dialog says the caption is shared
    _click(wimi_page, 'entry-form-media-modal-caption-button')
    assert wait_for(wimi_page, f"document.activeElement === document.querySelector('{sel('entry-form-media-caption-input')}')")
    got = _read(wimi_page, f"""() => ({{
        value: document.querySelector('{sel('entry-form-media-caption-input')}').value,
        shared: document.querySelector('{sel('entry-form-media-caption-shared')}').textContent,
        hidden: document.querySelector('{sel('entry-form-media-caption-shared')}').hidden,
    }})""")
    assert got == {'value': CAPTION, 'shared': 'This caption shows on 2 entries.',
                   'hidden': False}, got
    a11y.enable(wimi_page)
    node = a11y.ax_node(wimi_page, '#media-caption-modal [data-modal-surface]')
    assert node['role'] == 'dialog' and node['name'] == 'Edit caption', a11y.describe(node)
    node = a11y.ax_node(wimi_page, sel('entry-form-media-caption-input'))
    assert node['name'].startswith('Caption, shown under the image'), a11y.describe(node)

    # Escape closes the caption dialog and leaves the viewer open.
    a11y.real_key(wimi_page, 'Escape')
    assert wimi_page.eval_js(
        "getComputedStyle(document.querySelector('#media-caption-modal')).display") == 'none'
    assert wimi_page.eval_js(
        "getComputedStyle(document.querySelector('#media-modal')).display") == 'flex'
    a11y.real_key(wimi_page, 'Escape')

    # ---- Edit caption from the thumbnail, typed with real keys
    _click(wimi_page, thumb + '-caption-button')
    assert wait_for(wimi_page, f"document.activeElement === document.querySelector('{sel('entry-form-media-caption-input')}')")
    wimi_page.eval_js(f"document.querySelector('{sel('entry-form-media-caption-input')}').select()")
    a11y.real_type(wimi_page, NEW_CAPTION)
    a11y.real_key(wimi_page, 'Enter')
    assert wait_for(wimi_page, f"""
        (document.querySelector('{sel(thumb + '-caption')}') || {{}}).textContent === {json.dumps(NEW_CAPTION)}
    """), 'the thumbnail did not redraw with the new caption'
    assert wimi_page.eval_js(
        f"document.querySelector('{sel(thumb)} .thumbnail-image-container img').alt") == NEW_CAPTION
    assert wimi_page.eval_js(
        "document.activeElement && document.activeElement.getAttribute('data-testid')"
    ) == thumb + '-caption-button', 'focus did not return to the redrawn Edit caption button'

    db = wimi_session.user.db
    assert db.get_entry_media(s['shared']).caption == NEW_CAPTION
    # Decision 1: the other entry sees the same caption.
    assert [m.caption for m in db.get_entry_media_list(s['other'])][0] == NEW_CAPTION

    # ---- an over-long caption is refused in the dialog, with the sentence
    _click(wimi_page, thumb + '-caption-button')
    wimi_page.eval_js(f"""(() => {{
        const box = document.querySelector('{sel('entry-form-media-caption-input')}');
        box.removeAttribute('maxlength');
        box.value = 'x'.repeat(1001);
    }})()""")
    _click(wimi_page, 'entry-form-media-caption-save-button')
    assert wait_for(wimi_page, f"!document.querySelector('{sel('entry-form-media-caption-error')}').hidden")
    assert 'at most 1,000 characters' in wimi_page.eval_js(
        f"document.querySelector('{sel('entry-form-media-caption-error')}').textContent")
    assert db.get_entry_media(s['shared']).caption == NEW_CAPTION
    _click(wimi_page, 'entry-form-media-caption-cancel-button')


@pytest.mark.slow
@pytest.mark.regression
def test_both_pickers_show_the_caption_as_text(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    s = _seed(wimi_session.user.db)
    wimi_page.goto('entry-form', query={'session_id': s['session']})
    wait_for_form_ready(wimi_page)

    # ---- "+ Add existing": the image on the other entry, by subject
    assert poll(wimi_page, "!document.getElementById('btn-attach-existing-media').disabled",
                timeout_ms=20000), 'no attach candidate was found'
    _click(wimi_page, 'entry-form-media-attach-existing-button')
    row = f"attach-existing-item-media-{s['candidate']}"
    assert wait_for(wimi_page, f"!!document.querySelector('{sel(row + '-caption')}')")
    got = _read(wimi_page, f"""() => {{
        const r = document.querySelector('{sel(row)}');
        return {{
            caption: r.querySelector('.attach-existing-caption').textContent,
            alt: ALT(r),
            imgs: r.querySelectorAll('img').length,
            bold: r.querySelectorAll('b').length,
        }};
    }}""")
    # The seeded file is missing, so the row draws a placeholder and no <img>:
    # 0 means the caption drew none either.
    assert got == {'caption': SECOND, 'alt': SECOND, 'imgs': 0, 'bold': 0}, got
    _click(wimi_page, 'attach-existing-cancel-button')

    # ---- Browse Existing Images: searching by caption finds it
    _click(wimi_page, 'entry-form-media-browse-existing-button')
    card = f"entry-form-image-browser-card-{s['candidate']}"
    assert wait_for(wimi_page, f"!!document.querySelector('{sel(card)}')")
    # Searching by caption text finds it (#1031 decision 4's picker half).
    _click(wimi_page, 'entry-form-image-browser-search-input')
    a11y.real_type(wimi_page, 'Delta')
    assert wait_for(wimi_page, f"""
        document.querySelectorAll('.image-browser-card').length === 1
        && !!document.querySelector('{sel(card)}')
    """), 'searching Browse Existing for caption text did not find the image'
    got = _read(wimi_page, f"""() => {{
        const c = document.querySelector('{sel(card)}');
        return {{
            caption: c.querySelector('.image-browser-caption').textContent,
            alt: c.querySelector('img').alt,
            imgs: c.querySelectorAll('img').length,
            bold: c.querySelectorAll('b').length,
        }};
    }}""")
    assert got == {'caption': SECOND, 'alt': SECOND, 'imgs': 1, 'bold': 0}, got
    _no_markup_ran(wimi_page)


@pytest.mark.slow
@pytest.mark.regression
def test_the_entry_detail_page_shows_the_caption(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    s = _seed(wimi_session.user.db)
    wimi_page.goto('entry-detail', query={'id': s['other']})
    assert poll(wimi_page, "!!document.querySelector('[data-testid=\"detail-attachment-caption-0\"]')",
                timeout_ms=20000), 'the attachment caption never drew'
    got = _read(wimi_page, """() => {
        const cells = Array.from(document.querySelectorAll('#attachments-grid > *'));
        return cells.map(c => ({
            caption: (c.querySelector('.attachment-caption') || {}).textContent || null,
            alt: ALT(c),
            imgs: c.querySelectorAll('img').length,
        }));
    }""")
    # Missing files draw placeholders, so 0 <img>: the caption added none.
    assert got == [
        {'caption': CAPTION, 'alt': CAPTION, 'imgs': 0},
        {'caption': SECOND, 'alt': SECOND, 'imgs': 0},
    ], got
    _no_markup_ran(wimi_page)

    # The lightbox: the caption under the full image, and as its alt.
    _click(wimi_page, 'detail-attachment-thumb-0')
    got = _read(wimi_page, """() => ({
        line: document.getElementById('lightbox-caption').textContent,
        alt: document.getElementById('lightbox-image').alt,
    })""")
    assert got == {'line': CAPTION, 'alt': CAPTION}, got


@pytest.mark.slow
@pytest.mark.regression
def test_an_image_with_no_caption_falls_back_to_its_name(
    wimi_session: WimiTestSession, wimi_page: WimiPage
) -> None:
    """Decision 3's fallback, and the control for the tests above: no
    caption draws no caption line, and the alt is the file name."""
    s = _seed(wimi_session.user.db)
    db = wimi_session.user.db
    db.update_media_caption(s['shared'], None)
    db.update_media_filename(s['shared'], 'my ecg.png')
    db.conn.commit()
    wimi_page.goto('entry-form', query={'session_id': s['session']})
    wait_for_form_ready(wimi_page)
    thumb = f"entry-form-media-thumbnail-{s['shared']}"
    assert poll(wimi_page, f"!!document.querySelector('{sel(thumb)}')", timeout_ms=20000)
    got = _read(wimi_page, f"""() => {{
        const t = document.querySelector('{sel(thumb)}');
        return {{
            captions: t.querySelectorAll('.media-caption').length,
            alt: t.querySelector('.thumbnail-image-container img').alt,
        }};
    }}""")
    assert got == {'captions': 0, 'alt': 'my ecg.png'}, got
