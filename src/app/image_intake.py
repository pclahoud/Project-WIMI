"""The one check every image an assistant or MCP client adds goes through
(#1153 Wave 0, plan ``docs/planning/ASSISTANT_IMAGES_PLAN.md`` section 1).

Qt-free on purpose: the stdio MCP server, the in-app server's thread and the
assistant panel's worker all call it, and none of them may import a widget.
``tests/app/test_image_intake.py`` imports this module in a child process with
PyQt6 blocked to keep it that way.

What it does, in order, before anything is written:

1. **Size caps, before decoding** (:data:`RASTER_MAX_BYTES`,
   :data:`SVG_MAX_BYTES`, :data:`CLIENT_MAX_BYTES`, and
   :data:`CLIENT_MAX_BASE64_CHARS` for the base64 text itself).
2. **The type comes from the bytes**, never from the file name or a declared
   type. ``MediaManager._detect_mime_type`` trusts the name first; this does
   not, and it does not change that method either: the owner's answer 3 on
   #1153 keeps the student's own uploads on their current path.
3. **A raster must decode** with Pillow, as the type it was sniffed as, and
   stay within :data:`MAX_PIXELS`. The bytes are kept as received.
4. **An SVG is sanitised** (:func:`sanitise_svg`): no DOCTYPE or ENTITY, the
   SVG namespace required, scripts, event handlers and external references
   removed, and serialised again with the document's own prefixes.
5. **The stored name** is a clean basename with the sniffed type's extension.

It also holds :func:`path_is_within` (moved here from ``browser_pane``,
which re-exports it for #1028) and :func:`check_disk_path` /
:func:`read_disk_image` for a file on this computer (source 3, Wave 4).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import os
import re
import stat
import struct
import unicodedata
import warnings
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MIB = 1024 * 1024

#: A raster image from any source. Covers phone photos; each form load sends
#: every image whole over the bridge as a data URL, so larger costs every
#: entry that carries one.
RASTER_MAX_BYTES = 10 * MIB

#: An SVG from any source. It is text, and a drawing a model writes is small.
SVG_MAX_BYTES = 1 * MIB

#: Bytes an MCP client sends in the call (source 2), after decoding.
CLIENT_MAX_BYTES = 5 * MIB

#: The base64 text of source 2 is refused above this many characters, before
#: it is decoded. 5 MiB encodes to 6,990,508 characters.
CLIENT_MAX_BASE64_CHARS = 7_000_000

#: Every raster, whatever its byte size: width x height.
MAX_PIXELS = 50_000_000

#: An SVG nested deeper than this is refused (the serialiser is iterative,
#: but nothing legitimate is this deep).
SVG_MAX_DEPTH = 256

#: Longest stored name, extension included.
MAX_NAME_CHARS = 255

#: The sources an image comes from (plan section 2's ``source.kind``).
SOURCE_KINDS = ('page', 'client', 'disk')

#: The types an assistant may add, and the extension each is stored under.
#: A local copy of ``app.media_manager.SUPPORTED_MIME_TYPES``;
#: ``test_the_types_match_the_media_manager`` ties the two together.
ASSISTANT_IMAGE_TYPES: Dict[str, str] = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/gif': '.gif',
    'image/webp': '.webp',
    'image/bmp': '.bmp',
    'image/svg+xml': '.svg',
}

#: The file name extensions a file on this computer may resolve to.
IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg')

SUPPORTED_TYPES_SENTENCE = 'WIMI accepts PNG, JPEG, GIF, WebP, BMP and SVG images.'

SVG_NS = 'http://www.w3.org/2000/svg'
XLINK_NS = 'http://www.w3.org/1999/xlink'
XHTML_NS = 'http://www.w3.org/1999/xhtml'
XML_NS = 'http://www.w3.org/XML/1998/namespace'

#: Pillow's format name for each raster type.
_PILLOW_FORMATS = {
    'image/png': 'PNG',
    'image/jpeg': 'JPEG',
    'image/gif': 'GIF',
    'image/webp': 'WEBP',
    'image/bmp': 'BMP',
}


class IntakeError(ValueError):
    """A refusal, with a sentence a student or a model can act on.

    ``code`` names the rule, so a caller (and a test) can tell refusals apart
    without matching the sentence.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Intake:
    """An image that passed every check. ``data`` is what gets stored."""
    data: bytes
    mime_type: str
    ext: str
    width: Optional[int]
    height: Optional[int]
    sha256: str
    name: str
    #: What sanitising took out, by kind (SVG only; empty for a raster).
    removed: Dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# The pipeline
# ---------------------------------------------------------------------------

def size_cap(mime_type: str, source_kind: str) -> int:
    """The largest image, in bytes, of this type from this source."""
    cap = SVG_MAX_BYTES if mime_type == 'image/svg+xml' else RASTER_MAX_BYTES
    if source_kind == 'client':
        cap = min(cap, CLIENT_MAX_BYTES)
    return cap


def intake(data: bytes, *, source_kind: str, declared_name: str = '') -> Intake:
    """Check ``data`` and return what may be stored, or raise IntakeError.

    ``declared_name`` is used for the stored name only; it never decides the
    type.
    """
    if source_kind not in SOURCE_KINDS:
        raise IntakeError('bad_source', f'Unknown image source {source_kind!r}.')
    if not isinstance(data, (bytes, bytearray)):
        raise IntakeError('not_bytes', 'An image must arrive as bytes.')
    data = bytes(data)
    if not data:
        raise IntakeError('empty', 'The image is empty.')

    mime_type = sniff_type(data)
    if mime_type is None:
        raise IntakeError(
            'unsupported_type',
            'This is not an image WIMI can store. ' + SUPPORTED_TYPES_SENTENCE)

    cap = size_cap(mime_type, source_kind)
    if len(data) > cap:
        raise _too_large(len(data), cap)

    removed: Dict[str, int] = {}
    if mime_type == 'image/svg+xml':
        data, removed, (width, height) = sanitise_svg(data)
    else:
        width, height = decode_raster(data, mime_type)

    ext = ASSISTANT_IMAGE_TYPES[mime_type]
    return Intake(
        data=data,
        mime_type=mime_type,
        ext=ext,
        width=width,
        height=height,
        sha256=hashlib.sha256(data).hexdigest(),
        name=stored_name(declared_name, ext),
        removed=removed,
    )


def decode_client_base64(text: str) -> bytes:
    """Source 2's base64 text to bytes, refusing a long one before decoding.

    A ``data:`` URL prefix is accepted and dropped; its declared type is
    ignored like any other. Whitespace is allowed (some clients wrap lines).
    """
    if not isinstance(text, str):
        raise IntakeError('base64_invalid', 'data_base64 must be a string.')
    if len(text) > CLIENT_MAX_BASE64_CHARS:
        raise IntakeError(
            'base64_too_long',
            f'The image data is {len(text):,} characters of base64; the most '
            f'WIMI accepts in one call is {CLIENT_MAX_BASE64_CHARS:,} '
            f'({CLIENT_MAX_BYTES // MIB} MB of image).')
    if text[:5].lower() == 'data:':
        header, _, text = text.partition(',')
        if ';base64' not in header.lower():
            raise IntakeError('base64_invalid',
                              'A data: URL must be base64 (";base64,").')
    compact = ''.join(text.split())
    try:
        return base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise IntakeError('base64_invalid',
                          'data_base64 is not valid base64.') from None


def _too_large(size: int, cap: int) -> IntakeError:
    return IntakeError(
        'too_large',
        f'The image is {size:,} bytes; the most WIMI accepts here is '
        f'{cap:,} bytes ({cap / MIB:g} MB).')


# ---------------------------------------------------------------------------
# Type
# ---------------------------------------------------------------------------

def sniff_type(data: bytes) -> Optional[str]:
    """The image type the bytes are, or None. Never looks at a name.

    A raster by its signature; an SVG is anything that starts (after a BOM
    and whitespace) with ``<``, and :func:`sanitise_svg` then requires an
    ``<svg>`` root in the SVG namespace, so HTML or other XML is refused
    there with its own sentence.
    """
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if data[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    if data[:2] == b'BM':
        return 'image/bmp'
    head = data[:1024]
    if head.startswith(b'\xef\xbb\xbf'):
        head = head[3:]
    if head.lstrip(b' \t\r\n').startswith(b'<'):
        return 'image/svg+xml'
    return None


# ---------------------------------------------------------------------------
# Raster
# ---------------------------------------------------------------------------

def decode_raster(data: bytes, mime_type: str) -> Tuple[int, int]:
    """Decode the raster fully, as the sniffed format, within MAX_PIXELS.

    Pillow is told to try the sniffed format only. The pixel cap is checked
    from the header, before any pixel is decoded, rather than by setting
    ``Image.MAX_IMAGE_PIXELS``: that is a process-wide setting, and the
    student's own uploads (whose thumbnails Pillow also makes) must keep
    their current behaviour (owner's answer 3 on #1153).
    """
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is a runtime dependency
        raise IntakeError('undecodable',
                          'This build cannot check images (Pillow is missing).')
    fmt = _PILLOW_FORMATS[mime_type]
    failures = (OSError, ValueError, SyntaxError, EOFError, struct.error,
                IndexError, TypeError, Image.DecompressionBombError,
                Image.DecompressionBombWarning)
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(data), formats=[fmt]) as img:
                found = img.format
                width, height = img.size
                if width * height > MAX_PIXELS:
                    raise _too_many_pixels(width, height)
                img.verify()
            with Image.open(io.BytesIO(data), formats=[fmt]) as img:
                if img.size != (width, height):
                    raise IntakeError('undecodable',
                                      'The image changed size between reads.')
                img.load()
        except IntakeError:
            raise
        except Image.DecompressionBombError:
            raise IntakeError(
                'too_many_pixels',
                f'The image has more than {MAX_PIXELS:,} pixels.') from None
        except failures as exc:
            raise IntakeError(
                'undecodable',
                f'The {fmt} image could not be read ({type(exc).__name__}); '
                'it may be damaged or cut short.') from None
    if found != fmt:
        raise IntakeError('format_mismatch',
                          f'The bytes start like {fmt} but decode as {found}.')
    if width <= 0 or height <= 0:
        raise IntakeError('undecodable', 'The image has no pixels.')
    return width, height


def _too_many_pixels(width: int, height: int) -> IntakeError:
    return IntakeError(
        'too_many_pixels',
        f'The image is {width:,} x {height:,} pixels; the most WIMI accepts '
        f'is {MAX_PIXELS:,} pixels.')


# ---------------------------------------------------------------------------
# SVG
# ---------------------------------------------------------------------------

#: Elements removed with everything inside them, in any namespace.
_DROP_ELEMENTS = frozenset({
    'script', 'foreignobject', 'iframe', 'embed', 'object', 'audio', 'video',
    'handler', 'listener',
})

#: Animation elements, removed when they animate a link or an event handler.
_ANIMATION_ELEMENTS = frozenset({
    'set', 'animate', 'animatemotion', 'animatetransform', 'animatecolor',
})

_DOCTYPE_RE = re.compile(r'<!\s*(doctype|entity)', re.IGNORECASE)
_DATA_IMAGE_RE = re.compile(r'^data:image/(png|jpeg|gif|webp);base64,', re.IGNORECASE)
_CSS_ESCAPE_RE = re.compile(r'\\(?:([0-9a-fA-F]{1,6})[ \t\r\n\f]?|(.))', re.DOTALL)
_CSS_COMMENT_RE = re.compile(r'/\*.*?(\*/|$)', re.DOTALL)
_CSS_IMPORT_RE = re.compile(r'@import\b[^;{}]*;?', re.IGNORECASE)
#: CSS functions that can load something, or (expression) run script.
_CSS_FUNCTION_RE = re.compile(r'(-webkit-image-set|image-set|url|expression)\s*\(',
                              re.IGNORECASE)
_NCNAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9._-]*$')
_LENGTH_RE = re.compile(r'^\s*([0-9]*\.?[0-9]+)\s*(px)?\s*$')


def _local(name: str) -> str:
    return name.rsplit('}', 1)[-1]


def _namespace(name: str) -> str:
    return name[1:].split('}', 1)[0] if name.startswith('{') else ''


def _squash(value: str) -> str:
    """Lower case, with whitespace and control characters taken out: how a
    browser reads a URL scheme (``java\\tscript:`` is ``javascript:``)."""
    return ''.join(ch for ch in value.lower()
                   if not ch.isspace() and unicodedata.category(ch) != 'Cc')


def _bump(removed: Dict[str, int], key: str, by: int = 1) -> None:
    removed[key] = removed.get(key, 0) + by


def _decode_css_escapes(text: str) -> str:
    def repl(m):
        if m.group(1):
            code = int(m.group(1), 16)
            if code == 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                return '�'
            return chr(code)
        return m.group(2)
    return _CSS_ESCAPE_RE.sub(repl, text)


def _matching_paren(text: str, start: int) -> int:
    """Index just past the ``)`` closing the ``(`` before ``start``, quotes
    respected; the end of the text when it never closes."""
    depth, quote, i = 1, None, start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == '\\':
                i += 1
            elif ch == quote:
                quote = None
        elif ch in '"\'':
            quote = ch
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(text)


def clean_css(text: str, removed: Dict[str, int]) -> str:
    """Take out of CSS what can load or run something.

    Escapes and comments are resolved first, so ``\\75 rl(`` and
    ``ur/**/l(`` cannot hide a ``url(`` from the patterns (#591's lesson).
    ``@import`` goes; ``expression(...)``, ``image-set(...)`` and every
    ``url(...)`` that is not ``url(#...)`` become ``none``.
    """
    if not text:
        return text
    original = text
    text = _decode_css_escapes(text)
    text = _CSS_COMMENT_RE.sub('', text)
    text, imports = _CSS_IMPORT_RE.subn('', text)
    if imports:
        _bump(removed, 'css_import', imports)
    out, pos = [], 0
    for m in _CSS_FUNCTION_RE.finditer(text):
        if m.start() < pos:
            continue
        end = _matching_paren(text, m.end())
        name = m.group(1).lower()
        inner = text[m.end():end - 1].strip().strip('\'"').strip()
        if name == 'url' and inner.startswith('#'):
            continue
        out.append(text[pos:m.start()])
        out.append('none')
        pos = end
        _bump(removed, 'css_expression' if name == 'expression' else 'css_url')
    out.append(text[pos:])
    cleaned = ''.join(out)
    return original if cleaned == original else cleaned


def _has_external_css(value: str) -> bool:
    """Whether an attribute value carries a url()/image-set()/expression()
    that is not a fragment reference."""
    probe: Dict[str, int] = {}
    clean_css(value, probe)
    return bool(probe)


def _clean_attributes(el: ET.Element, removed: Dict[str, int]) -> None:
    local_tag = _local(el.tag).lower()
    for name in list(el.attrib):
        value = el.attrib[name]
        local = _local(name).lower()
        squashed = _squash(value)
        if _namespace(name) == SVG_NS:
            # An attribute qualified with the SVG namespace means nothing to
            # a browser, and written back unprefixed it could duplicate the
            # ordinary attribute of the same name.
            del el.attrib[name]
            _bump(removed, 'foreign_attribute')
            continue
        if local.startswith('on'):
            del el.attrib[name]
            _bump(removed, 'event_handler')
            continue
        if 'javascript:' in squashed or 'vbscript:' in squashed:
            del el.attrib[name]
            _bump(removed, 'script_url')
            continue
        if local == 'href':
            keep = squashed.startswith('#') or (
                local_tag in ('image', 'feimage')
                and _DATA_IMAGE_RE.match(value.strip()) is not None)
            if not keep:
                del el.attrib[name]
                _bump(removed, 'external_href')
            continue
        if local == 'style':
            el.attrib[name] = clean_css(value, removed)
            continue
        if _has_external_css(value):
            del el.attrib[name]
            _bump(removed, 'css_url')


def _is_dangerous_animation(el: ET.Element) -> bool:
    if _local(el.tag).lower() not in _ANIMATION_ELEMENTS:
        return False
    target = (el.get('attributeName') or '').strip().lower()
    target = target.rsplit(':', 1)[-1]
    if target == 'href' or target.startswith('on'):
        return True
    # An animated value can carry a link of its own (values="javascript:..."
    # or a style with url()).
    for key in ('values', 'from', 'to', 'by'):
        value = el.get(key)
        if value and ('javascript:' in _squash(value)
                      or _has_external_css(value)):
            return True
    return False


def _should_drop(el: ET.Element) -> Optional[str]:
    ns = _namespace(el.tag)
    if ns == XHTML_NS:
        return 'xhtml_element'
    if not ns:
        # Under an SVG root a tag with no namespace was put there with
        # xmlns="", so it is not SVG and a browser does not draw it.
        return 'foreign_element'
    if _local(el.tag).lower() in _DROP_ELEMENTS:
        return _local(el.tag).lower()
    if _is_dangerous_animation(el):
        return 'link_animation'
    return None


def _parse_svg(text: str):
    """Root element and the document's prefix bindings, or IntakeError."""
    parser = ET.XMLPullParser(events=('start', 'end', 'start-ns'))
    prefixes = []
    root = None
    depth = 0
    try:
        parser.feed(text)
        parser.close()
        for event, item in parser.read_events():
            if event == 'start-ns':
                prefixes.append(item)
            elif event == 'start':
                if root is None:
                    root = item
                depth += 1
                if depth > SVG_MAX_DEPTH:
                    raise IntakeError(
                        'svg_too_deep',
                        f'The SVG is nested more than {SVG_MAX_DEPTH} '
                        'elements deep.')
            elif event == 'end':
                depth -= 1
    except ET.ParseError as exc:
        raise IntakeError('svg_unparseable',
                          f'The SVG is not well-formed XML ({exc}).') from None
    if root is None:
        raise IntakeError('svg_unparseable', 'The SVG has no root element.')
    return root, prefixes


def _svg_size(root: ET.Element) -> Tuple[Optional[int], Optional[int]]:
    def length(value):
        m = _LENGTH_RE.match(value or '')
        if not m:
            return None
        number = round(float(m.group(1)))
        return number if number > 0 else None
    width, height = length(root.get('width')), length(root.get('height'))
    if width and height:
        return width, height
    box = (root.get('viewBox') or '').replace(',', ' ').split()
    if len(box) == 4:
        try:
            w, h = round(float(box[2])), round(float(box[3]))
        except ValueError:
            return None, None
        if w > 0 and h > 0:
            return w, h
    return None, None


def sanitise_svg(data: bytes):
    """``(clean_bytes, removed, (width, height))`` for an SVG, or IntakeError.

    Refuses a DOCTYPE or ENTITY declaration (no entity expansion is ever
    parsed, without needing defusedxml), text that is not UTF-8, and a root
    that is not ``<svg>`` in the SVG namespace. Comments and processing
    instructions (``xml-stylesheet`` among them) are dropped by the parser.
    The output is UTF-8 with no XML declaration, the SVG namespace as the
    default and every other namespace under the prefix the document gave it.
    """
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise IntakeError(
            'svg_not_utf8',
            'The SVG is not UTF-8 text. ' + SUPPORTED_TYPES_SENTENCE) from None
    if _DOCTYPE_RE.search(text):
        raise IntakeError(
            'svg_doctype',
            'The file has a <!DOCTYPE or <!ENTITY declaration, which WIMI '
            'does not accept in an SVG. An SVG needs neither: remove it and '
            'send the drawing again.')
    root, prefixes = _parse_svg(text)
    if _local(root.tag) != 'svg':
        raise IntakeError(
            'unsupported_type',
            f'This is XML with a <{_local(root.tag)}> root, not an SVG. '
            + SUPPORTED_TYPES_SENTENCE)
    if _namespace(root.tag) != SVG_NS:
        raise IntakeError(
            'svg_no_namespace',
            'The SVG has no SVG namespace. Add '
            f'xmlns="{SVG_NS}" to its <svg> element and send it again.')

    removed: Dict[str, int] = {}
    _clean_attributes(root, removed)
    stack = [root]
    while stack:
        parent = stack.pop()
        for child in list(parent):
            reason = _should_drop(child)
            if reason:
                parent.remove(child)
                _bump(removed, reason)
                continue
            _clean_attributes(child, removed)
            if _local(child.tag) == 'style' and child.text:
                child.text = clean_css(child.text, removed)
            stack.append(child)

    clean = _serialise(root, prefixes).encode('utf-8')
    return clean, removed, _svg_size(root)


# -- serialising -----------------------------------------------------------

def _escape_text(value: str) -> str:
    return value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _escape_attr(value: str) -> str:
    return (_escape_text(value).replace('"', '&quot;')
            .replace('\n', '&#10;').replace('\r', '&#13;').replace('\t', '&#9;'))


def _serialise(root: ET.Element, prefixes) -> str:
    """Write the tree back out keeping the document's own prefixes, so the
    output never carries ``ns0:`` and an editor's metadata (``inkscape:``,
    ``sodipodi:``) still reads as it did. ElementTree's own writer would
    need ``register_namespace``, which is process-wide and would let a
    document re-bind prefixes for everything else that writes XML here.

    Iterative, so nesting cannot exhaust the stack."""
    names: Dict[str, str] = {SVG_NS: '', XLINK_NS: 'xlink', XML_NS: 'xml'}
    taken = set(names.values())
    for prefix, uri in prefixes:
        if (uri in names or not prefix or prefix in taken
                or prefix.lower().startswith('xml')
                or not _NCNAME_RE.match(prefix)):
            continue
        names[uri] = prefix
        taken.add(prefix)
    used: Dict[str, str] = {}
    counter = 0

    def qname(name: str) -> str:
        nonlocal counter
        ns, local = _namespace(name), _local(name)
        if not ns or ns == SVG_NS:
            return local
        if ns not in names:
            while True:
                counter += 1
                if f'n{counter}' not in taken:
                    break
            names[ns] = f'n{counter}'
            taken.add(names[ns])
        if ns != XML_NS:
            used[ns] = names[ns]
        return f'{names[ns]}:{local}'

    events = []  # ('open', el, tag, attrs) / ('close', tag) / ('text', str)
    stack = [('enter', root)]
    while stack:
        kind, item = stack.pop()
        if kind == 'leave':
            el, tag = item
            if el.text or len(el):
                events.append(('text', f'</{tag}>'))
            if el.tail and el is not root:
                events.append(('text', _escape_text(el.tail)))
            continue
        el = item
        tag = qname(el.tag)
        attrs = ''.join(f' {qname(k)}="{_escape_attr(v)}"'
                        for k, v in el.attrib.items())
        events.append(('open', el, tag, attrs))
        if el.text:
            events.append(('text', _escape_text(el.text)))
        stack.append(('leave', (el, tag)))
        for child in reversed(list(el)):
            stack.append(('enter', child))

    declarations = f' xmlns="{SVG_NS}"' + ''.join(
        f' xmlns:{prefix}="{_escape_attr(uri)}"'
        for uri, prefix in sorted(used.items(), key=lambda kv: kv[1]))
    parts = []
    for event in events:
        if event[0] == 'open':
            _, el, tag, attrs = event
            extra = declarations if el is root else ''
            empty = not el.text and len(el) == 0
            parts.append(f'<{tag}{extra}{attrs}' + ('/>' if empty else '>'))
        else:
            parts.append(event[1])
    return ''.join(parts)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

def stored_name(declared_name: str, ext: str) -> str:
    """A basename with control and format characters removed (a right-to-left
    override can disguise an extension), at most MAX_NAME_CHARS, ending in
    the sniffed type's extension whatever the name said."""
    name = (declared_name or '').replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join(ch for ch in name
                   if unicodedata.category(ch) not in ('Cc', 'Cf', 'Cs'))
    name = name.strip().strip('.')
    stem, dot, suffix = name.rpartition('.')
    if dot and stem and 0 < len(suffix) <= 5 and suffix.isalnum():
        name = stem
    name = name.strip().strip('.') or 'image'
    return name[:MAX_NAME_CHARS - len(ext)] + ext


# ---------------------------------------------------------------------------
# A file on this computer (source 3)
# ---------------------------------------------------------------------------

def path_is_within(path: str, root: str) -> bool:
    """True when ``path`` is ``root`` or inside it, symlinks resolved.

    Both sides go through ``os.path.realpath``. Measured (#1028 comment
    13903): comparing the written paths lets a symlink inside the folder
    read a file outside it. Moved here from ``browser_pane`` (#1153), which
    re-exports it.
    """
    real = os.path.realpath(path)
    base = os.path.realpath(root)
    return real == base or real.startswith(base.rstrip(os.sep) + os.sep)


@dataclass(frozen=True)
class DiskPath:
    """A path that passed :func:`check_disk_path`: the resolved file, its
    folder (what "trust this folder" would trust) and its size then."""
    real: str
    folder: str
    size: int
    mime_hint: str  # 'image/svg+xml' or a raster, from the resolved name only, for the cap


def check_disk_path(path: str, app_data_dir) -> DiskPath:
    """The checks a file on this computer passes before anybody is asked.

    Absolute (``~`` expanded) only; resolved with realpath; an existing
    regular file; the RESOLVED name has an image extension (so ``x.png``
    pointing at ``~/.ssh/id_rsa`` is refused); not inside WIMI's own data
    folder (another profile's media); within the size cap. The type is still
    decided by :func:`intake` from the bytes; the extension here only decides
    which cap applies and refuses the obvious non-image early.
    """
    if not isinstance(path, str) or not path.strip():
        raise IntakeError('disk_no_path', 'Give the full path of an image file.')
    expanded = os.path.expanduser(path.strip())
    if not os.path.isabs(expanded):
        raise IntakeError(
            'disk_relative',
            f'"{path}" is not a full path. Give the whole path, starting '
            'from the top of the disk.')
    real = os.path.realpath(expanded)
    try:
        info = os.stat(real)
    except OSError:
        raise IntakeError('disk_missing', f'There is no file at "{path}".') from None
    if not stat.S_ISREG(info.st_mode):
        raise IntakeError('disk_not_a_file', f'"{path}" is not a file.')
    ext = os.path.splitext(real)[1].lower()
    if ext not in IMAGE_EXTENSIONS:
        raise IntakeError(
            'disk_not_an_image_name',
            f'"{path}" is not an image file by its name. '
            + SUPPORTED_TYPES_SENTENCE)
    if app_data_dir is not None and path_is_within(real, os.fspath(app_data_dir)):
        raise IntakeError(
            'disk_inside_app_data',
            'That file is inside WIMI\'s own data folder; an image already '
            'in WIMI is attached from WIMI, not read from disk.')
    mime_hint = 'image/svg+xml' if ext == '.svg' else 'image/png'
    cap = size_cap(mime_hint, 'disk')
    if info.st_size > cap:
        raise _too_large(info.st_size, cap)
    return DiskPath(real=real, folder=os.path.dirname(real),
                    size=info.st_size, mime_hint=mime_hint)


def read_disk_image(checked: DiskPath) -> bytes:
    """Read a file that passed :func:`check_disk_path` (and, in Wave 4, the
    student's Allow). Refuses if the path now resolves elsewhere, and reads
    at most the cap plus one byte, so a file that grew is refused rather
    than read whole."""
    if os.path.realpath(checked.real) != checked.real:
        raise IntakeError('disk_changed',
                          'The file moved or changed since it was checked.')
    cap = size_cap(checked.mime_hint, 'disk')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
    fd = os.open(checked.real, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise IntakeError('disk_not_a_file', 'That is not a file any more.')
        if info.st_size > cap:
            raise _too_large(info.st_size, cap)
        with os.fdopen(fd, 'rb') as handle:
            fd = None
            data = handle.read(cap + 1)
    finally:
        if fd is not None:
            os.close(fd)
    if len(data) > cap:
        raise _too_large(len(data), cap)
    return data
