"""The assistant reads the question bank page's code (#1106).

Owner, 2026-11-23: *"i want it to be able to read the code."* Then: live
HTML plus scripts (the DOM as it is now, inline ``<script>`` and ``<style>``
included), read by part and then by page, each read a line in the chat.

The real-Qt half runs the actual ``BrowserPaneController``, ``ScreenDriver``
and the panel's own MCP server in a child process
(``_bank_page_code_child.py``, the shape of ``_bank_page_read_child.py``).
The switch-off run is the negative control: same page, same server, and
nothing reaches the window.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.assistant.actions import ACTION_TOOLS, finished_action, playful_words
from app.assistant.conversation import Conversation, bank_read_notice
from app.assistant.loop import summarise_tool_result
from mcp_tools import bank_page
from mcp_tools._paging import MAX_REPLY_BYTES, dump

_CHILD = Path(__file__).parent / '_bank_page_code_child.py'


def _env() -> dict:
    env = dict(os.environ)
    env['PYTHONUNBUFFERED'] = '1'
    if (sys.platform.startswith('linux') and 'QT_QPA_PLATFORM' not in env
            and not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY'))):
        env['QT_QPA_PLATFORM'] = 'offscreen'
    if env.get('QT_QPA_PLATFORM') == 'offscreen':
        flags = env.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
        if '--disable-gpu' not in flags:
            env['QTWEBENGINE_CHROMIUM_FLAGS'] = f'{flags} --disable-gpu'.strip()
    return env


_RUNS: dict = {}


def _run(mode: str) -> dict:
    if mode in _RUNS:
        return _RUNS[mode]
    try:
        proc = subprocess.run([sys.executable, str(_CHILD), mode], capture_output=True,
                              text=True, timeout=180, env=_env())
    except subprocess.TimeoutExpired:
        pytest.skip(f'bank page code child timed out in {mode!r} mode')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the bank page code child ({mode!r}, '
                    f'returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    result = json.loads(line[len('RESULT '):])
    assert result['error'] is None, result
    for r in result['replies']:
        r['body'] = json.loads(r['reply'])
    _RUNS[mode] = result
    return result


def _code_reads(result):
    return [r for r in result['replies'] if r['tool'] == 'read_bank_page_code']


def _whole_page(result) -> list:
    parts = []
    for r in _code_reads(result):
        if r['args'] in ({},) or set(r['args']) == {'offset'} and r['args']['offset'] < 10**6:
            parts.append(r['body'])
    return parts


# -- real Qt ---------------------------------------------------------------------

@pytest.mark.slow
def test_the_whole_page_reads_in_parts_that_join_up_exactly():
    result = _run('on')
    assert result['pane_hidden'], result
    parts = _whole_page(result)
    assert len(parts) >= 3, [p.get('full_length') for p in parts]
    full = parts[0]['full_length']
    offset = 0
    for part in parts:
        assert 'error' not in part, part
        assert part['kind'] == 'bank_page_code' and part['host'] == '127.0.0.1', part
        assert part['part'] == 'page' and part['tag'] == 'html', part
        assert part['offset'] == offset and part['full_length'] == full, part
        offset += len(part['html'])
        if part['cut']:
            assert part['next_offset'] == offset, part
    assert offset == full and parts[-1]['cut'] is False
    for r in _code_reads(result):
        assert len(r['reply'].encode('utf-8')) <= MAX_REPLY_BYTES, r['args']
    html = ''.join(p['html'] for p in parts)
    # Live DOM, after the page's scripts ran, with inline scripts and styles.
    assert 'data-built="by-script"' in html
    assert 'INLINE-SCRIPT-TEXT' in html and '.stem { font-weight: bold }' in html
    assert 'Line 2499 of the explanation' in html
    assert 'http://' not in json.dumps([p['host'] for p in parts])


@pytest.mark.slow
def test_the_live_form_state_is_in_the_code_and_the_secrets_are_not():
    html = ''.join(p['html'] for p in _whole_page(_run('on')))
    assert 'value="typed by the student"' in html, 'the field shows what is in it now'
    assert 'value="because of the loop"' not in html  # a textarea's value is its text
    assert '>because of the loop</textarea>' in html
    assert 'id="b" checked=""' in html and 'id="a" checked' not in html
    for secret in ('PW-SECRET', 'PW-LIVE-SECRET', 'HIDDEN-SECRET', 'META-SECRET-1'):
        assert secret not in html, secret
    assert 'value="Q-40213"' in html, 'a hidden field that is not a token stays'
    assert 'content="A practice question"' in html
    first = _whole_page(_run('on'))[0]
    assert first['redacted'] == 3, first
    assert first['external_scripts'] == [{'host': f'127.0.0.1:{_port(first)}',
                                          'path': '/lib.js'}], first
    assert 'QUERY-SECRET' not in json.dumps(first['external_scripts'])


@pytest.mark.slow
def test_no_address_in_the_code_keeps_its_query_or_fragment():
    """Owner on #1106, 2026-11-26: strip query strings in the HTML too, where
    a signed URL or a session token would sit. Each planted token sits after
    a ``?`` or ``#`` in a different attribute; the path before it stays."""
    html = ''.join(p['html'] for p in _whole_page(_run('on')))
    for secret in ('QUERY-SECRET', 'HREF-SECRET', 'ACTION-SECRET', 'SRCSET-SECRET',
                   'ANCHOR-SECRET', 'ANCHOR-FRAGMENT'):
        assert secret not in html, secret
    assert 'src="/lib.js"' in html and 'href="/style.css"' in html
    assert 'action="/submit"' in html and 'href="/next.html"' in html
    assert 'srcset="/pic.gif 1x, /pic2.gif 2x"' in html
    # A data: URL is content, not an address with a query; it is left whole.
    assert 'src="data:image/gif;base64,R0lGODlhAQABAAAAACw=?keep#keep"' in html


def _port(first) -> str:
    import re
    return re.search(r'127\.0\.0\.1:(\d+)', json.dumps(first['external_scripts'])).group(1)


@pytest.mark.slow
def test_reading_the_code_loads_nothing_runs_nothing_and_changes_nothing():
    result = _run('on')
    paths = ('/question.html', '/lib.js', '/beacon.gif')
    before = {p: result['requests_before'].get(p, 0) for p in paths}
    after = {p: result['requests_after'].get(p, 0) for p in paths}
    assert before['/question.html'] == 1 and before['/lib.js'] == 1, before
    assert after == before, ('a code read fetched something', before, after)
    seen = result['main_world']
    assert seen['lib'] == 1, 'the external script ran again'
    assert seen['checked'] is True and seen['note'] == 'typed by the student'
    assert seen['pw'] == 'PW-LIVE-SECRET' and seen['noteAttr'] == 'server value', seen


@pytest.mark.slow
def test_a_part_is_read_by_selector_and_by_ref():
    reads = {json.dumps(r['args'], sort_keys=True): r['body'] for r in _code_reads(_run('on'))}
    form = reads[json.dumps({'selector': '#answers'})]
    assert form['part'] == 'selector #answers' and form['tag'] == 'form', form
    assert form['html'].startswith('<form id="answers"') and form['cut'] is False
    assert 'Line 1 of' not in form['html'] and form['redacted'] == 2, form
    ref = _run('on')['ref']
    assert ref, 'bank_snapshot listed no Submit button'
    button = reads[json.dumps({'ref': ref})]
    assert button['part'] == f'ref {ref}' and button['tag'] == 'button', button
    assert button['html'] == '<button type="submit" id="submit">Submit answer</button>'


@pytest.mark.slow
@pytest.mark.parametrize('args, code', [
    ({'selector': '##bad'}, 'bad_selector'),
    ({'selector': '#nothing-here'}, 'not_found'),
    ({'ref': 's999-1'}, 'stale_ref'),
    ({'selector': '#answers', 'ref': 's1-1'}, 'one_target'),
    ({'offset': 10_000_000}, 'past_end'),
])
def test_a_part_that_cannot_be_read_is_refused_with_a_sentence(args, code):
    reads = {json.dumps(r['args'], sort_keys=True): r['body'] for r in _code_reads(_run('on'))}
    body = reads[json.dumps(args, sort_keys=True)]
    assert body['code'] == code and body['error'], body


@pytest.mark.slow
def test_with_the_switch_off_nothing_reaches_the_page():
    result = _run('off')
    body = result['replies'][0]['body']
    assert body['code'] == 'bank_read_off', body
    assert 'Let WIMI read the question bank page' in body['error'], body
    assert result['driver_calls'] == 0 and result['scripts'] == 0, result


# -- the tool's surface -----------------------------------------------------------

def test_every_windowed_transport_has_the_tool_and_stdio_does_not(tmp_path):
    import asyncio
    from app.assistant.client import panel_context
    from mcp_server import build_server
    from mcp_tools.context import ServerContext, stdio_context
    from tests.app._mcp_seed import surface_in_memory

    def tools(ctx):
        return asyncio.run(surface_in_memory(build_server(ctx)))['tools']

    def no_profile():
        raise AssertionError('listing tools must not open a profile')

    assert 'read_bank_page_code' not in tools(stdio_context(tmp_path))
    assert 'read_bank_page_code' in tools(ServerContext(
        app_data_dir=tmp_path, profile_resolver=no_profile, transport='in-app'))
    assert 'read_bank_page_code' in tools(panel_context(
        app_data_dir=tmp_path, profile_resolver=no_profile, student_messages=[]))


def _result(html, full=None, **extra):
    return dict({'html': html, 'full_length': len(html) if full is None else full,
                 'tag': 'html', 'scripts': [], 'scripts_total': 0, 'redacted': 0}, **extra)


def test_a_long_part_is_cut_to_fit_with_where_to_go_next():
    html = '<p class="x">"Ä" line of code</p>\n' * 4000
    out = bank_page.code_reply('h', 'T', 'page', _result(html[:48000], len(html)), 0)
    assert out['cut'] is True and out['full_length'] == len(html)
    assert html.startswith(out['html']) and out['next_offset'] == len(out['html'])
    assert len(dump(out).encode('utf-8')) <= MAX_REPLY_BYTES
    longer = dict(out, html=html[:len(out['html']) + 1], next_offset=out['next_offset'] + 1)
    assert len(dump(longer).encode('utf-8')) > MAX_REPLY_BYTES


def test_a_later_part_that_ends_the_code_is_whole_and_lists_no_scripts():
    out = bank_page.code_reply('h', 'T', 'page', _result(
        'end</html>', 110, scripts=[{'host': 'cdn', 'path': '/a.js'}], scripts_total=1), 100)
    assert out['cut'] is False and 'next_offset' not in out
    assert 'external_scripts' not in out


def test_a_short_part_is_whole():
    out = bank_page.code_reply('h', 'T', 'selector #q', _result(
        '<div id="q">x</div>', scripts=[{'host': 'cdn.example', 'path': '/a.js'}],
        scripts_total=1), 0)
    assert out == {'kind': 'bank_page_code', 'host': 'h', 'title': 'T',
                   'part': 'selector #q', 'tag': 'html', 'offset': 0,
                   'full_length': 19, 'html': '<div id="q">x</div>', 'cut': False,
                   'external_scripts': [{'host': 'cdn.example', 'path': '/a.js'}]}


# -- what the conversation shows ------------------------------------------------

CODE = json.dumps({'kind': 'bank_page_code', 'host': 'www.uworld.com', 'title': 'Q',
                   'part': 'page', 'tag': 'html', 'offset': 0, 'full_length': 5,
                   'html': '<p/>x', 'cut': False})


def test_a_code_read_is_shown_by_host_and_told_apart_from_a_text_read():
    out = summarise_tool_result('read_bank_page_code', CODE, False)
    assert out['notice'] == "WIMI read the page's code at www.uworld.com"
    assert bank_read_notice('read_bank_page_code', CODE, True) is None
    assert bank_read_notice('read_bank_page_code',
                            json.dumps({'error': 'off', 'code': 'bank_read_off'}), False) is None


def test_a_code_read_is_an_action_row():
    assert 'read_bank_page_code' in ACTION_TOOLS
    row = finished_action('read_bank_page_code', {'selector': '#q'}, CODE, False)['action']
    assert (row['kind'], row['verb'], row['target'], row['result']) == (
        'read', 'Read code', 'www.uworld.com, “#q”', '5 characters of code')
    part = json.loads(CODE)
    part.update(offset=100, full_length=400, cut=True, next_offset=105)
    row = finished_action('read_bank_page_code', {'offset': 100}, json.dumps(part), False)['action']
    assert row['result'] == 'characters 101 to 105 of 400', row
    refused = finished_action('read_bank_page_code', {'selector': '##'},
                              json.dumps({'error': 'x', 'code': 'bad_selector'}), False)['action']
    assert refused['state'] == 'error' and 'selector' in refused['result']
    assert playful_words('read_bank_page_code', {}) == "Nosing through the page's code"


def _code(offset, host='h', cut=False):
    return json.dumps({'kind': 'bank_page_code', 'host': host, 'part': 'page',
                       'offset': offset, 'full_length': 999, 'html': 'x' * 10, 'cut': cut})


def _conversation(*replies):
    c = Conversation()
    c.add_user('look at the code')
    for i, (name, content) in enumerate(replies):
        c.add_assistant('', [{'id': f'c{i}', 'name': name, 'arguments': {}}])
        c.add_tool_result(f'c{i}', name, content)
    return c


def _tool_contents(c):
    return [m['content'] for m in c.provider_wire() if m.get('role') == 'tool']


def test_the_parts_of_the_latest_code_read_all_stay_whole():
    """Paging through a long page keeps every part read since the last read
    from offset 0; that earlier run of parts becomes one line each."""
    c = _conversation(('read_bank_page_code', _code(0, 'old', cut=True)),
                      ('read_bank_page_code', _code(10, 'old')),
                      ('read_bank_page_code', _code(0, cut=True)),
                      ('read_bank_page_code', _code(10, cut=True)),
                      ('read_bank_page_code', _code(20)))
    contents = _tool_contents(c)
    assert contents[0] == '[page code read of old at step 1, superseded]'
    assert contents[1] == '[page code read of old at step 2, superseded]'
    assert contents[2:] == [_code(0, cut=True), _code(10, cut=True), _code(20)]
    # What is saved keeps every read in full.
    assert [m['content'] for m in c.wire() if m.get('role') == 'tool'][0] == \
        _code(0, 'old', cut=True)


def test_a_code_read_does_not_supersede_a_text_read_or_a_map():
    read = json.dumps({'kind': 'bank_page', 'host': 'h', 'text': 't', 'cut': False})
    c = _conversation(('read_bank_page', read), ('read_bank_page_code', _code(0)))
    assert _tool_contents(c) == [read, _code(0)]


def test_a_code_read_counts_as_touching_the_bank_page():
    c = _conversation(('read_bank_page_code', _code(0)))
    assert c.touched_bank_page() is True


def test_the_server_instructions_name_the_tool():
    from mcp_server import INSTRUCTIONS
    assert 'read_bank_page_code' in INSTRUCTIONS
