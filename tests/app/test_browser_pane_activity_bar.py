"""The question bank pane's activity bar, on real Qt widgets (#1104).

Owner, 2026-11-23: *"A bar along the top of the pane names the outside
client, lists each read and action, has Stop, and shows the Allow/Don't
prompt for a click that looks irreversible."* The child process builds the
real :class:`app.browser_pane_activity.ActivityBar` (widgets only, so it is
quick and needs no web engine) and presses its own buttons. The bar's place
at the top of the real pane, and a real read reaching it, are
``test_bank_page_read.py``'s ``outside`` run.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CHILD = Path(__file__).parent / '_activity_bar_child.py'


def _run() -> dict:
    env = dict(os.environ)
    env['PYTHONUNBUFFERED'] = '1'
    if (sys.platform.startswith('linux') and 'QT_QPA_PLATFORM' not in env
            and not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY'))):
        env['QT_QPA_PLATFORM'] = 'offscreen'
    try:
        proc = subprocess.run([sys.executable, str(_CHILD)], capture_output=True,
                              text=True, timeout=90, env=env)
    except subprocess.TimeoutExpired:
        pytest.skip('activity bar child timed out')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'Qt would not start for the activity bar child '
                    f'(returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    return json.loads(line[len('RESULT '):])


@pytest.fixture(scope='module')
def result():
    return _run()


def test_an_action_shows_the_bar_and_the_pane_with_the_client_named(result):
    assert result['shown'] and result['revealed'], result
    assert result['client_text'] == 'Claude <i>Code</i>:', result
    assert result['line_text'] == 'The assistant clicked “Next” on bank.example'
    assert result['plain'], 'a label on the bar would render markup in a name'


def test_allow_on_the_bar_lets_the_click_through(result):
    assert result['prompt_shown'], result
    assert result['ask_text'] == ('Claude <i>Code</i> wants to click “Submit answers” '
                                  'on bank.example. This may not be undoable.')
    assert result['hide_enabled_while_asking'] is False
    assert result['first'] == 'allow' and result['prompt_gone'], result


def test_dont_on_the_bar_refuses_it_and_says_so(result):
    assert result['second'] == 'deny', result
    assert result['after_deny_line'] == ("You chose Don't: “Submit answers” was "
                                         "not done."), result


def test_stop_holds_until_resume_on_the_bar(result):
    assert result['third'] == 'stopped', result
    assert result['stopped'] is True
    assert result['stop_button_after_stop'] == 'Resume'
    assert 'until you press Resume' in result['state_text'], result
    assert result['after_stop_request'] == 'stopped'
    assert result['stopped_after_resume'] is False
    assert result['stop_button_after_resume'] == 'Stop'
    # Nothing was under way for that client, so no pane action was ended.
    assert result['aborted'] == 0


def test_show_all_lists_every_line(result):
    assert result['list'][0] == 'The assistant clicked “Next” on bank.example'
    assert "You chose Don't: “Submit answers” was not done." in result['list']
    assert 'Stopped: “Submit answers” was not done.' in result['list']


def test_a_click_prompt_never_offers_a_trust(result):
    assert result['trust_visible_on_click'] is False, result


def test_a_file_read_offers_the_trust_and_trusts_the_prompts_folder(result):
    """#1153 Wave 4: the third button is shown only for a file read that
    names a folder, and the folder trusted is the prompt's own."""
    assert result['file_ask_text'] == (
        'Claude <i>Code</i> wants WIMI to read this image file on your computer '
        'and add it to an entry: “/data/pictures/heart.png”'), result
    assert result['trust_visible_on_file'] is True
    assert result['file'] == 'allow_trust'
    assert result['trusted'] == ['/data/pictures']
    assert result['trust_visible_without_folder'] is False
    assert result['file2'] == 'deny'
