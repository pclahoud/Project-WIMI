"""#1153 Wave 0: the intake every assistant or MCP image goes through.

Plan: ``docs/planning/ASSISTANT_IMAGES_PLAN.md``, *Design* section 1 and
*Wave 0*. Each security rule here was checked by breaking it in the module
and watching its test go red (the PR records which test caught which
mutant): the type from the bytes and not the name, the caps, the pixel
check, and each SVG sanitiser step.
"""
from __future__ import annotations

import io
import os
import struct
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

import pytest
from PIL import Image

from app import image_intake as ii
from app.image_intake import IntakeError, intake

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
SVG_NS = ii.SVG_NS


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def raster(fmt: str, size=(20, 10), mode='RGB') -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, (10, 200, 30) if mode == 'RGB' else 0).save(buf, fmt)
    return buf.getvalue()


def png_chunk(kind: bytes, body: bytes) -> bytes:
    return (struct.pack('>I', len(body)) + kind + body
            + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff))


def png_with_header(width: int, height: int) -> bytes:
    """A small real PNG whose IHDR claims another size (valid CRC), the
    shape of a decompression bomb's header."""
    data = bytearray(raster('PNG', (4, 4)))
    ihdr_body = struct.pack('>II', width, height) + bytes(data[24:29])
    data[8:33] = png_chunk(b'IHDR', ihdr_body)
    return bytes(data)


def png_of_exact_size(total: int) -> bytes:
    """A valid PNG of exactly ``total`` bytes, padded with an ancillary
    chunk (lower-case first letter: decoders skip it)."""
    base = raster('PNG', (4, 4))
    iend = base.rindex(b'IEND') - 4
    pad = total - len(base) - 12
    assert pad >= 0
    out = base[:iend] + png_chunk(b'wiMi', b'\0' * pad) + base[iend:]
    assert len(out) == total
    return out


def refused(data, code, *, source='client', name='x'):
    with pytest.raises(IntakeError) as exc:
        intake(data, source_kind=source, declared_name=name)
    assert exc.value.code == code, (exc.value.code, exc.value.message)
    return exc.value


def svg(body: str, extra_ns: str = '', attrs: str = '') -> bytes:
    return (f'<svg xmlns="{SVG_NS}" xmlns:xlink="http://www.w3.org/1999/xlink"'
            f'{extra_ns} width="40" height="30"{attrs}>{body}</svg>').encode()


def clean(data: bytes):
    got = intake(data, source_kind='client', declared_name='d.svg')
    assert got.mime_type == 'image/svg+xml'
    text = got.data.decode('utf-8')
    root = ET.fromstring(text)  # the output is well-formed
    assert root.tag == f'{{{SVG_NS}}}svg'
    return text, root, got


def all_attr_values(root):
    for el in root.iter():
        for k, v in el.attrib.items():
            yield el, k, v


# ---------------------------------------------------------------------------
# the type comes from the bytes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('fmt,mime,ext', [
    ('PNG', 'image/png', '.png'),
    ('JPEG', 'image/jpeg', '.jpg'),
    ('GIF', 'image/gif', '.gif'),
    ('WEBP', 'image/webp', '.webp'),
    ('BMP', 'image/bmp', '.bmp'),
])
def test_the_magic_byte_table(fmt, mime, ext):
    data = raster(fmt)
    assert ii.sniff_type(data) == mime
    # The name says something else every time; it decides nothing.
    got = intake(data, source_kind='page', declared_name='picture.svg')
    assert (got.mime_type, got.ext, got.width, got.height) == (mime, ext, 20, 10)
    assert got.name == 'picture' + ext
    assert got.data == data  # stored as received, never re-encoded
    assert got.removed == {}


def test_jpeg_named_png_is_stored_as_jpeg():
    got = intake(raster('JPEG'), source_kind='disk', declared_name='scan.png')
    assert got.mime_type == 'image/jpeg'
    assert got.name == 'scan.jpg'


@pytest.mark.parametrize('page', [
    b'<!DOCTYPE html><html><body><script>alert(1)</script></body></html>',
    b'<html><body><img src=x onerror=alert(1)></body></html>',
])
def test_html_named_png_is_refused(page):
    with pytest.raises(IntakeError) as exc:
        intake(page, source_kind='client', declared_name='question.png')
    assert exc.value.code in ('svg_doctype', 'unsupported_type', 'svg_unparseable')


def test_bytes_that_are_no_image_are_refused_naming_the_types():
    for data in (b'%PDF-1.7\n...', b'PK\x03\x04zipzip', b'\x00\x01\x02',
                 b'hello, world'):
        err = refused(data, 'unsupported_type', name='a.png')
        assert 'PNG, JPEG, GIF, WebP, BMP and SVG' in err.message


def test_the_types_match_the_media_manager():
    from app.media_manager import SUPPORTED_MIME_TYPES
    assert ii.ASSISTANT_IMAGE_TYPES == SUPPORTED_MIME_TYPES


def test_unknown_source_is_refused():
    refused(raster('PNG'), 'bad_source', source='somewhere')


# ---------------------------------------------------------------------------
# a raster must decode
# ---------------------------------------------------------------------------

def test_a_truncated_png_is_refused():
    data = raster('PNG', (64, 64))
    refused(data[: len(data) // 2], 'undecodable')


def test_a_png_with_a_bad_crc_is_refused():
    data = bytearray(raster('PNG', (64, 64)))
    idat = data.index(b'IDAT')
    data[idat + 6] ^= 0xFF
    refused(bytes(data), 'undecodable')


def test_bm_followed_by_garbage_is_refused():
    refused(b'BM' + os.urandom(200), 'undecodable')


def test_a_truncated_jpeg_is_refused():
    data = raster('JPEG', (200, 200))
    refused(data[:300], 'undecodable')


def test_a_header_over_the_pixel_cap_is_refused_before_decoding():
    # 8,000 x 8,000 = 64 M pixels: over the cap, under Pillow's own limit,
    # so only intake's check can refuse it as too many pixels.
    refused(png_with_header(8000, 8000), 'too_many_pixels', source='page')


def test_a_decompression_bomb_is_refused():
    # 30,000 x 30,000 = 900 M pixels: Pillow's own bomb error, mapped.
    refused(png_with_header(30000, 30000), 'too_many_pixels', source='page')


def test_the_pixel_cap_itself_is_accepted():
    data = raster('PNG', (10000, 5000), mode='1')  # exactly 50 M pixels
    assert len(data) < ii.RASTER_MAX_BYTES
    got = intake(data, source_kind='page')
    assert (got.width, got.height) == (10000, 5000)
    refused(png_with_header(10000, 5001), 'too_many_pixels', source='page')


def test_intake_leaves_pillows_global_limit_alone():
    before = Image.MAX_IMAGE_PIXELS
    intake(raster('PNG'), source_kind='page')
    with pytest.raises(IntakeError):
        intake(png_with_header(8000, 8000), source_kind='page')
    assert Image.MAX_IMAGE_PIXELS == before


# ---------------------------------------------------------------------------
# size caps, at the cap and one byte over
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('source,cap', [
    ('page', ii.RASTER_MAX_BYTES),
    ('disk', ii.RASTER_MAX_BYTES),
    ('client', ii.CLIENT_MAX_BYTES),
])
def test_raster_caps(source, cap):
    assert intake(png_of_exact_size(cap), source_kind=source).mime_type == 'image/png'
    refused(png_of_exact_size(cap + 1), 'too_large', source=source)


def test_the_caps_are_the_plans():
    assert ii.RASTER_MAX_BYTES == 10 * 1024 * 1024
    assert ii.SVG_MAX_BYTES == 1024 * 1024
    assert ii.CLIENT_MAX_BYTES == 5 * 1024 * 1024
    assert ii.CLIENT_MAX_BASE64_CHARS == 7_000_000
    assert ii.MAX_PIXELS == 50_000_000


def _svg_of_exact_size(total: int) -> bytes:
    head = f'<svg xmlns="{SVG_NS}"><!--'.encode()
    tail = b'--></svg>'
    return head + b'x' * (total - len(head) - len(tail)) + tail


@pytest.mark.parametrize('source', ['page', 'client', 'disk'])
def test_svg_cap(source):
    assert intake(_svg_of_exact_size(ii.SVG_MAX_BYTES),
                  source_kind=source).mime_type == 'image/svg+xml'
    refused(_svg_of_exact_size(ii.SVG_MAX_BYTES + 1), 'too_large', source=source)


def test_base64_length_is_refused_before_decoding():
    at_cap = 'A' * ii.CLIENT_MAX_BASE64_CHARS
    assert len(ii.decode_client_base64(at_cap)) == ii.CLIENT_MAX_BASE64_CHARS * 3 // 4
    with pytest.raises(IntakeError) as exc:
        ii.decode_client_base64('A' * (ii.CLIENT_MAX_BASE64_CHARS + 1))
    assert exc.value.code == 'base64_too_long'


def test_base64_accepts_a_data_url_and_line_breaks_but_ignores_its_type():
    import base64
    data = raster('PNG')
    text = 'data:image/jpeg;base64,' + base64.b64encode(data).decode()
    wrapped = '\n'.join(text[i:i + 60] for i in range(0, len(text), 60))
    got = ii.decode_client_base64(wrapped)
    assert got == data
    assert intake(got, source_kind='client').mime_type == 'image/png'


@pytest.mark.parametrize('text', ['not base64!!', 'data:image/png,abc', 'QUJ'])
def test_bad_base64_is_refused(text):
    with pytest.raises(IntakeError) as exc:
        ii.decode_client_base64(text)
    assert exc.value.code == 'base64_invalid'


# ---------------------------------------------------------------------------
# SVG: refused outright
# ---------------------------------------------------------------------------

BILLION_LAUGHS = b'''<?xml version="1.0"?>
<!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]>
<svg xmlns="http://www.w3.org/2000/svg"><text>&b;</text></svg>'''


@pytest.mark.parametrize('data', [
    BILLION_LAUGHS,
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
    b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
    b'<svg xmlns="http://www.w3.org/2000/svg"/>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><!ENTITY x "y"></svg>',
    b'<!doctype svg><svg xmlns="http://www.w3.org/2000/svg"/>',
])
def test_doctype_and_entity_are_refused(data):
    refused(data, 'svg_doctype')


def test_an_svg_without_the_namespace_is_refused_with_the_fix():
    err = refused(b'<svg width="10" height="10"><rect/></svg>', 'svg_no_namespace')
    assert 'xmlns="http://www.w3.org/2000/svg"' in err.message


def test_xml_that_is_not_svg_is_refused():
    refused(b'<?xml version="1.0"?><note><to>x</to></note>', 'unsupported_type')


def test_broken_xml_is_refused():
    refused(b'<svg xmlns="http://www.w3.org/2000/svg"><g></svg>', 'svg_unparseable')


def test_svg_that_is_not_utf8_is_refused():
    data = f'<svg xmlns="{SVG_NS}"><text>caf\u00e9</text></svg>'.encode('latin-1')
    refused(data, 'svg_not_utf8')


def test_svg_nested_too_deep_is_refused():
    depth = ii.SVG_MAX_DEPTH + 5
    data = (f'<svg xmlns="{SVG_NS}">' + '<g>' * depth + '</g>' * depth
            + '</svg>').encode()
    refused(data, 'svg_too_deep')


# ---------------------------------------------------------------------------
# SVG: the sanitiser corpus
# ---------------------------------------------------------------------------

def test_script_elements_are_removed():
    text, root, got = clean(svg(
        '<script>alert(1)</script>'
        '<script xlink:href="http://e.example/x.js"/>'
        '<g><script type="application/ecmascript"><![CDATA[alert(2)]]></script></g>'
        '<rect width="5" height="5"/>'))
    assert 'script' not in text.lower()
    assert 'alert' not in text
    assert got.removed['script'] == 3
    assert root.find(f'{{{SVG_NS}}}rect') is not None


def test_event_handlers_are_removed_in_any_case_and_namespace():
    text, root, got = clean(svg(
        '<rect width="5" height="5" onclick="alert(1)" ONMOUSEOVER="alert(2)"/>'
        '<g xmlns:ev="http://www.w3.org/2001/xml-events" ev:onfocusin="x()"/>',
        attrs=' onload="alert(0)"'))
    for _, name, _ in all_attr_values(root):
        assert not ii._local(name).lower().startswith('on'), name
    assert 'alert' not in text
    assert got.removed['event_handler'] == 4


@pytest.mark.parametrize('href', [
    'javascript:alert(1)',
    'JavaScript:alert(1)',
    ' java\tscript:alert(1)',
    '&#106;avascript:alert(1)',
    'jav&#x0A;ascript:alert(1)',
])
def test_javascript_hrefs_are_removed(href):
    text, root, _ = clean(svg(f'<a xlink:href="{href}"><text>x</text></a>'
                              f'<a href="{href}"><text>y</text></a>'))
    for _, _, value in all_attr_values(root):
        assert 'script' not in ii._squash(value)
    assert 'alert' not in text


def test_external_use_and_links_are_removed_and_fragments_kept():
    text, root, got = clean(svg(
        '<defs><circle id="c" r="3"/></defs>'
        '<use href="http://e.example/sprite.svg#icon"/>'
        '<use xlink:href="//e.example/sprite.svg#icon"/>'
        '<use xlink:href="file:///etc/passwd#x"/>'
        '<use xlink:href="#c"/>'
        '<a href="https://e.example/"><text>link</text></a>'))
    hrefs = [v for _, k, v in all_attr_values(root) if ii._local(k) == 'href']
    assert hrefs == ['#c']
    assert 'e.example' not in text and 'passwd' not in text
    assert got.removed['external_href'] == 4


def test_image_keeps_only_a_raster_data_url():
    text, root, _ = clean(svg(
        '<image href="data:image/png;base64,iVBORw0KGgo="/>'
        '<image xlink:href="data:image/svg+xml;base64,PHN2Zz4="/>'
        '<image href="http://e.example/x.png"/>'
        '<filter id="f"><feImage href="data:image/webp;base64,UklGRg=="/></filter>'
        '<rect href="data:image/png;base64,iVBORw0KGgo="/>'))
    hrefs = sorted(v for _, k, v in all_attr_values(root) if ii._local(k) == 'href')
    assert hrefs == ['data:image/png;base64,iVBORw0KGgo=',
                     'data:image/webp;base64,UklGRg==']
    assert 'svg+xml' not in text and 'e.example' not in text


def test_foreign_object_and_xhtml_are_removed():
    text, root, got = clean(svg(
        '<foreignObject width="10" height="10">'
        '<div xmlns="http://www.w3.org/1999/xhtml"><img src="x" onerror="a()"/></div>'
        '</foreignObject>'
        '<iframe xmlns="http://www.w3.org/1999/xhtml" src="http://e.example/"/>'
        '<h:script xmlns:h="http://www.w3.org/1999/xhtml">a()</h:script>'
        '<embed src="http://e.example/x"/><object data="http://e.example/x"/>'
        '<audio src="x"/><video src="x"/>'
        '<handler type="application/ecmascript">a()</handler>'
        '<listener xmlns="http://www.w3.org/2001/xml-events" event="click"/>'))
    assert 'xhtml' not in text
    for word in ('foreignObject', 'iframe', 'embed', 'object', 'audio', 'video',
                 'handler', 'listener', 'a()', 'e.example'):
        assert word not in text, word
    assert got.removed['foreignobject'] == 1
    assert got.removed['xhtml_element'] == 2


@pytest.mark.parametrize('animation', [
    '<set attributeName="href" to="javascript:alert(1)"/>',
    '<set attributeName="xlink:href" to="http://e.example/"/>',
    '<animate attributeName=" HREF " values="#a;#b"/>',
    '<animate attributeName="onclick" values="alert(1)"/>',
    '<animateTransform attributeName="onbegin" to="x"/>',
    '<animate attributeName="fill" values="url(http://e.example/#p);red"/>',
    '<set attributeName="class" to="javascript:alert(1)"/>',
])
def test_link_and_handler_animations_are_removed(animation):
    text, root, got = clean(svg(f'<a><rect width="1" height="1">{animation}</rect></a>'))
    assert got.removed.get('link_animation') == 1
    tags = {ii._local(el.tag) for el in root.iter()}
    assert not tags & {'set', 'animate', 'animateTransform'}


@pytest.mark.parametrize('attr', ['data-go', 'class', 'xlink:title', 'id'])
def test_a_javascript_value_in_any_attribute_is_removed(attr):
    text, root, got = clean(svg(
        f'<rect width="1" height="1" {attr}="java&#9;script:alert(1)"/>'))
    assert 'alert' not in text
    assert got.removed == {'script_url': 1}


def test_an_ordinary_animation_survives():
    text, root, got = clean(svg(
        '<rect width="1" height="1"><animate attributeName="opacity" '
        'values="0;1" dur="1s"/></rect>'))
    assert root.find(f'.//{{{SVG_NS}}}animate') is not None
    assert got.removed == {}


@pytest.mark.parametrize('css', [
    '@import url(http://e.example/a.css);',
    '@import "http://e.example/a.css";',
    '@IMPORT url("//e.example/a.css") screen;',
    '.a { background: url(http://e.example/x.png) }',
    '.a { background: url( "http://e.example/x.png" ) }',
    '.a { background: URL(//e.example/x.png) }',
    '.a { background: \\75 rl(http://e.example/x.png) }',
    '.a { background: u\\72 l(http://e.example/x.png) }',
    '.a { background: ur/**/l(http://e.example/x.png) }',
    '.a { width: expression(alert(1)) }',
    '.a { background: image-set("http://e.example/x.png" 1x) }',
    '@font-face { font-family: f; src: url(http://e.example/f.woff) }',
])
def test_style_elements_lose_imports_and_external_urls(css):
    text, root, got = clean(svg(f'<style>{css}</style><rect class="a"/>'))
    style = root.find(f'{{{SVG_NS}}}style').text or ''
    assert 'e.example' not in style
    assert 'expression' not in style.lower()
    assert '@import' not in style.lower()
    assert got.removed


def test_style_attributes_are_cleaned_and_fragment_urls_kept():
    text, root, got = clean(svg(
        '<defs><linearGradient id="g"/></defs>'
        '<rect style="fill:url(#g);stroke:url(http://e.example/#s);'
        'filter:url( \'#g\' )"/>'))
    style = root.find(f'{{{SVG_NS}}}rect').get('style')
    assert 'url(#g)' in style and "url( '#g' )" in style
    assert 'e.example' not in style
    assert got.removed == {'css_url': 1}


def test_presentation_attributes_with_external_urls_are_removed():
    text, root, got = clean(svg(
        '<defs><clipPath id="p"/></defs>'
        '<rect fill="url(http://e.example/#g)" clip-path="url(#p)" '
        'mask="url(\'//e.example/m.svg#m\')" filter="u\\72 l(http://e.example/)"/>'))
    rect = root.find(f'{{{SVG_NS}}}rect')
    assert rect.get('clip-path') == 'url(#p)'
    assert rect.get('fill') is None and rect.get('mask') is None
    assert 'e.example' not in text


def test_comments_and_processing_instructions_go():
    text, _, _ = clean(
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<?xml-stylesheet type="text/css" href="http://e.example/a.css"?>'
        b'<!-- secret note -->'
        + svg('<!-- inner --><rect width="1" height="1"/>'))
    assert 'xml-stylesheet' not in text and 'secret' not in text
    assert 'inner' not in text and 'e.example' not in text


def test_no_ns0_and_editor_metadata_survives():
    inkscape = (
        ' xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"'
        ' xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"'
        ' xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
        ' xmlns:cc="http://creativecommons.org/ns#"')
    text, root, got = clean(svg(
        '<sodipodi:namedview id="nv" inkscape:zoom="1.2" pagecolor="#ffffff"/>'
        '<metadata><rdf:RDF><cc:Work rdf:about=""><dc:format>image/svg+xml'
        '</dc:format></cc:Work></rdf:RDF></metadata>'
        '<g inkscape:label="Layer 1" inkscape:groupmode="layer" id="layer1">'
        '<path d="M 0,0 L 10,10" style="fill:none;stroke:#000000"/></g>',
        extra_ns=inkscape))
    assert 'ns0' not in text and 'ns1' not in text
    assert 'inkscape:label="Layer 1"' in text
    assert 'sodipodi:namedview' in text
    layer = root.find(f'{{{SVG_NS}}}g')
    assert layer.get('{http://www.inkscape.org/namespaces/inkscape}label') == 'Layer 1'
    assert got.removed == {}
    assert text.startswith(f'<svg xmlns="{SVG_NS}"')


MATPLOTLIB_STYLE = f'''<?xml version="1.0" encoding="utf-8" standalone="no"?>
<svg xmlns:xlink="http://www.w3.org/1999/xlink" width="460.8pt" height="345.6pt"
 viewBox="0 0 460.8 345.6" xmlns="{SVG_NS}" version="1.1">
 <metadata>
  <rdf:RDF xmlns:dc="http://purl.org/dc/elements/1.1/"
   xmlns:cc="http://creativecommons.org/ns#"
   xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
   <cc:Work><dc:type rdf:resource="http://purl.org/dc/dcmitype/StillImage"/>
   <dc:creator><cc:Agent><dc:title>Matplotlib v3.9.0, https://matplotlib.org/</dc:title>
   </cc:Agent></dc:creator></cc:Work></rdf:RDF>
 </metadata>
 <defs>
  <style type="text/css">*{{stroke-linejoin: round; stroke-linecap: butt}}</style>
 </defs>
 <g id="figure_1">
  <g id="axes_1">
   <path d="M 57.6 307.584 L 414.72 307.584 L 414.72 41.472 L 57.6 41.472 z"
    style="fill: #ffffff"/>
   <g id="line2d_1">
    <defs><path id="m0" d="M 0 0 L 0 3.5" style="stroke: #000000; stroke-width: 0.8"/></defs>
    <g><use xlink:href="#m0" x="73.832727" y="307.584" style="stroke: #000000"/></g>
   </g>
   <g clip-path="url(#p1)"><path d="M 73 295 L 398 53" style="fill: none; stroke: #1f77b4"/></g>
  </g>
 </g>
 <defs><clipPath id="p1"><rect x="57.6" y="41.472" width="357.12" height="266.112"/></clipPath></defs>
</svg>
'''


def test_a_matplotlib_figure_keeps_its_drawing():
    text, root, got = clean(MATPLOTLIB_STYLE.encode())
    # The only external-looking URLs are rdf:resource metadata and a title;
    # rdf:resource is not href, so the drawing is untouched.
    assert got.removed == {}
    assert root.find(f'.//{{{SVG_NS}}}use').get(
        '{http://www.w3.org/1999/xlink}href') == '#m0'
    assert 'clip-path="url(#p1)"' in text
    assert 'stroke-linejoin: round' in text
    assert (got.width, got.height) == (461, 346)


MODEL_SVG = f'''<svg xmlns="{SVG_NS}" viewBox="0 0 200 120">
  <title>Starling forces across a capillary</title>
  <defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="5" refY="3"
    orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#333"/></marker></defs>
  <rect x="10" y="40" width="180" height="40" rx="8" fill="#fde2e2" stroke="#c33"/>
  <line x1="40" y1="20" x2="40" y2="38" stroke="#333" marker-end="url(#arrow)"/>
  <text x="100" y="65" font-family="sans-serif" font-size="12" text-anchor="middle">
    P<tspan baseline-shift="sub" font-size="8">c</tspan> &gt; &#960;<tspan
    baseline-shift="sub" font-size="8">c</tspan> &amp; filtration</text>
</svg>'''


def test_a_hand_written_model_svg_is_unchanged_in_substance():
    text, root, got = clean(MODEL_SVG.encode())
    assert got.removed == {}
    assert 'marker-end="url(#arrow)"' in text
    assert '&gt;' in text and '\u03c0' in text and '&amp; filtration' in text
    assert (got.width, got.height) == (200, 120)
    # The tree that comes out is the tree that went in.
    before = ET.fromstring(MODEL_SVG)
    assert [e.tag for e in before.iter()] == [e.tag for e in root.iter()]
    assert [dict(e.attrib) for e in before.iter()] == [dict(e.attrib) for e in root.iter()]


def test_the_output_is_stable_when_cleaned_again():
    text, _, _ = clean(svg('<script>x</script><rect onclick="a()" width="1"/>'))
    again, _, got = clean(text.encode())
    assert again == text and got.removed == {}


def test_hostile_text_is_escaped_in_the_output():
    text, root, _ = clean(svg('<text>&lt;script&gt;alert(1)&lt;/script&gt;</text>'
                              '<rect id="a&quot; onload=&quot;x()"/>'))
    assert '<script>' not in text
    assert root.find(f'{{{SVG_NS}}}rect').get('id') == 'a" onload="x()'
    assert root.find(f'{{{SVG_NS}}}text').text == '<script>alert(1)</script>'


def test_a_bom_is_accepted():
    data = b'\xef\xbb\xbf' + svg('<rect width="1" height="1"/>')
    assert intake(data, source_kind='client').mime_type == 'image/svg+xml'


# ---------------------------------------------------------------------------
# the stored name
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('declared,ext,expected', [
    ('photo.png', '.jpg', 'photo.jpg'),
    ('../../etc/passwd', '.png', 'passwd.png'),
    ('C:\\Users\\x\\scan.JPG', '.jpg', 'scan.jpg'),
    ('evil\u202egnp.exe', '.png', 'evilgnp.png'),
    ('bell\x07\x00name.gif', '.gif', 'bellname.gif'),
    ('', '.svg', 'image.svg'),
    ('.png', '.png', 'png.png'),
    ('...', '.gif', 'image.gif'),
    ('chart.v2', '.svg', 'chart.svg'),
    ('notes for exam', '.webp', 'notes for exam.webp'),
])
def test_stored_name(declared, ext, expected):
    assert ii.stored_name(declared, ext) == expected


def test_stored_name_is_at_most_255_characters():
    name = ii.stored_name('x' * 1000 + '.png', '.jpg')
    assert len(name) == 255 and name.endswith('.jpg')


# ---------------------------------------------------------------------------
# a file on this computer
# ---------------------------------------------------------------------------

@pytest.fixture
def disk(tmp_path):
    app_data = tmp_path / 'app_data'
    (app_data / 'media' / 'user_1_ann').mkdir(parents=True)
    pics = tmp_path / 'pics'
    pics.mkdir()
    (pics / 'ok.png').write_bytes(raster('PNG'))
    secret = tmp_path / 'secret'
    secret.mkdir()
    (secret / 'id_rsa').write_text('-----BEGIN KEY-----\n')
    (secret / 'outside.png').write_bytes(raster('PNG'))
    return tmp_path, app_data, pics, secret


def _disk_refused(path, app_data, code):
    with pytest.raises(IntakeError) as exc:
        ii.check_disk_path(str(path), app_data)
    assert exc.value.code == code, (exc.value.code, exc.value.message)


def test_a_plain_image_file_passes(disk):
    _, app_data, pics, _ = disk
    got = ii.check_disk_path(str(pics / 'ok.png'), app_data)
    assert got.real == os.path.realpath(pics / 'ok.png')
    assert got.folder == os.path.realpath(pics)
    assert ii.read_disk_image(got) == (pics / 'ok.png').read_bytes()


def test_a_relative_path_is_refused(disk, monkeypatch):
    _, app_data, pics, _ = disk
    monkeypatch.chdir(pics)
    _disk_refused('ok.png', app_data, 'disk_relative')
    _disk_refused('./ok.png', app_data, 'disk_relative')


def test_tilde_is_expanded(disk, monkeypatch):
    root, app_data, pics, _ = disk
    monkeypatch.setenv('HOME', str(root))
    monkeypatch.setenv('USERPROFILE', str(root))
    got = ii.check_disk_path('~/pics/ok.png', app_data)
    assert got.real == os.path.realpath(pics / 'ok.png')


def _symlink(link, target):
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f'cannot make a symlink here: {exc}')


def test_a_png_named_link_to_a_non_image_is_refused(disk):
    _, app_data, pics, secret = disk
    _symlink(pics / 'x.png', secret / 'id_rsa')
    _disk_refused(pics / 'x.png', app_data, 'disk_not_an_image_name')


def test_a_link_out_of_a_folder_resolves_to_the_outside(disk):
    _, app_data, pics, secret = disk
    _symlink(pics / 'inside.png', secret / 'outside.png')
    got = ii.check_disk_path(str(pics / 'inside.png'), app_data)
    # What a trust check sees is the real file: not inside pics.
    assert got.real == os.path.realpath(secret / 'outside.png')
    assert got.folder == os.path.realpath(secret)
    assert not ii.path_is_within(got.real, str(pics))


def test_a_path_in_wimis_own_data_is_refused(disk):
    _, app_data, pics, _ = disk
    media = app_data / 'media' / 'user_1_ann' / 'a.png'
    media.write_bytes(raster('PNG'))
    _disk_refused(media, app_data, 'disk_inside_app_data')
    # ... also when reached through a link from somewhere else.
    _symlink(pics / 'other.png', media)
    _disk_refused(pics / 'other.png', app_data, 'disk_inside_app_data')


def test_a_directory_is_refused(disk):
    _, app_data, pics, _ = disk
    (pics / 'folder.png').mkdir()
    _disk_refused(pics / 'folder.png', app_data, 'disk_not_a_file')


def test_a_missing_file_is_refused(disk):
    _, app_data, pics, _ = disk
    _disk_refused(pics / 'nope.png', app_data, 'disk_missing')


def test_a_non_image_name_is_refused(disk):
    _, app_data, _, secret = disk
    _disk_refused(secret / 'id_rsa', app_data, 'disk_not_an_image_name')


def test_the_size_cap_is_checked_from_stat(disk):
    _, app_data, pics, _ = disk
    big = pics / 'big.png'
    with open(big, 'wb') as f:
        f.truncate(ii.RASTER_MAX_BYTES + 1)
    _disk_refused(big, app_data, 'too_large')
    svg_file = pics / 'big.svg'
    with open(svg_file, 'wb') as f:
        f.truncate(ii.SVG_MAX_BYTES + 1)
    _disk_refused(svg_file, app_data, 'too_large')


def test_a_file_that_moved_after_the_check_is_refused(disk):
    _, app_data, pics, secret = disk
    link = pics / 'moving.png'
    _symlink(link, pics / 'ok.png')
    checked = ii.check_disk_path(str(link), app_data)
    # Same real path still reads; point the checked real path elsewhere.
    (pics / 'ok.png').unlink()
    _symlink(pics / 'ok.png', secret / 'outside.png')
    with pytest.raises(IntakeError) as exc:
        ii.read_disk_image(checked)
    assert exc.value.code == 'disk_changed'


def test_a_file_that_grew_after_the_check_is_refused(disk):
    _, app_data, pics, _ = disk
    path = pics / 'grow.png'
    path.write_bytes(raster('PNG'))
    checked = ii.check_disk_path(str(path), app_data)
    with open(path, 'ab') as f:
        f.truncate(ii.RASTER_MAX_BYTES + 1)
    with pytest.raises(IntakeError) as exc:
        ii.read_disk_image(checked)
    assert exc.value.code == 'too_large'


def test_a_file_that_grew_is_refused_before_it_is_read(disk, monkeypatch):
    """fstat's size is checked before any byte is read."""
    _, app_data, pics, _ = disk
    path = pics / 'grow2.png'
    path.write_bytes(raster('PNG'))
    checked = ii.check_disk_path(str(path), app_data)
    with open(path, 'ab') as f:
        f.truncate(ii.RASTER_MAX_BYTES + 1)

    def no_read(*a, **k):
        raise AssertionError('the file was opened for reading')
    monkeypatch.setattr(ii.os, 'fdopen', no_read)
    with pytest.raises(IntakeError) as exc:
        ii.read_disk_image(checked)
    assert exc.value.code == 'too_large'


def test_a_file_growing_during_the_read_is_cut_at_the_cap(disk, monkeypatch):
    """If the size fstat reports is already stale, at most cap + 1 bytes are
    read and the file is still refused."""
    _, app_data, pics, _ = disk
    path = pics / 'grow3.png'
    path.write_bytes(raster('PNG'))
    checked = ii.check_disk_path(str(path), app_data)
    with open(path, 'ab') as f:
        f.truncate(ii.RASTER_MAX_BYTES + 100)
    real_fstat = os.fstat

    def stale_fstat(fd):
        st = real_fstat(fd)
        return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink,
                               st.st_uid, st.st_gid, 10, int(st.st_atime),
                               int(st.st_mtime), int(st.st_ctime)))
    monkeypatch.setattr(ii.os, 'fstat', stale_fstat)
    with pytest.raises(IntakeError) as exc:
        ii.read_disk_image(checked)
    assert exc.value.code == 'too_large'


def test_path_is_within_moved_and_browser_pane_re_exports_it(tmp_path):
    root = tmp_path / 'site'
    root.mkdir()
    assert ii.path_is_within(str(root / 'a'), str(root))
    assert ii.path_is_within(str(root), str(root))
    assert not ii.path_is_within(str(tmp_path / 'site-other'), str(root))
    from app import browser_pane
    assert browser_pane.path_is_within is ii.path_is_within


# ---------------------------------------------------------------------------
# no Qt
# ---------------------------------------------------------------------------

def test_the_module_imports_without_pyqt6():
    script = textwrap.dedent(f'''
        import sys
        sys.path.insert(0, {str(REPO / 'src')!r})

        class Block:
            def find_spec(self, name, path=None, target=None):
                if name == 'PyQt6' or name.startswith('PyQt6.'):
                    raise ImportError('PyQt6 is blocked in this test')
                return None
        sys.meta_path.insert(0, Block())
        import app.image_intake as ii
        got = ii.intake(b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                        source_kind='client')
        assert got.mime_type == 'image/svg+xml'
        assert not [m for m in sys.modules if m.startswith('PyQt6')]
        print('ok')
    ''')
    done = subprocess.run([sys.executable, '-c', script], capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'ok'
