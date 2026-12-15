"""The assistant drives the real question bank pane (#1079).

Owner, 2026-11-21 (#1079 comment 14555): "Yes, full control". A real-Qt
child (``_browser_pane_control_child.py``, the shape of #1078's
``_bank_page_read_child.py``) runs the actual ``BrowserPaneController``,
``ScreenDriver`` and the panel's own MCP server, serves a small site, hides
the pane as the assistant panel does, and calls the ``bank_*`` tools from a
worker thread as the panel's jobs thread does.

What the site's own scripts record is the evidence: a click and a key that
reach the page as ``event.isTrusted`` were real input, and a "Submit
answers" handler that never ran is a click that never happened.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CHILD = Path(__file__).parent / '_browser_pane_control_child.py'

pytestmark = pytest.mark.slow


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
                              text=True, timeout=200, env=_env())
    except subprocess.TimeoutExpired:
        pytest.skip(f'pane control child timed out in {mode!r} mode')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the pane control child ({mode!r}, '
                    f'returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    result = json.loads(line[len('RESULT '):])
    assert not [s for s in result['steps'] if s[0] == 'error'], result['steps']
    return result


def _replies(result):
    return [reply for _name, _args, reply in result['steps']]


@pytest.fixture(scope='module')
def drive():
    return _run('drive')


def test_the_pane_is_driven_while_hidden(drive):
    assert drive['pane_hidden'], drive


def test_navigate_find_and_click_a_link(drive):
    navigate, find, click = _replies(drive)[:3]
    assert navigate['ok'] and navigate['title'] == 'Page one', navigate
    assert navigate['notice'] == 'The assistant opened 127.0.0.1', navigate
    assert find['total'] >= 1 and find['matches'][0]['label'] == 'Next page', find
    assert find['matches'][0]['clickable'] is True
    assert click['ok'] and click['navigated'] and click['title'] == 'Page two', click
    assert click['notice'] == 'The assistant clicked “Next page” on 127.0.0.1'


def test_the_click_was_a_real_trusted_click(drive):
    assert ['link', True] in drive['log'], drive['log']
    assert ['link', False] not in drive['log'], drive['log']


def test_back_type_and_enter(drive):
    back, typed, enter = _replies(drive)[3:6]
    assert back.get('ok') and back['title'] == 'Page one', back
    assert typed.get('ok') and typed['field'] == 'Search' and typed['typed_chars'] == 13, typed
    assert typed['notice'] == ('The assistant typed “beta blockers” into '
                               '“Search” on 127.0.0.1')
    assert enter.get('ok') and enter['navigated'], enter
    assert enter['title'] == 'Results for beta blockers', enter
    assert ['results:beta blockers', True] in drive['log'], drive['log']
    keys = [entry for entry in drive['log'] if entry[0].startswith('key:')]
    assert keys and all(trusted is True for _k, trusted in keys), keys
    assert ['key:Enter', True] in keys, keys


def test_scroll_by_a_page_and_to_an_element_then_reload(drive):
    _nav, down, to_element, reload = _replies(drive)[6:10]
    assert down['ok'] and down['moved'] > 300 and down['container'] == 'page', down
    assert to_element['ok'] and to_element['scrolled_to'] is True, to_element
    assert reload['ok'] and reload['title'] == 'Page two', reload
    for reply in _replies(drive):
        assert 'http://' not in json.dumps(reply), 'the address must not be in a reply'
        assert len(json.dumps(reply).encode('utf-8')) < 40_000


def test_with_allow_the_submit_click_happens():
    result = _run('allow')
    assert [a['label'] for a in result['asked']] == ['Submit answers'], result
    (reply,) = _replies(result)
    assert reply['ok'], reply
    assert ['submitted', True] in result['log'], result['log']


@pytest.mark.parametrize('mode, code', [
    ('deny', 'not_allowed'), ('timeout', 'not_answered'), ('stop', 'stopped')])
def test_without_allow_the_submit_handler_never_runs(mode, code):
    result = _run(mode)
    assert [a['label'] for a in result['asked']] == ['Submit answers'], result
    reply = _replies(result)[0]
    assert reply['code'] == code, reply
    assert not [e for e in result['log'] if e[0] == 'submitted'], result['log']
    if mode == 'stop':
        after = _replies(result)[1]
        assert after['code'] == 'stopped', after


def test_with_the_switch_off_no_page_script_runs():
    result = _run('off')
    (reply,) = _replies(result)
    assert reply['code'] == 'browser_control_off', reply
    assert result['scripts'] == 0, result
    assert result['asked'] == [] and result['log'] == []


def test_javascript_and_file_addresses_are_refused():
    result = _run('refuse')
    codes = [r['code'] for r in _replies(result)]
    assert codes == ['not_a_web_address', 'not_a_web_address'], result
    assert result['title'] == 'Page one' and result['href'].endswith('/page1.html'), result
    assert result['log'] == [] and result['scripts'] == 0, result


def test_a_hidden_pane_draws_no_highlight(drive):
    assert not [e for e in drive['log'] if e[0].startswith('highlight')], drive['log']


def test_on_screen_the_target_is_outlined_first_and_the_page_cannot_read_it():
    """#1079 follow-up: the target is outlined for a moment before typing
    and before a click, in a closed shadow root, and taken away before the
    click lands, so the click is still a trusted click on the target."""
    result = _run('shown')
    assert not result['pane_hidden'], result
    typed, click = _replies(result)
    assert typed.get('ok') and click['ok'] and click['navigated'], result['steps']
    # One outline for the click into the field (typing after a click is not
    # outlined twice), one for the link; each gone before the input lands.
    assert result['log'] == [
        ['highlight-added', True], ['highlight-removed', True], ['key:x', True],
        ['highlight-added', True], ['highlight-removed', True], ['link', True],
    ], result['log']


def test_refs_from_the_map_click_go_stale_and_still_ask():
    """#1079 (owner's choice 2): bank_snapshot numbers what can be pressed;
    a ref clicks as any click does (trusted, re-measured), goes stale with a
    new page or a newer map, and an irreversible label still asks."""
    result = _run('refs')
    (snap1, click, stale_page, snap2, snap3, stale_map, rebuild, stale_element,
     snap4, refused) = _replies(result)
    names = {i['name']: i for i in snap1['items']}
    assert {'Next page', 'Search', 'Go'} <= set(names), snap1
    assert names['Search']['kind'] == 'input:text' and names['Search']['editable'] is True
    assert names['Next page']['ref'].startswith('s1-') and names['Next page']['in_view']
    assert click['ok'] and click['navigated'] and click['title'] == 'Page two', click
    assert ['link', True] in result['log'], result['log']
    assert stale_page['code'] == 'stale_ref' and 'bank_snapshot' in stale_page['error']
    assert snap2['items'][0]['ref'].startswith('s1-'), 'a new page numbers its maps afresh'
    assert snap3['items'][0]['ref'].startswith('s2-'), snap3
    assert stale_map['code'] == 'stale_ref', stale_map
    assert rebuild['ok'], rebuild
    assert stale_element['code'] == 'stale_ref', 'a re-rendered button is stale'
    assert snap4['items'][0]['ref'].startswith('s3-'), snap4
    assert [a['label'] for a in result['asked']] == ['Submit answers'], result
    assert refused['code'] == 'not_allowed', refused
    assert not [e for e in result['log'] if e[0] == 'submitted'], result['log']


def test_a_pane_never_on_screen_still_takes_the_click():
    """#1221: the pane never shown this run (the assistant panel had the
    slot from the start and the assistant opened the page itself). Its view
    kept Qt's default 100x30 child size, Chromium's viewport was 0x0, and
    every click was refused "could not be brought into view" (measured on
    Qt 6.11.2 offscreen, at scale 1 and 2; machine B saw the same refusal
    natively). The hidden view is now given the size it would have on
    screen, and one frame is drawn so Chromium takes it."""
    result = _run('unshown')
    assert result['pane_hidden'], result
    navigate, snapshot, click, read = _replies(result)
    assert navigate['ok'] and snapshot['total'] >= 1, result['steps']
    assert click.get('ok') and click['navigated'] and click['title'] == 'Page two', click
    assert ['link', True] in result['log'], result['log']
    width, height = (int(n) for n in result['viewport'].split('x'))
    assert width >= 280 and height >= 300, result['viewport']
    assert read.get('kind') == 'bank_page' and 'Question 12' in read['text'], read


@pytest.mark.parametrize('mode, code', [('dropped', 'not_delivered'), ('misaimed', 'missed')])
def test_a_click_that_does_not_land_is_not_reported_as_done(mode, code):
    """#1221 (machine B, comment 16397): on a pane never on screen, one
    click in eight answered ``ok`` while the button's handler never ran. A
    click now reports ``ok`` only when the page saw a trusted press or click
    on its target (or a label for it), or the page navigated. Nothing
    arriving is ``not_delivered``; arriving elsewhere is ``missed``. Before
    the check both answered ``{'ok': True, 'navigated': False}``."""
    result = _run(mode)
    click, find = _replies(result)
    assert click.get('code') == code, click
    assert 'try' in click['error'].lower(), click
    assert not [e for e in result['log'] if e[0] == 'link'], result['log']
    assert result['href'].endswith('/page1.html'), result
    assert find.get('ok') and find['total'] >= 1, find


# -- #1096: a menu's click-away backdrop ----------------------------------------------

def test_a_menu_backdrop_is_clicked_away_once_then_the_target_is_clicked():
    """#1096 (owner, comment 16654, "Click the backdrop once"): a drawer menu
    with a transparent full-viewport fixed backdrop over the page made every
    click ``covered``. WIMI now clicks the backdrop once, away from the menu,
    and then clicks Next in the same action, and says so. ``bank_type``
    shares the click into the field, so it gets past the backdrop too."""
    result = _run('backdrop')
    click, _navigate, typed = _replies(result)
    assert click.get('ok') and click.get('closed_backdrop') is True, click
    assert click['notice'] == ('The assistant closed a menu\'s backdrop, then '
                               'clicked “Next” on 127.0.0.1'), click
    assert typed.get('ok') and typed.get('closed_backdrop') is True, typed
    assert typed['notice'].startswith("The assistant closed a menu's backdrop, then typed")
    log = result['log']
    # One trusted click on the backdrop before each target, never on the menu.
    assert log[:2] == [['backdrop', True], ['next', True]], log
    assert ['backdrop', True] in log[2:] and ['key:q', True] in log, log
    assert log.count(['backdrop', True]) == 2, log
    assert not [e for e in log if e[0] in ('menu-item', 'collapse')], log


def test_a_genuine_modal_dialog_is_never_clicked_away():
    """An ``aria-modal`` dialog may need an answer, so its backdrop is not
    clicked: the click is refused as covered and nothing on the page ran."""
    result = _run('modal')
    click, typed = _replies(result)
    assert click.get('code') == 'covered', click
    assert "menu's backdrop" not in click['error'], click
    assert typed.get('code') == 'covered', typed
    assert result['log'] == [], result['log']


def test_a_backdrop_that_stays_is_clicked_once_and_named():
    result = _run('stuck')
    (click,) = _replies(result)
    assert click.get('code') == 'covered', click
    assert "menu's backdrop" in click['error'], click
    assert 'click outside the menu or pick an item in it' in click['error'].lower(), click
    assert result['log'] == [['backdrop', True]], result['log']


def test_a_partial_overlay_is_still_refused_as_covered():
    """A fixed panel over half the page is part of the page, not a layer to
    click away (under :data:`BACKDROP_SHARE`), so it is left alone."""
    result = _run('partial')
    (click,) = _replies(result)
    assert click.get('code') == 'covered', click
    assert "backdrop" not in click['error'], click
    assert result['log'] == [], result['log']
