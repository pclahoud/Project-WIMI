"""Card text an assistant writes into Anki, made safe first (#1203 Wave 4).

Plan: ``docs/planning/ASSISTANT_ANKI_PLAN.md``, *Design, 6*. Anki stores a
note's fields as HTML and its reviewer runs that HTML, scripts and remote
fetches included, on every review on every device the student syncs to. So
every field value an assistant sends is cleaned by :func:`sanitise_field`
before the change is read, described or made:

* **Tags** are kept from the same allowlist ``rich_html.js`` keeps
  (``KEEP_TAGS``); what is inside ``script``, ``style``, ``iframe`` and the
  rest of ``DROP_TAGS`` goes with them; any other tag is dropped and its
  text kept.
* **Attributes** from ``rich_html.js``'s ``KEEP_ATTRS`` only, so no ``on*``
  handler survives; ``style`` keeps only ``KEEP_STYLE``'s properties, and
  never a value that could fetch (``url(``, ``image-set(``,
  ``expression(``, ``@import``) or hide one behind a CSS escape (``\\``).
* **A link** (``<a href>``) keeps ``http:``, ``https:`` and ``mailto:``
  only; a ``javascript:`` or ``data:`` link loses its address and keeps its
  text.
* **An image** (``<img src>``) may name only a bare file name in Anki's
  media folder. A remote address is **refused** (:class:`FieldError`), not
  removed: the reviewer would fetch it on every review, which is a beacon
  (CLAUDE.md's ``LocalContentCanAccessRemoteUrls`` reasoning, in Anki's
  window instead of WIMI's). So is a ``data:`` image: images reach Anki
  through ``anki_add_image_to_note`` and ``app.image_intake``. Whether the
  named file exists is the caller's question (it needs Anki), so the names
  are returned in :attr:`Sanitised.media`.
* **Cloze** (``{{c1::...}}``), **MathJax** (``\\(...\\)``) and
  **``[sound:...]``** are text and pass; a sound's file name is returned in
  :attr:`Sanitised.media` too, so a missing file can be refused.
* **Caps**: :data:`FIELD_MAX_BYTES` per field and :data:`NOTE_MAX_BYTES`
  per note, after cleaning. A note over them is refused, never cut.

What was removed is counted in :attr:`Sanitised.removed`, so the tool's
reply can say so (the plan: "reported, not silent").

Templates and styling are **not** cleaned here: they are code by design, and
the owner's Q6 ("Everything") lets the assistant write them.

:func:`card_text` is the other half of *Design, 6*: a field reduced to the
words the student's-own-words check compares (owner's Q17, "Option B + C").

Standard library only, like ``client.py``: no Qt, no database.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, Iterable, List, Optional, Tuple

__all__ = [
    "FIELD_MAX_BYTES", "NOTE_MAX_BYTES", "FieldError", "Sanitised",
    "card_text", "check_note_size", "image_tag", "is_bare_media_name",
    "media_name_for", "sanitise_field", "sanitise_fields",
]

#: One field, after cleaning (*Design, 6*): a card's side is not a document.
FIELD_MAX_BYTES = 64 * 1024
#: One note, all its fields together, after cleaning.
NOTE_MAX_BYTES = 256 * 1024

#: ``rich_html.js``'s ``KEEP_TAGS``, the same list (a test reads both).
KEEP_TAGS = frozenset({
    'p', 'br', 'div', 'span', 'b', 'strong', 'i', 'em', 'u', 's', 'strike',
    'del', 'ins', 'sub', 'sup', 'small', 'mark', 'ul', 'ol', 'li',
    'blockquote', 'pre', 'code', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
    'colgroup', 'col', 'a', 'img',
})

#: ``rich_html.js``'s ``DROP_TAGS``: dropped WITH their content.
DROP_TAGS = frozenset({
    'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed',
    'applet', 'link', 'meta', 'base', 'template', 'noscript', 'svg', 'math',
    'form', 'input', 'button', 'textarea', 'select', 'option', 'audio',
    'video', 'source', 'track', 'canvas', 'portal', 'head', 'title',
})

#: ``rich_html.js``'s ``KEEP_ATTRS``.
KEEP_ATTRS = frozenset({
    'class', 'title', 'dir', 'lang', 'colspan', 'rowspan', 'scope',
    'headers', 'width', 'height', 'align', 'valign', 'border',
    'cellpadding', 'cellspacing', 'start', 'reversed', 'type', 'alt',
    'data-formula',
})

#: ``rich_html.js``'s ``KEEP_STYLE``.
KEEP_STYLE = frozenset({
    'color', 'background-color',
    'font-family', 'font-size', 'font-style', 'font-weight', 'font-variant-caps',
    'line-height', 'letter-spacing', 'word-spacing',
    'text-align', 'text-indent', 'text-transform', 'vertical-align',
    'text-decoration-line', 'text-decoration-style', 'text-decoration-color',
    'text-decoration-thickness',
    'white-space', 'white-space-collapse', 'text-wrap-mode', 'direction',
    'width', 'height', 'min-width', 'max-width', 'min-height', 'max-height',
    'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
    'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
    'border-collapse', 'border-spacing',
    '-webkit-border-horizontal-spacing', '-webkit-border-vertical-spacing',
    'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
    'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
    'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
    'border-top-left-radius', 'border-top-right-radius',
    'border-bottom-right-radius', 'border-bottom-left-radius',
    'list-style-type', 'float', 'clear', 'table-layout', 'caption-side',
})

_VOID = frozenset({'br', 'hr', 'img', 'col'})
_SAFE_HREF = re.compile(r'^(https?:|mailto:)', re.IGNORECASE)
_NONNEGATIVE = re.compile(r'^(auto|0|[0-9.]+[a-z%]*)$', re.IGNORECASE)
_FETCHING_CSS = re.compile(r'(url|image-set|-webkit-image-set|expression)\s*\(|@import|\\',
                           re.IGNORECASE)
_SOUND = re.compile(r'\[sound:([^\]]*)\]')
_CLOZE = re.compile(r'\{\{c\d+::(.*?)(?:::(.*?))?\}\}', re.DOTALL)
_MATHJAX = re.compile(r'\\[()\[\]]')
_TAG = re.compile(r'<[^>]*>')
_BARE_NAME = re.compile(r'^[^/\\:?#<>"*|\x00-\x1f]+$')


class FieldError(ValueError):
    """A field WIMI will not send to Anki, with a sentence a model can act
    on. ``code`` names the rule."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Sanitised:
    """One cleaned field: ``html`` to store, the media file names it names
    (images and sounds), and what cleaning took out, by kind."""
    html: str
    media: List[str] = field(default_factory=list)
    removed: Dict[str, int] = field(default_factory=dict)


def is_bare_media_name(name: str) -> bool:
    """Whether ``name`` names a file in Anki's media folder and nothing
    else: no folder, no scheme, no query, not hidden."""
    name = (name or '').strip()
    return bool(name) and not name.startswith('.') and bool(_BARE_NAME.match(name))


def _bump(removed: Dict[str, int], key: str) -> None:
    removed[key] = removed.get(key, 0) + 1


def _clean_style(value: str, removed: Dict[str, int]) -> str:
    kept: List[str] = []
    for part in value.split(';'):
        if not part.strip():
            continue
        name, sep, val = part.partition(':')
        name, val = name.strip().lower(), val.strip()
        if not sep or name not in KEEP_STYLE or not val or _FETCHING_CSS.search(val):
            _bump(removed, 'style')
            continue
        if name.startswith('margin-') and not _NONNEGATIVE.match(val):
            _bump(removed, 'style')
            continue
        kept.append(f'{name}: {val}')
    return '; '.join(kept)


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out: List[str] = []
        self.media: List[str] = []
        self.removed: Dict[str, int] = {}
        self._dropping: List[str] = []   # the DROP_TAGS we are inside
        self._open: List[str] = []       # kept tags still open

    # -- tags ------------------------------------------------------------------

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, closed=False)

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, closed=True)

    def _start(self, tag, attrs, *, closed):
        tag = tag.lower()
        if self._dropping:
            if tag in DROP_TAGS and not closed and tag not in _VOID:
                self._dropping.append(tag)
            return
        if tag in DROP_TAGS:
            _bump(self.removed, 'script' if tag == 'script' else 'element')
            if not closed and tag not in _VOID:
                self._dropping.append(tag)
            return
        if tag not in KEEP_TAGS:
            _bump(self.removed, 'tag')
            return
        kept = self._attributes(tag, attrs)
        if kept is None:
            return  # an image with nothing to show
        text = '<' + tag + ''.join(
            f' {name}="{_html.escape(value, quote=True)}"' for name, value in kept) + '>'
        self.out.append(text)
        if tag not in _VOID and not closed:
            self._open.append(tag)

    def _attributes(self, tag, attrs) -> Optional[List[Tuple[str, str]]]:
        kept: List[Tuple[str, str]] = []
        src = None
        for name, value in attrs:
            name = (name or '').lower()
            value = '' if value is None else value
            if name.startswith('on'):
                _bump(self.removed, 'handler')
                continue
            if tag == 'a' and name == 'href':
                if _SAFE_HREF.match(value.strip()):
                    kept.append(('href', value.strip()))
                else:
                    _bump(self.removed, 'link')
                continue
            if tag == 'img' and name == 'src':
                src = value.strip()
                continue
            if name == 'style':
                style = _clean_style(value, self.removed)
                if style:
                    kept.append(('style', style))
                continue
            if name not in KEEP_ATTRS:
                _bump(self.removed, 'attribute')
                continue
            kept.append((name, value))
        if tag == 'img':
            if not src:
                _bump(self.removed, 'image')
                return None
            name = _html.unescape(src)
            if not is_bare_media_name(name):
                raise FieldError('outside_image', (
                    f"The image {src[:80]!r} is not a file in Anki's media folder. "
                    "Anki would fetch an outside address on every review, so WIMI "
                    "does not write one. Add an image with anki_add_image_to_note."))
            if name not in self.media:
                self.media.append(name)
            kept.insert(0, ('src', name))
        return kept

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._dropping:
            if tag == self._dropping[-1]:
                self._dropping.pop()
            return
        if tag in self._open:
            while self._open:
                top = self._open.pop()
                self.out.append(f'</{top}>')
                if top == tag:
                    break

    # -- text --------------------------------------------------------------------

    def handle_data(self, data):
        if self._dropping:
            return
        for match in _SOUND.finditer(data):
            name = match.group(1).strip()
            if not is_bare_media_name(name):
                raise FieldError('outside_sound', (
                    f"[sound:{name[:80]}] does not name a file in Anki's media folder."))
            if name not in self.media:
                self.media.append(name)
        self.out.append(_html.escape(data, quote=False))

    def handle_entityref(self, name):
        if not self._dropping:
            self.out.append(f'&{name};')

    def handle_charref(self, name):
        if not self._dropping:
            self.out.append(f'&#{name};')

    def handle_comment(self, data):
        _bump(self.removed, 'comment')

    def handle_decl(self, decl):
        _bump(self.removed, 'element')

    def handle_pi(self, data):
        _bump(self.removed, 'element')

    def unknown_decl(self, data):
        _bump(self.removed, 'element')

    def result(self) -> str:
        self.close()
        while self._open:
            self.out.append(f'</{self._open.pop()}>')
        return ''.join(self.out)


def sanitise_field(value) -> Sanitised:
    """``value`` cleaned for Anki (module docstring). Raises
    :class:`FieldError` for a remote or ``data:`` image, a ``[sound:]``
    that names no bare file, or a field over :data:`FIELD_MAX_BYTES`."""
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise FieldError('not_text', 'A field is text (Anki stores it as HTML).')
    cleaner = _Cleaner()
    cleaner.feed(value)
    out = cleaner.result()
    size = len(out.encode('utf-8'))
    if size > FIELD_MAX_BYTES:
        raise FieldError('field_too_large', (
            f"A field is {size:,} bytes after cleaning; WIMI writes at most "
            f"{FIELD_MAX_BYTES:,} bytes into one field. Split it, or shorten it."))
    return Sanitised(out, cleaner.media, cleaner.removed)


def sanitise_fields(fields) -> Tuple[Dict[str, str], List[str], Dict[str, int]]:
    """Every field of one note cleaned: ``(fields, media, removed)``. Raises
    :class:`FieldError` as :func:`sanitise_field` does, and for a note over
    :data:`NOTE_MAX_BYTES`."""
    if not isinstance(fields, dict) or not fields:
        raise FieldError('no_fields', 'Give the fields as an object of field name to text.')
    out: Dict[str, str] = {}
    media: List[str] = []
    removed: Dict[str, int] = {}
    for name, value in fields.items():
        name = str(name or '').strip()
        if not name:
            raise FieldError('no_fields', 'A field name is empty.')
        try:
            clean = sanitise_field(value)
        except FieldError as exc:
            raise FieldError(exc.code, f'The field {name}: {exc.message}') from None
        out[name] = clean.html
        media.extend(m for m in clean.media if m not in media)
        for key, n in clean.removed.items():
            removed[key] = removed.get(key, 0) + n
    check_note_size(out)
    return out, media, removed


def check_note_size(fields: Dict[str, str]) -> None:
    """Refuse a note whose fields together are over :data:`NOTE_MAX_BYTES`
    or any one over :data:`FIELD_MAX_BYTES`."""
    total = 0
    for name, value in (fields or {}).items():
        size = len(str(value or '').encode('utf-8'))
        if size > FIELD_MAX_BYTES:
            raise FieldError('field_too_large', (
                f"The field {name} is {size:,} bytes; WIMI writes at most "
                f"{FIELD_MAX_BYTES:,} bytes into one field."))
        total += size
    if total > NOTE_MAX_BYTES:
        raise FieldError('note_too_large', (
            f"The note is {total:,} bytes; WIMI writes at most {NOTE_MAX_BYTES:,} "
            "bytes into one note. Split it into several notes."))


def card_text(value: Optional[str]) -> str:
    """A field's words, for the student's-own-words check (owner's Q17):
    cloze markers give their answer and hint as words, MathJax delimiters go
    and keep what is between them, an image or a ``[sound:]`` is not words,
    and the markup goes. Entities are decoded. Not for display."""
    text = value or ''
    text = _CLOZE.sub(lambda m: ' '.join(p for p in m.groups() if p), text)
    text = _SOUND.sub(' ', text)
    text = _MATHJAX.sub(' ', text)
    text = _TAG.sub(' ', text)
    return ' '.join(_html.unescape(text).split())


def media_name_for(sha256: str, ext: str) -> str:
    """The name an assistant's image is stored under in Anki's media folder
    (*Design, 6*): ``wimi-<first 16 hex of its sha256>.<ext>``, so the same
    bytes always get the same name and are stored once."""
    digest = ''.join(ch for ch in (sha256 or '').lower() if ch in '0123456789abcdef')
    if len(digest) < 16:
        raise ValueError('an image name needs its sha256')
    ext = (ext or '').lstrip('.').lower()
    if not ext or not ext.isalnum():
        raise ValueError('an image name needs its extension')
    return f'wimi-{digest[:16]}.{ext}'


def image_tag(name: str, alt: Optional[str] = None) -> str:
    """``<img src="name" alt="...">`` for a file in Anki's media folder."""
    if not is_bare_media_name(name):
        raise ValueError('not a media file name')
    out = f'<img src="{_html.escape(name, quote=True)}"'
    if alt:
        out += f' alt="{_html.escape(" ".join(str(alt).split())[:500], quote=True)}"'
    return out + '>'


def referenced_media(values: Iterable[str]) -> List[str]:
    """Every media file name the given (already cleaned) fields name."""
    names: List[str] = []
    for value in values:
        for name in sanitise_field(value).media:
            if name not in names:
                names.append(name)
    return names
