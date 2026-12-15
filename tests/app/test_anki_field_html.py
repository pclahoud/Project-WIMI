"""The field sanitiser for card text going into Anki (#1203 Wave 4).

``app.anki.field_html``, one rule per test, each one a mutation would turn
red: scripts and their content, ``on*`` handlers, ``javascript:`` and
``data:`` links, a remote or ``data:`` image refused, an image or sound that
names no bare file refused, the caps, and ``style`` that could fetch. Plus
the words the own-words check compares (``card_text``) and the image name.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.anki import field_html
from app.anki.field_html import (
    FIELD_MAX_BYTES, NOTE_MAX_BYTES, FieldError, card_text, image_tag, media_name_for,
    sanitise_field, sanitise_fields,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def test_a_script_goes_with_everything_inside_it():
    out = sanitise_field('Before<script>alert("x")</script>After')
    assert out.html == 'BeforeAfter'
    assert out.removed == {'script': 1}


def test_an_event_handler_is_removed_and_the_element_kept():
    out = sanitise_field('<b onclick="steal()" onmouseover=x>bold</b>')
    assert out.html == '<b>bold</b>'
    assert out.removed['handler'] == 2


@pytest.mark.parametrize('href', ['javascript:alert(1)', ' JavaScript:x', 'data:text/html,x',
                                  'vbscript:x'])
def test_a_link_that_runs_or_embeds_loses_its_address(href):
    out = sanitise_field(f'<a href="{href}">here</a>')
    assert out.html == '<a>here</a>' and out.removed['link'] == 1


def test_an_ordinary_link_keeps_its_address():
    assert sanitise_field('<a href="https://example.org/x">x</a>').html == \
        '<a href="https://example.org/x">x</a>'


@pytest.mark.parametrize('src', ['https://tracker.test/p.png', '//tracker.test/p.png',
                                 'http:p.png', 'data:image/png;base64,AAAA',
                                 '../outside.png', 'folder/inside.png', '.hidden.png'])
def test_an_image_that_is_not_a_bare_media_file_is_refused(src):
    with pytest.raises(FieldError) as exc:
        sanitise_field(f'<img src="{src}">')
    assert exc.value.code == 'outside_image'


def test_a_bare_media_file_image_is_kept_and_named():
    out = sanitise_field('<img src="heart.png" alt="A heart" onerror="x()">')
    assert out.html == '<img src="heart.png" alt="A heart">'
    assert out.media == ['heart.png']


def test_an_image_with_no_source_is_dropped():
    out = sanitise_field('a<img alt="x">b')
    assert out.html == 'ab' and out.removed['image'] == 1


def test_a_sound_names_its_file_and_a_sound_outside_the_folder_is_refused():
    assert sanitise_field('[sound:beat.mp3]').media == ['beat.mp3']
    with pytest.raises(FieldError):
        sanitise_field('[sound:https://x.test/a.mp3]')


@pytest.mark.parametrize('style', ['background: url(http://x.test/a.png)',
                                   'background-image: image-set("a.png" 1x)',
                                   'color: re\\64', 'width: expression(alert(1))',
                                   'position: fixed', 'margin-top: -40px'])
def test_a_style_that_could_fetch_hide_or_overlap_is_removed(style):
    out = sanitise_field(f'<span style="{style}">x</span>')
    assert out.html == '<span>x</span>' and out.removed['style'] >= 1


def test_a_safe_style_is_kept():
    assert sanitise_field('<span style="color: red; font-weight: bold">x</span>').html == \
        '<span style="color: red; font-weight: bold">x</span>'


def test_an_unknown_tag_keeps_its_text_and_a_dropped_one_does_not():
    out = sanitise_field('<custom-thing>kept</custom-thing><iframe>gone</iframe>'
                         '<svg><text>gone</text></svg>')
    assert out.html == 'kept'


def test_cloze_mathjax_and_entities_pass_untouched():
    text = '{{c1::mitral::valve}} \\(x^2 &lt; y\\) &amp; [sound:a.mp3]'
    assert sanitise_field(text).html == text


def test_cleaning_twice_changes_nothing():
    once = sanitise_field('<p>a <b onclick=x>b</b><script>c</script> &amp; d</p>').html
    assert sanitise_field(once).html == once


def test_a_field_over_its_cap_is_refused_not_cut():
    sanitise_field('x' * FIELD_MAX_BYTES)
    with pytest.raises(FieldError) as exc:
        sanitise_field('x' * (FIELD_MAX_BYTES + 1))
    assert exc.value.code == 'field_too_large'


def test_a_note_over_its_cap_is_refused():
    per = FIELD_MAX_BYTES - 10
    n = NOTE_MAX_BYTES // per + 1
    with pytest.raises(FieldError) as exc:
        sanitise_fields({f'F{i}': 'x' * per for i in range(n)})
    assert exc.value.code == 'note_too_large'


def test_the_allowlists_are_rich_html_js_own():
    """The same lists as the page's renderer, read out of rich_html.js."""
    source = (ROOT / 'src/web/js/rich_html.js').read_text(encoding='utf-8')

    def js_set(name):
        body = re.search(rf'const {name} = new Set\(\[(.*?)\]\);', source, re.S).group(1)
        return frozenset(re.findall(r"'([^']+)'", body))
    assert field_html.KEEP_TAGS == js_set('KEEP_TAGS')
    assert field_html.DROP_TAGS == js_set('DROP_TAGS')
    assert field_html.KEEP_ATTRS == js_set('KEEP_ATTRS')
    assert field_html.KEEP_STYLE == js_set('KEEP_STYLE')


# -- the words the own-words check compares -------------------------------------------------

@pytest.mark.parametrize('field, words', [
    ('The {{c1::mitral}} valve has two leaflets',
     'The mitral valve has two leaflets'),
    ('{{c1::Preload::which load}} rises', 'Preload which load rises'),
    ('Area is \\(\\pi r^2\\)', 'Area is \\pi r^2'),
    ('<b>Bold</b> and <img src="a.png"> [sound:x.mp3] done', 'Bold and done'),
    ('Tom &amp; Jerry', 'Tom & Jerry'),
])
def test_card_text_is_the_words_a_student_would_have_written(field, words):
    assert card_text(field) == words


def test_the_image_name_is_its_checksum():
    sha = 'ab' * 32
    assert media_name_for(sha, '.PNG') == 'wimi-abababababababab.png'
    with pytest.raises(ValueError):
        media_name_for('abc', 'png')
    assert image_tag('wimi-ab.png', 'A "quoted" alt') == \
        '<img src="wimi-ab.png" alt="A &quot;quoted&quot; alt">'
