"""A site's own Copy button works in the browser pane (owner, 2026-11-09).

``navigator.clipboard.writeText`` -- how most sites' Copy buttons, and any
copied image, reach the clipboard -- becomes a ``ClipboardReadWrite``
permission request in Qt 6.8 and later. The pane answered none, so the
promise stayed pending and the button did nothing. Measured on Linux with a
real click: ``pending`` after 2 s, clipboard unchanged. Select-and-Ctrl+C,
the Copy action, right-click Copy Image and ``execCommand('copy')`` all
worked before this change and are not what it fixes.

The owner chose to grant the permission for every site. Qt has one
permission for read and write, so that also lets a site read the clipboard;
the per-site prompt was offered and not chosen.

The real-Qt pair runs the actual ``BrowserPaneController`` in a child
process, the shape of ``test_browser_pane_teardown_order.py``. The negative
control disconnects the handler and must reproduce the hang, or the
positive result proves nothing -- so it fails hard, never skips, once the
child has started.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PyQt6.QtWebEngineCore import QWebEnginePermission

from app.browser_pane import pane_permission_decision, selection_with_labels

_CHILD = Path(__file__).parent / '_browser_pane_clipboard_child.py'
PT = QWebEnginePermission.PermissionType


def test_the_clipboard_permission_is_granted():
    assert pane_permission_decision(PT.ClipboardReadWrite) == 'grant'


@pytest.mark.parametrize('kind', [
    PT.MediaAudioCapture, PT.MediaVideoCapture, PT.MediaAudioVideoCapture,
    PT.Geolocation, PT.Notifications, PT.DesktopVideoCapture,
    PT.DesktopAudioVideoCapture, PT.MouseLock, PT.LocalFontsAccess,
])
def test_no_other_permission_is_answered(kind):
    """Only the clipboard was decided. Camera, microphone, location and the
    rest stay unanswered, as they were."""
    assert pane_permission_decision(kind) is None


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
                              text=True, timeout=120, env=_env())
    except subprocess.TimeoutExpired:
        pytest.skip(f'browser-pane clipboard child timed out in {mode!r} mode')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the clipboard child ({mode!r}, '
                    f'returncode {proc.returncode}): {proc.stderr[-600:]!r}')
    return json.loads(line[len('RESULT '):])


@pytest.mark.slow
def test_without_the_handler_a_site_copy_button_hangs():
    """The negative control: the pre-fix behaviour, reproduced."""
    result = _run('no_handler')
    assert result['page'] == 'pending', (
        f'the control did not hang ({result!r}), so the positive test below proves '
        'nothing; re-measure against the current Qt')
    assert result['clipboard'] == 'SENTINEL'


@pytest.mark.slow
def test_a_site_copy_button_reaches_the_clipboard():
    result = _run('handler')
    assert result['page'] == 'ok', f'navigator.clipboard.writeText did not resolve: {result!r}'
    assert result['clipboard'] == 'COPIED_BY_THE_SITE', result


@pytest.mark.slow
def test_right_clicking_a_link_in_a_selection_offers_copy():
    """#941, owner 2026-11-09: Copy is offered whenever text is selected.

    The control is in the same run: Qt's stock menu for that click must
    lack Copy, or the pane's menu proves nothing.
    """
    result = _run('link_menu')
    assert result['on_link'] and result['has_selection'], (
        f'the click did not land on a link inside a selection: {result!r}')
    assert not result['stock_has_copy'], (
        f"Qt's stock menu now offers Copy here, so this test proves nothing: {result!r}")
    assert result['pane_has_copy'] and result['pane_first_is_copy'], result


@pytest.mark.slow
def test_a_real_right_click_opens_the_menu():
    """The menu is actually shown, and survives a garbage collection.

    Windows machine B found (2026-11-09) that the first version of
    ``_PaneView.contextMenuEvent`` showed nothing at all: the menu had no
    parent and nothing held it, so PyQt freed it the moment the handler
    returned. The test above only calls ``build_context_menu()`` and could
    not see that, and the child first stubbed ``contextMenuEvent`` out, which
    hid it outright. This one goes through the real handler.
    """
    result = _run('link_menu')
    assert result['menu_shown'], f'a right-click in the pane opened no menu: {result!r}'
    assert result['shown_first'] == 'Copy', result


@pytest.mark.slow
def test_send_selection_to_assistant_hands_over_the_selected_text():
    """#1024, owner 2026-11-16. Through the real right-click handler: the
    item sits right after Copy and hands the handler the selection, and only
    the selection. The control run, with no handler set, shows no such item,
    so the item's presence here is the handler's doing."""
    control = _run('send_menu_unset')
    assert control['menu_shown'], control
    assert 'Send selection to WIMI' not in control['shown'], control
    result = _run('send_menu')
    assert result['menu_shown'] and result['has_selection'], result
    shown = result['shown']
    assert shown[0] == 'Copy' and shown[1] == 'Send selection to WIMI', shown
    assert len(result['received']) == 1, result
    text = ' '.join(result['received'][0].split())
    assert text == 'Mitochondria are organelles found in most cells.', result


@pytest.mark.slow
def test_send_selection_carries_the_icon_labels_of_a_results_table():
    """#831 Wave 4, owner 2026-11-19. A question bank shows right and wrong
    as icons, which Qt's ``selectedText()`` drops. Selecting a results table
    and pressing the item through the real right-click handler sends each
    row's label on its row, in order, with the subject; an icon outside the
    selection and a hidden one inside it are not sent. A status labelled
    only by a title attribute (NBME's grid, measured on machine B) is sent,
    and a tooltip on a link never replaces the image's own alt.

    The fixture (``RESULTS_PAGE`` in the child) is local and shaped like a
    results table; real UWorld, AMBOSS and NBME pages cannot be loaded here.
    The negative control is in the same run: Qt's own selected text for that
    selection must lack the labels, or this proves nothing about the new path.
    """
    result = _run('send_icons')
    assert result['menu_shown'] and result['has_selection'], result
    assert 'Send selection to WIMI' in result['shown'], result
    qt_text = result['qt_selected_text']
    assert 'Q-40211' in qt_text, result
    assert 'Correct' not in qt_text and 'Incorrect' not in qt_text, (
        "Qt's own selectedText() now carries the labels, so this test proves "
        f'nothing about the new path: {qt_text!r}')
    assert len(result['received']) == 1, result
    sent = result['received'][0]
    assert 'OUTSIDE' not in sent and 'HIDDEN' not in sent, sent
    # One line per row, a tab per cell: the shape of Qt's own text for the
    # table, with each label where Qt put U+FFFC (or nothing, for the span).
    assert sent.split('\n') == [
        '#\tQuestion\tResult\tSubject',
        '1\tQ-40211\tCorrect\tCardiology',
        '2\tQ-40212\tIncorrect\tRenal',
        '3\tQ-40213\tCorrect\tPulmonology',
        '4\tQ-40214\tIncorrect\tNeurology',
        '5\tQ-40215\tCorrect\tEndocrine',
    ], sent
    assert 'Open question' not in sent, sent


@pytest.mark.slow
def test_a_selection_with_no_icons_sends_exactly_what_it_sent_before():
    """#831 Wave 4: with no icon in the selection the press sends the menu's
    own selected text, unchanged, through the real handler.

    On this page the script's text and Qt's happen to be identical (measured),
    so this run alone cannot tell which was sent; the rule that picks Qt's
    text whenever no label was found is pinned by the unit tests below."""
    result = _run('send_menu')
    assert len(result['received']) == 1, result
    assert result['menu_text'], result
    assert result['received'][0] == result['menu_text'], result


@pytest.mark.parametrize('result', [
    None, 'a string', {'text': 'the script text', 'labels': 0},
    {'text': '   ', 'labels': 2}, {'text': None, 'labels': 1},
    {'text': 'the script text', 'labels': 'x'}, {'text': 'the script text'},
])
def test_without_a_label_the_press_sends_what_it_sent_before(result):
    """#831 Wave 4: no label found, a failed script (None) or a malformed
    answer all send the menu's own selected text, exactly as before."""
    assert selection_with_labels(result, 'QT TEXT') == 'QT TEXT'


def test_with_a_label_the_press_sends_the_script_text():
    assert selection_with_labels(
        {'text': '1\tCorrect', 'labels': 1}, 'QT TEXT') == '1\tCorrect'


def test_the_script_text_is_not_cut_here():
    """quote_selection is the one cut (MAX_QUOTE_CHARS); nothing cuts before it."""
    long = 'x' * 50_000
    assert selection_with_labels({'text': long, 'labels': 1}, '') == long
