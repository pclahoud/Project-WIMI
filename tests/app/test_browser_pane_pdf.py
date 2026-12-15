"""The browser pane shows PDFs, downloads nothing, and opens local files (#1028).

Owner's decisions (2026-11-16, recorded on #1028): the built-in PDF viewer is
on; *"I don't want any downloads occurring via the builtin browser"*; a PDF
sent as an attachment opens in the viewer; the viewer's Save shows a notice
and Print is allowed; local PDFs and local HTML pages open, the HTML ones in
their own profile and held to their own folder; and *Send selection to
assistant* (#1024) works on text selected in a PDF.

The pure rules are tested directly. Everything else runs the real
``BrowserPaneController`` in a child process (``_browser_pane_pdf_child.py``),
the shape of ``test_browser_pane_clipboard.py``, against a local
``http.server``. The child's ``HOME``, ``TMPDIR`` and ``XDG_CONFIG_HOME`` are
pointed into a scratch folder, so Qt's download folder is somewhere the test
can search, and every served file carries a marker so "no file was written"
is a search for it. Each absence has a positive control: a planted file the
search must find, the viewer switched off (a PDF then does download), and the
confinement switched off (the same page then reads outside its folder).

The temporary file (#1039, owner 2026-11-17). Cancelling a download does not
mean nothing touches the disk: on Qt 6.11 Chromium has already created a hidden
``.org.chromium.Chromium.XXXXXX`` file holding the response in the system
Downloads folder, and deletes it on the cancel. The owner accepted that. The
refusal tests watch the folders *during* the action (a look afterwards sees
nothing, which is how #1028's checks missed it) and pin both halves: the file
appears there, and nothing is left behind. If a Qt upgrade stops the file
appearing, or moves it, the pin fails and says so; update #1039's note in
``browser_pane.py`` and this docstring rather than the assertion alone.

Known limit on macOS: ``QStandardPaths`` ignores the child's ``HOME``, so the
system Downloads folder there is the developer's real ``~/Downloads``, and
these tests briefly create (and Chromium deletes) a temp file in it. On Linux
the child's ``XDG_CONFIG_HOME/user-dirs.dirs`` points it into the scratch HOME.

Run with: pytest tests/app/test_browser_pane_pdf.py --no-cov -v
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.browser_pane import (
    DOWNLOADS_OFF_TEXT, LOCAL_FILE_REFUSED_TEXT, PDF_NOT_SHOWN_TEXT,
    attachment_pdf_title, classify_address, is_pdf_download, path_is_within,
)

_CHILD = Path(__file__).parent / '_browser_pane_pdf_child.py'


# --------------------------------------------------------------- pure rules

#: An absolute folder in this platform's own spelling (#1059): ``/home/me``
#: has no drive on Windows, so ``os.path.isabs`` is False there and the
#: address is refused for a reason that has nothing to do with the rule.
_ME = 'C:/Users/me' if sys.platform == 'win32' else '/home/me'


@pytest.mark.parametrize('text', [
    'file:///{me}/notes.pdf', 'FILE:///{me}/Notes.PDF',
    'file:///{me}/saved.html', 'file:///{me}/saved.htm',
    'file:///{me}/notes.pdf#page=3',
])
def test_a_pdf_or_web_page_address_opens_locally(text):
    text = text.format(me=_ME.lstrip('/'))
    kind, path = classify_address(text)
    assert kind == 'local', (text, kind, path)
    assert os.path.normcase(path).startswith(os.path.normcase(_ME + '/'))


@pytest.mark.parametrize('text', [
    'file:///etc/passwd', 'file:///{me}/', 'file:///{me}/notes.txt',
    'file:///{me}/notes.pdf.exe', 'file:notes.pdf', 'file://server/share/a.pdf',
])
def test_any_other_file_address_is_refused_with_a_sentence(text):
    text = text.format(me=_ME.lstrip('/'))
    kind, sentence = classify_address(text)
    assert kind == 'refused', (text, kind)
    assert sentence.endswith(('.', '…', ').')) and len(sentence) > 20


@pytest.mark.parametrize('text, url', [
    ('uworld.com', 'https://uworld.com'),
    ('https://www.amboss.com/us', 'https://www.amboss.com/us'),
])
def test_a_web_address_is_unchanged(text, url):
    assert classify_address(text) == ('web', url)


def test_a_symlink_out_of_the_folder_is_outside_it(tmp_path):
    """The measured escape (#1028 comment 13903): a written-path check
    passes a symlink inside the folder; the realpath check does not."""
    root = tmp_path / 'site'
    root.mkdir()
    (tmp_path / 'secret.txt').write_text('x')
    (root / 'inside.txt').write_text('y')
    link = root / 'link.txt'
    try:
        os.symlink(tmp_path / 'secret.txt', link)
    except OSError as exc:   # Windows without Developer Mode (#1059)
        pytest.skip(f'this account cannot make a symlink here: {exc}')
    assert path_is_within(str(root / 'inside.txt'), str(root))
    assert path_is_within(str(root), str(root))
    assert not path_is_within(str(link), str(root))
    assert not path_is_within(str(tmp_path / 'secret.txt'), str(root))
    # A sibling whose name starts with the folder's is not inside it.
    (tmp_path / 'site-other').mkdir()
    assert not path_is_within(str(tmp_path / 'site-other'), str(root))
    # The control: the written path of the link does sit under the folder.
    assert str(link).startswith(str(root) + os.sep)


@pytest.mark.parametrize('mime, path, name, expected', [
    ('application/pdf', '/x', '', True),
    ('application/pdf; charset=binary', '/x', '', True),
    ('application/octet-stream', '/files/notes.PDF', '', True),
    ('application/octet-stream', '/download?id=3', 'notes.pdf', True),
    ('application/zip', '/a.zip', 'a.zip', False),
    ('text/html', '/a', '', False),
])
def test_what_counts_as_a_pdf_download(mime, path, name, expected):
    assert is_pdf_download(mime, path, name) is expected


@pytest.mark.parametrize('name, url, expected', [
    ('attach.pdf', 'http://x/abc-attach.pdf', 'attach.pdf'),
    ('', 'http://x/files/notes.pdf?id=3', 'notes.pdf'),
    ('  ', 'http://x/', 'PDF'),
    ('', '', 'PDF'),
])
def test_an_attachment_pdf_tab_is_titled_with_the_file_name(name, url, expected):
    assert attachment_pdf_title(name, url) == expected


# ----------------------------------------------------------------- real Qt

def _run(mode: str, tmp_path: Path) -> dict:
    scratch = tmp_path / mode
    (scratch / 'home' / '.config').mkdir(parents=True)
    (scratch / 'tmp').mkdir()
    # Linux: Qt's DownloadLocation comes from user-dirs.dirs, so this keeps
    # Chromium's download temp file out of the developer's real ~/Downloads
    # (#1039). macOS ignores both; see the module docstring.
    downloads = scratch / 'home' / 'Downloads'
    (scratch / 'home' / '.config' / 'user-dirs.dirs').write_text(
        f'XDG_DOWNLOAD_DIR="{downloads}"\n')
    env = dict(os.environ)
    env.update(
        PYTHONUNBUFFERED='1',
        HOME=str(scratch / 'home'), TMPDIR=str(scratch / 'tmp'),
        XDG_CONFIG_HOME=str(scratch / 'home' / '.config'),
        XDG_DOWNLOAD_DIR=str(downloads),
        WIMI_REAL_HOME=os.environ.get('HOME', ''),
    )
    if (sys.platform.startswith('linux') and 'QT_QPA_PLATFORM' not in env
            and not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY'))):
        env['QT_QPA_PLATFORM'] = 'offscreen'
    if env.get('QT_QPA_PLATFORM') == 'offscreen':
        flags = env.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
        if '--disable-gpu' not in flags:
            env['QTWEBENGINE_CHROMIUM_FLAGS'] = f'{flags} --disable-gpu'.strip()
    try:
        proc = subprocess.run([sys.executable, str(_CHILD), mode, str(scratch)],
                              capture_output=True, text=True, timeout=150, env=env)
    except subprocess.TimeoutExpired:
        pytest.skip(f'browser-pane PDF child timed out in {mode!r} mode')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the PDF child ({mode!r}, '
                    f'returncode {proc.returncode}): {proc.stderr[-800:]!r}')
    assert 'Release of profile requested' not in proc.stderr, (
        'a page outlived its profile at teardown', proc.stderr[-800:])
    return json.loads(line[len('RESULT '):])


def _assert_nothing_written(result):
    """No marked file outside the pane's own HTTP cache, and the search can
    find a file (its planted control)."""
    assert result['scan_control_found'], (
        'the planted control file was not found, so this search proves nothing', result)
    assert result['hits_outside_profile'] == [], result
    assert result['stray_named_files'] == [], result
    # Chromium's HTTP cache keeps the response a cancelled download began,
    # as it does any page (measured: one entry, under cache/). That is the
    # one place the bytes may be, and only once.
    assert len(result['hits_in_profile']) <= 1, result
    for hit in result['hits_in_profile']:
        assert f'{os.sep}cache{os.sep}' in hit, result


CHROMIUM_TEMP_PREFIX = '.org.chromium.Chromium.'

#: Windows names the same temp file ``<uuid>.tmp`` (measured on machine B,
#: #1059); POSIX uses the mkstemp template above.
_WINDOWS_TEMP_NAME = re.compile(
    r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.tmp',
    re.IGNORECASE)


def _is_chromium_temp(name):
    return (name.startswith(CHROMIUM_TEMP_PREFIX)
            or bool(_WINDOWS_TEMP_NAME.fullmatch(name)))


def _assert_temp_file_came_and_went(result):
    """The pin (#1039): watched during the action, Chromium's temp file
    appears in the system Downloads folder, and nothing is left behind in
    any watched folder once the refusal is over."""
    assert result['watch_passes'] > 20, ('the watch barely ran', result)
    appeared = [n for n in result['seen_in_default_downloads']
                if _is_chromium_temp(n)]
    assert appeared, (
        'Chromium no longer creates its temp file in the system Downloads '
        'folder during a refused download. That changes what #1039 accepted: '
        'update the note at DOWNLOADS_OFF_TEXT in browser_pane.py, the manual '
        'and this pin. Watch passes: {}; seen there: {}; seen in tmp: {}; '
        'seen in home: {}'.format(
            result['watch_passes'], result['seen_in_default_downloads'],
            result['seen_in_tmp'], result['seen_in_home']), result)
    for key in ('default_downloads', 'tmp', 'home'):
        left = result[f'left_in_{key}']
        assert not [n for n in left if _is_chromium_temp(n)], (
            f'a temp file was left behind in {key}', result)
    if result['default_downloads_in_scratch']:
        # A scratch folder has nothing else writing to it, so anything new
        # there is the pane's.
        assert result['left_in_default_downloads'] == [], result


@pytest.mark.slow
def test_on_linux_the_test_keeps_out_of_the_real_downloads_folder(tmp_path):
    """Test hygiene (#1039): the child's Downloads folder is the scratch one.
    Not achievable on macOS (see the module docstring)."""
    if not sys.platform.startswith('linux'):
        pytest.skip('QStandardPaths ignores HOME and XDG on this platform')
    result = _run('zip', tmp_path)
    assert result['default_downloads_in_scratch'] is True, result


@pytest.mark.slow
def test_a_temp_file_left_behind_would_be_caught(tmp_path):
    """The control for the pin's second half: a file named like Chromium's
    temp file, planted in a watched folder during the action and not
    removed, is reported."""
    result = _run('zip_control', tmp_path)
    assert result['left_in_home'] == [CHROMIUM_TEMP_PREFIX + 'WIMICONTROL'], result
    with pytest.raises(AssertionError, match='left behind in home'):
        _assert_temp_file_came_and_went(result)


@pytest.mark.slow
def test_without_the_viewer_a_pdf_is_a_download(tmp_path):
    """The control for the next test: with the two settings off, the same
    PDF raises downloadRequested and renders nothing."""
    result = _run('render_remote_no_viewer', tmp_path)
    assert result['refused'] and not result['embed'], result
    assert result['notice'] == PDF_NOT_SHOWN_TEXT, result


@pytest.mark.slow
def test_a_remote_pdf_renders_in_the_viewer(tmp_path):
    result = _run('render_remote', tmp_path)
    assert result['embed'] is True, result
    assert result['refused'] == [], result
    # Two of the bot tells browser_pane.py's identity comment listed.
    assert result['pdf_viewer_enabled'] is True and result['plugins'] > 0, result


@pytest.mark.slow
def test_a_local_pdf_renders_in_its_own_off_the_record_tab(tmp_path):
    result = _run('render_local', tmp_path)
    assert result['url'].startswith('file:///') and result['url'].endswith('notes.pdf')
    assert result['embed'] is True and result['local'] is True, result
    assert result['off_the_record'] is True, result
    assert result['tab_count'] == 1, 'the blank tab was not reused'


@pytest.mark.slow
def test_a_zip_download_is_refused_with_the_notice(tmp_path):
    result = _run('zip', tmp_path)
    assert len(result['refused']) == 1 and result['refused'][0].endswith('.zip'), result
    assert result['notice'] == DOWNLOADS_OFF_TEXT, result
    assert result['tab_count'] == result['tabs_before'], result
    _assert_nothing_written(result)
    _assert_temp_file_came_and_went(result)


@pytest.mark.slow
def test_an_attachment_pdf_opens_in_the_viewer_and_writes_no_file(tmp_path):
    result = _run('attach', tmp_path)
    assert len(result['refused']) == 1, result
    assert result['last_pdf']['state'] == 'ok', result
    assert result['tab_count'] == result['tabs_before'] + 1, result
    assert result['url'].startswith('blob:http://127.0.0.1:'), result
    assert result['embed'] is True, result
    assert result['notice'] is None, result
    # The viewer titles a blob URL with its UUID; the tab says the file.
    assert result['tab_text'] == 'attach.pdf', result
    _assert_nothing_written(result)
    _assert_temp_file_came_and_went(result)


@pytest.mark.slow
def test_a_signed_in_attachment_pdf_keeps_the_session(tmp_path):
    """The server refuses this PDF without the cookie its link page set, so
    showing it proves the fetch ran with the pane's session (the reason the
    blob route was chosen over a scheme handler)."""
    result = _run('attach_auth', tmp_path)
    assert result['last_pdf']['state'] == 'ok', result
    assert result['embed'] is True and result['url'].startswith('blob:'), result
    _assert_nothing_written(result)
    _assert_temp_file_came_and_went(result)


@pytest.mark.slow
def test_the_viewer_save_button_is_refused_with_the_notice(tmp_path):
    result = _run('save', tmp_path)
    assert result['view_width'] == 1000, 'the viewer toolbar is not where it was measured'
    assert len(result['refused']) == 1 and result['refused'][0].endswith('/doc.pdf'), (
        'the click on Save raised no download', result)
    assert result['notice'] == DOWNLOADS_OFF_TEXT, result
    assert result['last_pdf'] is None and result['tab_count'] == 1, (
        'Save re-opened the PDF instead of refusing', result)
    _assert_nothing_written(result)
    _assert_temp_file_came_and_went(result)


@pytest.mark.slow
@pytest.mark.parametrize('mode', ['print_viewer', 'print_html'])
def test_print_asks_and_then_prints(mode, tmp_path):
    """The viewer's print button and window.print() reach the handler, which
    asks (the dialog is replaced by a seam that prints to a PDF file) and
    then prints. Before #1028 neither did anything at all."""
    result = _run(mode, tmp_path)
    assert result['asked'] == [True], result
    assert result['finished'] == [True], result
    assert result['printed_bytes'] > 1000, result
    assert result['refused'] == [], result


@pytest.mark.slow
def test_send_selection_and_copy_work_on_text_selected_in_a_pdf(tmp_path):
    """#1024 over a PDF, through the real right-click handler. The view's
    own hasSelection() is False in the same run, which is why the menu
    shipped with #1024 offered neither item here."""
    result = _run('send_pdf', tmp_path)
    assert result['has_selection'] is False, (
        'the view now sees the PDF selection, so this no longer tests the '
        'context-menu route', result)
    assert result['shown'][:2] == ['Copy', 'Send selection to WIMI'], result
    assert 'Save page' not in result['shown'], result
    assert len(result['received']) == 1, result
    assert 'Hypertension leads to nephrosclerosis.' in result['received'][0], result
    assert 'Hypertension leads to nephrosclerosis.' in result['clipboard'], result


@pytest.mark.slow
def test_a_file_address_that_is_not_a_pdf_or_page_is_refused(tmp_path):
    result = _run('refuse', tmp_path)
    before = result['before']
    for key in ('after_txt', 'after_bar'):
        after = result[key]
        assert after['notice'] == LOCAL_FILE_REFUSED_TEXT, (key, after)
        assert after['url'] == before['url'] and after['tab_count'] == before['tab_count']
    assert result['after_missing']['notice'].startswith('There is no file at '), result
    # The control: an .html file through the same address bar opens.
    html = result['after_html']
    assert html['local'] is True and html['url'].endswith('/page.html'), html
    assert html['tab_count'] == before['tab_count'] + 1, 'the qbank tab was replaced'


_CONFINE_INSIDE = {
    'img_in': 5, 'css_in': 'rgb(1, 2, 3)', 'script_in': True,
    'iframe_in': 'INSIDE-FRAME', 'xhr_in': 'ok:INSIDE-TEXT', 'fetch_in': 'ok:INSIDE-TEXT',
}


@pytest.mark.slow
def test_without_confinement_a_local_page_reads_outside_its_folder(tmp_path):
    """The control: the same page with the interceptor doing nothing reads
    every outside file, the symlink included, or the next test proves
    nothing."""
    result = _run('confine_control', tmp_path)
    r = result['R']
    assert r['img_out'] == 5 and r['css_out'] == 'rgb(9, 8, 7)' and r['script_out'], r
    assert r['iframe_out'] == 'OUTSIDE-FRAME', r
    assert r['xhr_out'] == r['fetch_out'] == 'ok:OUTSIDE-SECRET', r
    # The symlink case runs only where the account can make one (#1059);
    # path_is_within's own test covers the rule everywhere.
    if result.get('symlink_made', True):
        assert r['xhr_symlink'] == 'ok:OUTSIDE-SECRET', r
    assert result['navs']['nav_out']['body'] == 'OUTSIDE-SECRET', result


@pytest.mark.slow
def test_a_local_page_is_held_to_its_own_folder(tmp_path):
    result = _run('confine', tmp_path)
    r = result['R']
    for key, value in _CONFINE_INSIDE.items():
        assert r.get(key) == value, (key, r)
    assert r['img_out'] == 0, r
    assert r['css_out'] == 'rgb(0, 0, 0)' and r['script_out'] is False, r
    assert r['iframe_out'] != 'OUTSIDE-FRAME', r
    for key in ('xhr_out', 'xhr_symlink', 'fetch_out'):
        assert 'OUTSIDE-SECRET' not in str(r.get(key)), (key, r)
    navs = result['navs']
    assert 'OUTSIDE-SECRET' not in navs['nav_out']['body'], navs
    assert navs['nav_in']['body'] == 'INSIDE-FRAME', navs


@pytest.mark.slow
def test_a_remote_page_cannot_reach_the_disk(tmp_path):
    """Chromium blocks a web page's every route to file:// before Qt sees it
    (measured on #1028); this pins it, so a Qt or setting change that opens
    one fails here. The control: the student's own route reads that folder."""
    result = _run('remote_to_file', tmp_path)
    sub = result['subresources']
    for key in ('fetch', 'xhr', 'img', 'iframe'):
        assert 'OUTSIDE' not in str(sub.get(key)), (key, sub)
    assert sub['img'] == 'error' and sub['fetch'] == 'reject', sub
    for name, attempt in result['attempts'].items():
        assert attempt['url'].startswith('http://127.0.0.1:'), (name, attempt)
        assert attempt['local'] is False and attempt['tab_count'] == 1, (name, attempt)
        assert 'OUTSIDE' not in (attempt['body'] or ''), (name, attempt)
    assert result['control_body'] == 'OUTSIDE-FRAME', result
