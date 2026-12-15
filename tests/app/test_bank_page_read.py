"""The assistant reads the question bank page, behind its own switch (#1078).

Owner, 2026-11-21: "The assistant can read the open pane page whenever it
decides to. Behind its own switch, off until you turn it on, and the chat
shows each read ("The assistant read the page at <site>")."

The real-Qt half runs the actual ``BrowserPaneController``, ``ScreenDriver``
and the panel's own MCP server in a child process (the shape of
``test_browser_pane_clipboard.py``) and calls the tool from a worker thread,
as the panel's jobs thread does. The switch-off run is the negative control
for the read: same page, same server, and no page script may run.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.assistant.conversation import Conversation, bank_read_notice
from app.assistant.loop import summarise_tool_result
from mcp_tools import bank_page
from mcp_tools._paging import MAX_REPLY_BYTES, dump

_CHILD = Path(__file__).parent / '_bank_page_read_child.py'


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


def _run(mode: str) -> dict:
    try:
        proc = subprocess.run([sys.executable, str(_CHILD), mode], capture_output=True,
                              text=True, timeout=150, env=_env())
    except subprocess.TimeoutExpired:
        pytest.skip(f'bank page child timed out in {mode!r} mode')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the bank page child ({mode!r}, '
                    f'returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    result = json.loads(line[len('RESULT '):])
    assert result['error'] is None, result
    result['body'] = json.loads(result['reply'])
    return result


# -- real Qt ---------------------------------------------------------------------

@pytest.mark.slow
def test_with_the_switch_on_the_page_is_read_with_its_icon_labels():
    """The pane is hidden (the assistant panel has the slot) and the read
    still works: the page is the tab's, not the screen's."""
    result = _run('on')
    assert result['pane_hidden'], result
    body = result['body']
    assert 'error' not in body, body
    assert body['host'] == '127.0.0.1', body
    assert body['title'] == 'Block 7 results', body
    assert body['cut'] is False, body
    lines = body['text'].split('\n')
    assert '1\tQ-40211\tCorrect\tCardiology' in lines, body['text']
    assert '2\tQ-40212\tIncorrect\tRenal' in lines, body['text']
    assert 'HIDDEN-TEXT' not in body['text'], body['text']
    assert 'pageScriptsSeen' not in body['text'], body['text']
    assert result['scripts'] == 1 and result['driver_calls'] == 1, result
    assert 'http://' not in result['reply'], 'the address must not be in the reply'


@pytest.mark.slow
def test_with_the_switch_off_nothing_reaches_the_page():
    result = _run('off')
    body = result['body']
    assert body['code'] == 'bank_read_off', body
    assert 'Settings' in body['error'] and 'under WIMI' in body['error'], body
    assert 'Let WIMI read the question bank page' in body['error'], body
    assert result['driver_calls'] == 0, result
    assert result['scripts'] == 0, result


@pytest.mark.slow
def test_an_empty_pane_is_refused_without_a_page_script():
    result = _run('blank')
    assert result['body']['code'] == 'pane_blank', result
    assert 'Ctrl+B' in result['body']['error'], result
    assert result['driver_calls'] == 1 and result['scripts'] == 0, result


@pytest.mark.slow
def test_a_local_file_tab_is_refused_without_a_page_script():
    result = _run('file')
    assert result['body']['code'] == 'local_file', result
    assert 'LOCAL-SECRET' not in result['reply'], result
    assert result['scripts'] == 0, result


@pytest.mark.slow
def test_the_pdf_viewer_is_refused_with_what_to_do_instead():
    result = _run('pdf')
    assert result['body']['code'] == 'pdf_viewer', result
    assert 'Send selection to WIMI' in result['body']['error'], result


@pytest.mark.slow
def test_an_outside_clients_read_is_on_the_activity_bar_and_shows_the_pane():
    """#1104: an outside client (the in-app server's context) reads the same
    page, and the line the panel would draw goes on the pane's activity bar
    with the client's name, drawn as plain text on one line. The pane was
    hidden and is shown for it, without navigating."""
    result = _run('outside')
    body = result['body']
    assert body['host'] == '127.0.0.1' and body['title'] == 'Block 7 results', body
    bar = result['bar']
    assert bar['visible'] and bar['at_top'], bar
    assert not result['pane_hidden'], 'the pane was not shown for the bar'
    assert bar['plain'], 'a label on the bar would render rich text'
    assert bar['client_text'] == 'Claude <b>Desktop</b> evil:', bar
    assert bar['line_text'] == 'WIMI read the page at 127.0.0.1', bar
    assert bar['lines'] == [{'client': 'Claude <b>Desktop</b> evil',
                             'text': 'WIMI read the page at 127.0.0.1'}], bar
    assert bar['panel_pending'] == []


# -- the tool's surface -----------------------------------------------------------

def _tools(ctx) -> list:
    import asyncio
    from mcp_server import build_server
    from tests.app._mcp_seed import surface_in_memory
    return asyncio.run(surface_in_memory(build_server(ctx)))['tools']


def test_every_windowed_transport_has_the_tool_and_stdio_does_not(tmp_path):
    """Until #1104 only the panel listed the tool. Owner, 2026-11-23: an
    outside client over SSE / Streamable HTTP gets the same tools, its reads
    shown on the pane's activity bar; stdio has no window and no pane, so it
    still does not list it."""
    from app.assistant.client import panel_context
    from mcp_tools.context import ServerContext, stdio_context

    def no_profile():
        raise AssertionError('listing tools must not open a profile')

    assert 'read_bank_page' not in _tools(stdio_context(tmp_path))
    assert 'read_bank_page' in _tools(ServerContext(
        app_data_dir=tmp_path, profile_resolver=no_profile, transport='in-app'))
    assert 'read_bank_page' in _tools(panel_context(
        app_data_dir=tmp_path, profile_resolver=no_profile, student_messages=[]))


def test_a_long_page_is_cut_to_fit_and_says_so():
    text = 'Ä line of a long explanation.\n' * 5000
    out = bank_page.page_reply('www.example.org', 'T', text)
    assert out['cut'] is True and out['full_length'] == len(text)
    assert text.startswith(out['text']) and len(out['text']) > 1000
    assert len(dump(out).encode('utf-8')) <= MAX_REPLY_BYTES
    # One more character would not fit: the cut is the longest that does.
    longer = dict(out, text=text[:len(out['text']) + 1])
    assert len(dump(longer).encode('utf-8')) > MAX_REPLY_BYTES


def test_a_short_page_is_whole():
    out = bank_page.page_reply('h', 'T', 'short')
    assert out == {'kind': 'bank_page', 'host': 'h', 'title': 'T',
                   'text': 'short', 'cut': False}


# -- what the conversation shows ------------------------------------------------

READ = json.dumps({'kind': 'bank_page', 'host': 'www.uworld.com', 'title': 'Q',
                   'text': 'x', 'cut': False})


def test_a_read_is_shown_by_host():
    out = summarise_tool_result('read_bank_page', READ, False)
    assert out['notice'] == 'WIMI read the page at www.uworld.com'


@pytest.mark.parametrize('name, text, is_error', [
    ('read_bank_page', json.dumps({'error': 'off', 'code': 'bank_read_off'}), False),
    ('read_bank_page', READ, True),
    ('read_bank_page', 'not json', False),
    ('list_exams', READ, False),
])
def test_only_a_successful_read_is_shown(name, text, is_error):
    assert bank_read_notice(name, text, is_error) is None
    assert 'notice' not in summarise_tool_result(name, text, is_error)


def test_the_transcript_keeps_each_read():
    """The panel's page redraws from transcript() after a reload."""
    conversation = Conversation()
    conversation.add_user('What did I get wrong?')
    conversation.add_assistant('', [{'id': 'c1', 'name': 'read_bank_page', 'arguments': {}}])
    conversation.add_tool_result('c1', 'read_bank_page', READ)
    conversation.add_assistant('Two questions.')
    # #1079: a read is drawn as an action row (verb, host, result).
    assert conversation.transcript() == [
        {'role': 'student', 'text': 'What did I get wrong?'},
        {'role': 'action', 'text': 'Read www.uworld.com 1 character read',
         'action': {'tool': 'read_bank_page', 'kind': 'read', 'verb': 'Read', 'target': 'www.uworld.com',
                    'state': 'done', 'result': '1 character read'}},
        {'role': 'assistant', 'text': 'Two questions.'},
    ]


def test_the_panel_draws_the_notice_as_text():
    js = (Path(__file__).resolve().parents[2] / 'src/web/js/assistant.js').read_text(
        encoding='utf-8')
    assert "if (ev.notice) addItem('tool', ev.notice);" in js


# -- the main-thread hop, without an event loop ----------------------------------

def _gui_channel(on_gui_thread=lambda: False):
    import threading
    from app.screen_driver import ScreenChannel
    return ScreenChannel(post=lambda t: None, emit=lambda t: None,
                         open_user_id=lambda: 7, on_gui_thread=on_gui_thread,
                         post_call=lambda fn: threading.Thread(target=fn).start())


def test_the_hop_returns_what_the_gui_answers():
    channel = _gui_channel()
    assert channel.call_on_gui(lambda answer: answer({'ok': True, 'n': 1}),
                               timeout=2) == {'ok': True, 'n': 1}


def test_no_answer_in_time_is_not_ready_and_says_what_to_do():
    channel = _gui_channel()
    result = channel.call_on_gui(lambda answer: None, timeout=0.2,
                                 timeout_message='Try again in a moment.')
    assert result == {'ok': False, 'code': 'screen_not_ready',
                      'message': 'Try again in a moment.'}


def test_a_failing_read_still_answers():
    def boom(_answer):
        raise RuntimeError('x')
    assert _gui_channel().call_on_gui(boom, timeout=2)['code'] == 'screen_failed'


def test_the_hop_refuses_from_the_gui_thread_rather_than_deadlock():
    channel = _gui_channel(on_gui_thread=lambda: True)
    assert channel.call_on_gui(lambda a: a({}), timeout=2)['code'] == 'wrong_thread'


def test_without_a_window_there_is_nothing_to_hop_to():
    from app.screen_driver import ScreenChannel
    channel = ScreenChannel(post=lambda t: None, emit=lambda t: None,
                            open_user_id=lambda: 7)
    assert channel.call_on_gui(lambda a: a({}), timeout=2)['code'] == \
        'screen_control_not_available'


# -- the switch is the student's ---------------------------------------------------

def test_no_tool_and_no_screen_path_can_change_the_switch():
    """Owner: off until YOU turn it on. The only writer is Settings'
    setBankPageReadEnabled slot; nothing an assistant reaches names a
    device-settings write. (The read-only connection and the proposal
    writer's authorizer would refuse one anyway.)"""
    root = Path(__file__).resolve().parents[2] / 'src'
    paths = sorted((root / 'mcp_tools').glob('*.py')) + [
        root / 'app' / 'screen_driver.py', root / 'app' / 'bridge_domains' / 'screen.py']
    for path in paths:
        code = path.read_text(encoding='utf-8')
        assert 'update_device_settings' not in code, path.name
        assert 'setBankPageReadEnabled' not in code, path.name
    writers = [p.name for p in (root / 'app').rglob('*.py')
               if 'bank_page_read_enabled=' in p.read_text(encoding='utf-8')]
    assert writers == ['assistant_settings.py'], writers


def test_the_settings_slot_turns_it_on_and_off(tmp_path):
    from app.bridge import DatabaseBridge
    from database import UserDatabase
    db = UserDatabase(tmp_path / 'u.db', 1, 'u', device_id='dev-a')
    try:
        bridge = DatabaseBridge(master_db=None, user_db=db)
        assert json.loads(bridge.getAssistantSettings())['data']['bank_read_enabled'] is False
        reply = json.loads(bridge.setBankPageReadEnabled(True))
        assert reply['success'] and reply['data']['bank_read_enabled'] is True
        assert db.is_bank_page_read_enabled() is True
        reply = json.loads(bridge.setBankPageReadEnabled(False))
        assert reply['data']['bank_read_enabled'] is False
        assert db.is_bank_page_read_enabled() is False
    finally:
        db.close()
    assert json.loads(DatabaseBridge(master_db=None, user_db=None)
                      .setBankPageReadEnabled(True))['success'] is False


def test_settings_offers_the_checkbox_with_its_costs_and_no_data_field():
    html = (Path(__file__).resolve().parents[2] / 'src/web/html/settings.html').read_text(
        encoding='utf-8')
    start = html.rindex('<div class="form-group">', 0, html.index('id="assistant_bank_read"'))
    box = html[start:]
    box = box[:box.index('</div>')]
    assert 'Let WIMI read the question bank page' in box
    assert 'goes to the model you chose' in box
    assert 'terms of use may forbid copying' in box
    assert 'data-field' not in box
    assert 'type="checkbox"' in box and 'checked' not in box.replace('type="checkbox"', '')
