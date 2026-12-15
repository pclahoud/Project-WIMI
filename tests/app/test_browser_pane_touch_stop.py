"""A loop run stops the moment the student touches the pane (#1102 Wave 2).

Owner, 2026-11-26 (#1102 decision 2): a run "stops the moment the student
touches the pane". :class:`app.browser_pane.PaneTouchWatcher` notices the
touch; the run driver (Wave 1) pauses the run from its callback. The hard
part is that the assistant's own clicks and keys are real Qt events too
(#1079), so the watcher must tell them apart, and that is what these tests
pin, on real Qt in a child process (``_browser_pane_touch_child.py``).

The student is played through ``QTest`` on the window's ``QWindow``, the
path a real mouse and keyboard take into Qt. Each assertion has a mutant in
the child that makes it fail, run by ``test_each_mutant_is_caught`` below,
so none of these can pass by being unable to fail.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CHILD = Path(__file__).parent / '_browser_pane_touch_child.py'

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


def _run(mutant: str = '') -> dict:
    args = [sys.executable, str(_CHILD)] + ([mutant] if mutant else [])
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=240, env=_env())
    except subprocess.TimeoutExpired:
        pytest.skip(f'touch child timed out ({mutant or "shipped"})')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        if mutant:
            # A mutant must run to the end, or its "failure" proves nothing.
            pytest.fail(f'mutant {mutant!r} did not finish: {proc.stderr[-800:]!r}')
        pytest.skip(f'QtWebEngine would not start for the touch child '
                    f'(returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    return json.loads(line[len('RESULT '):])['phases']


@pytest.fixture(scope='module')
def phases():
    return _run()


# Each check takes the phases and raises AssertionError when the behaviour is
# wrong; the tests below run them on the shipped code, and
# test_each_mutant_is_caught runs the one each mutant must break.

def check_assistant_input_is_not_a_touch(p):
    a = p['assistant_shown']
    assert a['click'] and a['click'][0].get('ok'), a['click']
    assert a['typed'] and a['typed'][0].get('ok'), a['typed']
    assert a['key'] and a['key'][0].get('ok'), a['key']
    # The page really got the assistant's input, as trusted events.
    assert ['click', True] in a['seen'], a['seen']
    assert ['key:h', True] in a['seen'], a['seen']
    assert a['fired'] == [] and a['signalled'] == [], a
    assert a['armed_after'] is True, 'the assistant disarmed the watcher'


def check_assistant_input_is_delivered_inside_its_span(p):
    """The measurement the synthetic flag rests on: every mouse press and
    release and every key press the assistant's actions produced reached the
    application's filters while its span was open. The one thing that
    arrives after it is QtWebEngine handing a key release the page did not
    use back to the view's parents, not spontaneous (measured on Qt 6.11.2;
    the watcher ignores releases, and non-spontaneous key presses too)."""
    events = (p['assistant_shown']['events']
              + p['assistant_unhandled_keys']['events'])
    kinds = {e[0] for e in events}
    assert {'press', 'release', 'keypress', 'keyrelease'} <= kinds, events
    late = [e for e in events if not e[1]]
    assert all(kind == 'keyrelease' and not spont for kind, _f, spont, _cls in late), late
    assert all(flagged for kind, flagged, _s, _c in events
               if kind in ('press', 'release', 'keypress')), events


def check_unhandled_keys_are_not_a_touch(p):
    u = p['assistant_unhandled_keys']
    assert all(k and k[0].get('ok') for k in u['keys']), u['keys']
    assert u['fired'] == [], u


def check_an_echoed_key_press_is_not_a_touch(p):
    assert p['echoed_keypress']['fired'] == [], p['echoed_keypress']


def check_hidden_pane_click_is_not_a_touch(p):
    b = p['assistant_hidden']
    assert b['hidden'] is True
    assert b['click'] and b['click'][0].get('ok'), b['click']
    assert ['click', True] in b['seen'], b['seen']
    assert b['fired'] == [], b


def check_student_click_is_a_touch_once(p):
    c = p['student_click']
    assert c['after_one'] == ['mouse'], c
    assert c['fired'] == ['mouse'], 'a second press fired again: the watcher must fire once'
    assert c['signalled'] == ['mouse'], c
    assert c['armed_after'] is False and c['installed_after'] is False, c


def check_student_click_still_reaches_the_page(p):
    seen = p['student_click']['seen']
    assert seen.count(['click', True]) == 2, seen


def check_student_key_and_wheel_are_touches(p):
    assert p['student_key']['fired'] == ['key'], p['student_key']
    assert ['key:a', True] in p['student_key']['seen'], p['student_key']['seen']
    assert p['student_wheel']['fired'] == ['wheel'], p['student_wheel']


def check_activity_bar_is_not_the_pane(p):
    assert p['activity_bar']['bar_height'] > 0, 'the bar was never on screen'
    assert p['activity_bar']['fired'] == [], p['activity_bar']


def check_toolbar_is_the_pane(p):
    assert p['toolbar']['has_url_field'] is True
    assert p['toolbar']['fired'] == ['mouse'], p['toolbar']


def check_app_side_is_not_the_pane(p):
    assert p['app_side']['fired'] == [], p['app_side']


def check_disarmed_fires_nothing(p):
    d = p['disarmed']
    assert d['fired'] == [] and d['signalled'] == [], d
    assert ['click', True] in d['seen'], 'the control click never reached the page'


def check_touch_ends_the_action_under_way(p):
    t = p['touch_ends_action']
    assert t['fired'] == ['mouse'], t
    assert t['typing'] and t['typing'][0].get('ok') is False, t['typing']
    assert t['typing'][0].get('code') == 'touched', t['typing']
    assert 0 < t['typed_len'] < t['wanted_len'], t


CHECKS = [
    check_assistant_input_is_not_a_touch,
    check_assistant_input_is_delivered_inside_its_span,
    check_unhandled_keys_are_not_a_touch,
    check_an_echoed_key_press_is_not_a_touch,
    check_hidden_pane_click_is_not_a_touch,
    check_student_click_is_a_touch_once,
    check_student_click_still_reaches_the_page,
    check_student_key_and_wheel_are_touches,
    check_activity_bar_is_not_the_pane,
    check_toolbar_is_the_pane,
    check_app_side_is_not_the_pane,
    check_disarmed_fires_nothing,
    check_touch_ends_the_action_under_way,
]


@pytest.mark.parametrize('check', CHECKS, ids=lambda c: c.__name__[len('check_'):])
def test_shipped(phases, check):
    check(phases)


#: Each mutant in the child, and the checks it must break.
MUTANTS = {
    'no_click_flag': [check_assistant_input_is_not_a_touch,
                      check_hidden_pane_click_is_not_a_touch],
    # The assistant's key presses are not spontaneous, so without the span
    # they still fire nothing; the span check is what notices.
    'no_key_flag': [check_assistant_input_is_delivered_inside_its_span],
    'keys_any': [check_an_echoed_key_press_is_not_a_touch],
    'post_event': [check_assistant_input_is_delivered_inside_its_span],
    'blind': [check_student_click_is_a_touch_once,
              check_student_key_and_wheel_are_touches,
              check_touch_ends_the_action_under_way],
    'no_exclude': [check_activity_bar_is_not_the_pane],
    'no_scope': [check_app_side_is_not_the_pane],
    'no_latch': [check_student_click_is_a_touch_once],
    'no_abort': [check_touch_ends_the_action_under_way],
    'eats': [check_student_click_still_reaches_the_page],
}


@pytest.mark.parametrize('mutant', sorted(MUTANTS))
def test_each_mutant_is_caught(mutant):
    broken = _run(mutant)
    for check in MUTANTS[mutant]:
        with pytest.raises(AssertionError):
            check(broken)
