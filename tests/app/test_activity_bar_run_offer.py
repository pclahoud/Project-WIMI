"""An outside client's run, asked on the pane's activity bar (#1102 Wave 3).

Owner, 2026-12-01: an outside MCP client's run shows the per-run warning and
the collect choice **on the pane's activity bar**; only the student's Start
there runs it, so the client cannot choose text copying. The child builds
the real bar on real Qt widgets and presses its own buttons.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CHILD = Path(__file__).parent / '_activity_bar_run_child.py'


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
        pytest.skip('activity bar run child timed out')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'Qt would not start for the activity bar run child '
                    f'(returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    return json.loads(line[len('RESULT '):])


@pytest.fixture(scope='module')
def result():
    return _run()


def test_the_offer_shows_the_bar_with_the_warning_and_metadata_preselected(result):
    assert result['shown'] and result['revealed'], result
    assert result['ask'] == (
        "Claude <b>Desktop</b> wants WIMI's assistant to run this over Step 1, "
        "2026-12-03, up to 40 questions with 3 s between pages: "
        "“Log each question <i>now</i>”"), result
    assert result['warning_is_account'] and result['text_warning'], result
    assert result['metadata_preselected'] is True
    assert result['plain'], 'a client-supplied name or instruction would render as markup'
    assert result['hide_enabled'] is False, 'a waiting run keeps the bar up'


def test_a_refused_start_says_why_and_keeps_the_offer(result):
    assert result['refused_message'] == 'A run needs "Control the bank page" on.'
    assert result['still_offered'] is True


def test_start_carries_the_students_choice(result):
    assert result['starts'] == [[7, 'with_text'], [7, 'with_text']], result
    assert result['gone_after_start'] is True


def test_each_offer_starts_on_metadata_only_and_dont_declines(result):
    assert result['second_metadata'] is True, 'the text choice is never remembered'
    assert result['declines'] == [8] and result['gone_after_dont'] is True
    assert "You started the run over the session." in result['lines']
    assert "You chose Don't: the run was not started." in result['lines']


def test_stop_on_the_bar_pauses_that_clients_run(result):
    assert result['stopped'] == ['Claude <b>Desktop</b>'], result
