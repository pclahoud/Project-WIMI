"""An image on the question bank page goes onto an entry (#1153 Wave 5).

``docs/planning/ASSISTANT_IMAGES_PLAN.md`` section 7 and Wave 5. Owner
(#1153, 2026-11-28): an assistant may copy an ``<img>`` on the pane's page,
fetched with the pane's own session; answer 2 on the plan (2026-12-01): when
the site refuses the in-page fetch, the pane's own download fetches it, and
every other download is still refused; comment 15753: a run that records
metadata only refuses it; comment 15782: such an image, and only such an
image, says "Copied from the question bank by the assistant. Check it."

The real-Qt half (``_bank_image_child.py``) runs the actual pane, screen
driver and panel server against three local HTTP servers (the bank, which
sends its images only with its session cookie; another site with no CORS;
a CDN with ``Access-Control-Allow-Origin: *``), and watches the system
Downloads folder and WIMI's own image_fetch folder while it acts. The rest
drives the two tools with a stand-in driver.

Run with: pytest tests/app/test_bank_page_images.py --no-cov -v
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.assistant.actions import ACTION_TOOLS, finished_action, playful_words
from app.assistant.conversation import (
    PAGE_READ_TOOLS, Conversation, bank_read_notice, superseded_line,
)
from app.browser_pane import page_image_bytes, page_image_refusal
from database import MasterDatabase, UserDatabase
from database.proposal_ops_content import COPIED_WORDS_LABEL
from mcp_server import build_server
from mcp_tools._paging import MAX_REPLY_BYTES
from mcp_tools.context import ServedProfile, ServerContext, stdio_context
from mcp_tools.images import PANE_TOOL_NAMES, TOOL_NAMES, images_reply

from tests.app._mcp_seed import call, calls, seed_profile, surface_in_memory

_CHILD = Path(__file__).parent / '_bank_image_child.py'


def png_bytes(width=24, height=16) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', (width, height), (120, 30, 30)).save(out, format='PNG')
    return out.getvalue()


# -- real Qt ---------------------------------------------------------------------

def _run(mode: str, tmp_path: Path) -> dict:
    scratch = tmp_path / mode
    (scratch / 'home' / '.config').mkdir(parents=True)
    (scratch / 'tmp').mkdir()
    downloads = scratch / 'home' / 'Downloads'
    (scratch / 'home' / '.config' / 'user-dirs.dirs').write_text(
        f'XDG_DOWNLOAD_DIR="{downloads}"\n')
    env = dict(os.environ)
    env.update(PYTHONUNBUFFERED='1', HOME=str(scratch / 'home'), TMPDIR=str(scratch / 'tmp'),
               XDG_CONFIG_HOME=str(scratch / 'home' / '.config'),
               XDG_DOWNLOAD_DIR=str(downloads))
    if (sys.platform.startswith('linux') and 'QT_QPA_PLATFORM' not in env
            and not (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY'))):
        env['QT_QPA_PLATFORM'] = 'offscreen'
    if env.get('QT_QPA_PLATFORM') == 'offscreen':
        flags = env.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
        if '--disable-gpu' not in flags:
            env['QTWEBENGINE_CHROMIUM_FLAGS'] = f'{flags} --disable-gpu'.strip()
    try:
        proc = subprocess.run([sys.executable, str(_CHILD), mode, str(scratch)],
                              capture_output=True, text=True, timeout=300, env=env)
    except subprocess.TimeoutExpired:
        pytest.skip(f'bank image child timed out in {mode!r} mode')
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith('RESULT ')), None)
    if line is None:
        pytest.skip(f'QtWebEngine would not start for the bank image child ({mode!r}, '
                    f'returncode {proc.returncode}): {proc.stderr[-1500:]!r}')
    return json.loads(line[len('RESULT '):])


@pytest.fixture(scope='module')
def copied(tmp_path_factory):
    return _run('on', tmp_path_factory.mktemp('bank-images'))


@pytest.mark.slow
def test_the_list_names_each_visible_image_without_its_query(copied):
    listed = copied['list']
    assert listed['host'] == '127.0.0.1' and listed['title'] == 'Question 7', listed
    alts = [i['alt'] for i in listed['items']]
    assert alts == ['ECG strip', 'Tiny', 'Chosen', 'Other site', 'From the CDN',
                    'Refused', 'Huge'], alts  # the hidden one is not listed
    first = listed['items'][0]
    assert first['ref'].startswith('i') and first['path'] == '/ecg.png', first
    assert 'SECRET123' not in json.dumps(listed), 'the query string reached the reply'
    assert listed['items'][1]['path'] == 'data:', listed['items'][1]


@pytest.mark.slow
def test_a_same_origin_image_is_copied_with_the_banks_own_session(copied):
    """The bank answers its images only to its session cookie, so a copy at
    all proves the pane's session was used. The reply carries no bytes."""
    reply = copied['same']
    assert reply['status'] == 'applied', reply
    assert reply['via'] == 'page' and reply['host'] == '127.0.0.1', reply
    assert reply['image']['mime_type'] == 'image/png', reply
    assert len(json.dumps(reply)) < MAX_REPLY_BYTES
    shas = [m['sha'] for m in copied['media']]
    assert copied['expected']['same'] in shas, copied['media']


@pytest.mark.slow
def test_a_data_image_and_the_srcset_choice_are_copied(copied):
    assert copied['data']['status'] == 'applied', copied['data']
    assert copied['set']['status'] == 'applied', copied['set']
    shas = [m['sha'] for m in copied['media']]
    assert copied['expected']['data'] in shas
    # currentSrc, the picture the page shows, not the src fallback.
    assert copied['expected']['set'] in shas
    assert copied['expected']['fallback'] not in shas


@pytest.mark.slow
def test_another_sites_image_without_cors_comes_through_the_panes_download(copied):
    """Owner's answer 2: the in-page fetch is refused (no CORS header), so
    the pane's own download fetches it, written only into WIMI's own folder
    and deleted at once; nothing is left in the Downloads folder."""
    reply = copied['cross']
    assert reply['status'] == 'applied' and reply['via'] == 'download', reply
    assert copied['expected']['cross'] in [m['sha'] for m in copied['media']]
    assert any(u.endswith('/cross.png') for u in copied['accepted_image_downloads'])
    assert copied['watch_passes'] > 20, copied
    assert copied['seen']['image_fetch'], 'the fallback never used WIMI\'s own folder'
    assert copied['left'] == {'downloads': [], 'image_fetch': []}, copied['left']


@pytest.mark.slow
def test_a_cdn_that_allows_any_origin_is_fetched_in_the_page(copied):
    """``Access-Control-Allow-Origin: *`` refuses a credentialed fetch; the
    second, uncredentialed try in the page gets it (measured, Qt 6.11)."""
    reply = copied['cdn']
    assert reply['status'] == 'applied' and reply['via'] == 'page', reply


@pytest.mark.slow
def test_a_site_that_refuses_both_ways_copies_nothing(copied):
    assert copied['refused']['code'] == 'image_blocked', copied['refused']


@pytest.mark.slow
def test_an_image_over_the_cap_is_refused_in_the_page(copied):
    assert copied['big']['code'] == 'too_large', copied['big']
    assert '10 MB' in copied['big']['error']


@pytest.mark.slow
def test_what_is_not_a_visible_image_is_refused(copied):
    assert copied['not_image']['code'] == 'not_an_image', copied['not_image']
    assert copied['hidden']['code'] == 'not_found', copied['hidden']


@pytest.mark.slow
def test_a_ref_from_an_older_list_is_stale(copied):
    assert copied['stale']['code'] == 'stale_ref', copied['stale']


@pytest.mark.slow
def test_a_download_the_page_starts_is_still_refused_with_the_notice(copied):
    from app.browser_pane import DOWNLOADS_OFF_TEXT
    assert any(u.endswith('/file.bin') for u in copied['page_download_refused']), copied
    assert copied['notice'] == DOWNLOADS_OFF_TEXT
    assert not any(u.endswith('/file.bin') for u in copied['accepted_image_downloads'])


@pytest.mark.slow
def test_only_the_five_copies_were_stored_and_each_bubble_says_copied(copied):
    assert len(copied['media']) == 5, copied['media']
    assert len([n for n in copied['media_files'] if '_thumb' not in n]) == 5, \
        copied['media_files']
    assert copied['bubble_notes'] == [COPIED_WORDS_LABEL], copied['bubble_notes']


@pytest.mark.slow
def test_with_the_switches_off_nothing_reaches_the_page(tmp_path):
    result = _run('off', tmp_path)
    assert result['list']['code'] == 'bank_read_off', result['list']
    assert result['copy']['code'] == 'browser_control_off', result['copy']
    assert result['scripts'] == 0, result
    assert result['media'] == [] and result['media_files'] == [], result


# -- the tools with a stand-in driver ----------------------------------------------

class FakeDriver:
    """Answers the two pane calls as the controller would, and counts them."""

    def __init__(self, data=None, refusal=None):
        from app.browser_control import BrowserConfirmations
        self.confirmations = BrowserConfirmations()
        self.data = data if data is not None else png_bytes()
        self.refusal = refusal
        self.calls = []

    def read_bank_page(self, timeout=None):
        """A run's question reads the page first (#1198)."""
        self.calls.append(('read',))
        return {'ok': True, 'host': 'bank.example', 'title': 'Q1', 'text': 'Q1'}

    def list_bank_images(self, timeout=None):
        self.calls.append(('list',))
        return {'ok': True, 'host': 'bank.example', 'title': 'Q1', 'total': 1,
                'items': [{'ref': 'i1-1', 'alt': 'ECG', 'width': 24, 'height': 16,
                           'host': 'bank.example', 'path': '/ecg.png', 'in_view': True}]}

    def fetch_bank_image(self, args, timeout=None):
        self.calls.append(('fetch', dict(args)))
        if self.refusal:
            return {'ok': False, 'code': self.refusal, 'message': 'no'}
        return {'ok': True, 'host': 'bank.example', 'title': 'Q1', 'name': 'ecg.png',
                'alt': 'ECG', 'data': self.data, 'via': 'page'}


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / 'data'
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, 'pia')
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username,
                       device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True, bank_page_read_enabled=True,
                                   browser_control_enabled=True)
    finally:
        gui.close()
    return {'data': data, 'profile': profile, 'device_id': device_id,
            'media_dir': data / 'media' / f'user_{profile.user_id}_{profile.username}'}


def _gui(folder):
    p = folder['profile']
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder['device_id'])


def _server(folder, driver, *, loop_run=None, transport='panel'):
    from app.assistant.client import panel_context
    from app.assistant.media_release import media_op
    from app.media_manager import MediaManager
    from database.proposal_ops_media import media_dir_for, set_media_dir_resolver
    p = folder['profile']
    served = ServedProfile(p.user_id, p.username, p.db_path, folder['device_id'],
                           'open_in_wimi')

    def apply(proposal_id, _who):
        db = _gui(folder)
        try:
            return db.apply_direct(proposal_id)
        finally:
            db.close()

    def media(action, args):
        db = _gui(folder)
        try:
            manager = MediaManager(base_path=folder['data'], user_id=p.user_id,
                                   username=p.username)
            return media_op(db, manager, action, args)
        finally:
            db.close()

    set_media_dir_resolver(media_dir_for(folder['data']))
    if transport == 'panel':
        ctx = panel_context(app_data_dir=folder['data'], profile_resolver=lambda: served,
                            student_messages=lambda: [], screen=lambda: driver,
                            dev_tools=False, apply=apply, media=media, loop_run=loop_run)
    else:
        ctx = ServerContext(app_data_dir=folder['data'], profile_resolver=lambda: served,
                            transport='in-app', screen=lambda: driver, dev_tools=False,
                            apply=apply, media=media)
    return build_server(ctx)


def _scope(folder, mode):
    from mcp_tools.context import LoopRunScope
    gui = _gui(folder)
    try:
        run = gui.create_loop_run("Log it.", session_id=folder['profile'].session_id,
                                  collect_mode=mode)
        batch = gui.create_assistant_batch('panel', title='Run')['id']
        gui.set_loop_run_batch(run['id'], batch)
    finally:
        gui.close()
    return LoopRunScope(run['id'], batch, folder['profile'].session_id, mode)


def _files(folder):
    d = folder['media_dir']
    return sorted(f.name for f in d.iterdir()) if d.exists() else []


def test_stdio_does_not_list_the_pane_tools_and_every_window_does(folder, tmp_path):
    stdio = asyncio.run(surface_in_memory(build_server(stdio_context(folder['data']))))
    assert not set(PANE_TOOL_NAMES) & set(stdio['tools'])
    assert set(TOOL_NAMES) <= set(stdio['tools'])
    for transport in ('panel', 'in-app'):
        tools = asyncio.run(surface_in_memory(_server(folder, FakeDriver(),
                                                      transport=transport)))['tools']
        assert set(PANE_TOOL_NAMES) <= set(tools), (transport, tools)


def test_a_copy_is_added_at_once_and_labelled_copied_from_the_bank(folder):
    entry = folder['profile'].entry_ids[0]
    driver = FakeDriver()
    reply = call(_server(folder, driver), 'add_bank_image_to_entry',
                 {'ref': 'i1-1', 'entry_id': entry})
    assert reply['status'] == 'applied', reply
    assert reply['host'] == 'bank.example' and reply['via'] == 'page', reply
    assert driver.calls == [('fetch', {'ref': 'i1-1'})]
    db = _gui(folder)
    try:
        row = db.fetchone("SELECT payload_json FROM assistant_proposals WHERE id = ?",
                          (reply['proposal_id'],))
        assert json.loads(row['payload_json'])['source'] == {'kind': 'page',
                                                             'host': 'bank.example'}
        card = db._describe(db._proposal_row(reply['proposal_id']))
        labels = [f['label'] for f in card['fields']]
        assert f'Image. {COPIED_WORDS_LABEL}' in labels, labels
        mapping = reply['result']['mapping_id']
        marks = db.get_assistant_marks('entry_media', [mapping])
        assert [m.get('note') for m in marks] == [COPIED_WORDS_LABEL], marks
    finally:
        db.close()


def test_an_image_an_app_sends_carries_no_bank_label(folder):
    """Owner, comment 15782: only an image from the bank page is labelled."""
    entry = folder['profile'].entry_ids[0]
    reply = call(_server(folder, FakeDriver()), 'add_image_to_entry',
                 {'entry_id': entry,
                  'data_base64': base64.b64encode(png_bytes()).decode('ascii')})
    assert reply['status'] == 'applied', reply
    db = _gui(folder)
    try:
        labels = [f['label'] for f in
                  db._describe(db._proposal_row(reply['proposal_id']))['fields']]
        assert 'Image' in labels and not any(COPIED_WORDS_LABEL in x for x in labels)
        marks = db.get_assistant_marks('entry_media', [reply['result']['mapping_id']])
        assert marks and all('note' not in m for m in marks), marks
    finally:
        db.close()


@pytest.mark.parametrize('switch,code', [
    ('mcp_write_enabled', 'writes_off'),
    ('browser_control_enabled', 'browser_control_off'),
])
def test_with_a_switch_off_the_page_is_never_asked(folder, switch, code):
    db = _gui(folder)
    try:
        db.update_device_settings(**{switch: False})
    finally:
        db.close()
    driver = FakeDriver()
    reply = call(_server(folder, driver), 'add_bank_image_to_entry',
                 {'ref': 'i1-1', 'entry_id': folder['profile'].entry_ids[0]})
    assert reply['code'] == code, reply
    assert driver.calls == [] and _files(folder) == []


def test_the_list_needs_the_reading_switch(folder):
    db = _gui(folder)
    try:
        db.update_device_settings(bank_page_read_enabled=False)
    finally:
        db.close()
    driver = FakeDriver()
    reply = call(_server(folder, driver), 'bank_list_images')
    assert reply['code'] == 'bank_read_off' and driver.calls == [], reply


def test_an_unknown_entry_or_two_targets_never_reach_the_page(folder):
    driver = FakeDriver()
    server = _server(folder, driver)
    assert call(server, 'add_bank_image_to_entry',
                {'ref': 'i1-1', 'entry_id': 999999})['code'] == 'proposal_refused'
    assert call(server, 'add_bank_image_to_entry',
                {'ref': 'i1-1', 'selector': 'img',
                 'entry_id': folder['profile'].entry_ids[0]})['code'] == 'one_target'
    assert driver.calls == [] and _files(folder) == []


def test_a_metadata_only_run_refuses_a_bank_image_before_the_page(folder):
    """Owner, #1153 comment 15753: "Treat images like text"."""
    driver = FakeDriver()
    reply = call(_server(folder, driver, loop_run=_scope(folder, 'metadata')),
                 'add_bank_image_to_entry',
                 {'ref': 'i1-1', 'entry_id': folder['profile'].entry_ids[0]})
    assert reply['code'] == 'metadata_only', reply
    assert driver.calls == [] and _files(folder) == []


def test_a_run_that_copies_text_may_copy_a_bank_image(folder):
    p = folder['profile']
    scope = _scope(folder, 'with_text')
    driver = FakeDriver()
    server = _server(folder, driver, loop_run=scope)
    add = ('add_bank_image_to_entry', {'ref': 'i1-1', 'entry_id': p.entry_ids[0]})
    # #1198: not before this question has read the page; nothing is fetched.
    early = call(server, *add)
    assert early['code'] == 'read_first', early
    assert driver.calls == [] and _files(folder) == []
    _read, reply = calls(server, ('read_bank_page', {}), add)
    assert reply['status'] == 'applied', reply
    assert reply['batch_id'] == scope.batch_id


def test_a_refused_fetch_or_bytes_that_are_not_an_image_store_nothing(folder):
    entry = folder['profile'].entry_ids[0]
    reply = call(_server(folder, FakeDriver(refusal='stale_ref')),
                 'add_bank_image_to_entry', {'ref': 'i1-1', 'entry_id': entry})
    assert reply['code'] == 'stale_ref', reply
    reply = call(_server(folder, FakeDriver(data=b'<html>sign in</html>')),
                 'add_bank_image_to_entry', {'ref': 'i1-1', 'entry_id': entry})
    assert reply['code'].startswith('image_'), reply
    assert _files(folder) == []


def test_an_outside_clients_copy_is_a_line_on_the_activity_bar(folder):
    from app.outside_activity import OutsideActivity
    driver = FakeDriver()
    driver.outside = OutsideActivity()
    server = _server(folder, driver, transport='in-app')
    listed = call(server, 'bank_list_images')
    assert listed['items'][0]['ref'] == 'i1-1'
    reply = call(server, 'add_bank_image_to_entry',
                 {'ref': 'i1-1', 'entry_id': folder['profile'].entry_ids[0]})
    assert reply['status'] == 'applied', reply
    lines = [line['text'] for line in driver.outside.lines()]
    assert lines == ['WIMI listed the images on the page at bank.example',
                     'WIMI copied an image from bank.example to an entry'], lines


# -- which download is WIMI's own (owner's answer 2) --------------------------------

class _Signal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)


class _Url:
    def __init__(self, text):
        self.text = text

    def toString(self):  # noqa: N802 (Qt casing)
        return self.text


class FakeDownload:
    def __init__(self, url, page, save=False):
        self._url, self._page, self._save = url, page, save
        self.accepted = False
        self.directory = self.name = None
        self.receivedBytesChanged = _Signal()
        self.totalBytesChanged = _Signal()
        self.isFinishedChanged = _Signal()

    def isSavePageDownload(self):  # noqa: N802
        return self._save

    def url(self):
        return _Url(self._url)

    def page(self):
        return self._page

    def setDownloadDirectory(self, d):  # noqa: N802
        self.directory = d

    def setDownloadFileName(self, n):  # noqa: N802
        self.name = n

    def accept(self):
        self.accepted = True


def test_only_the_download_wimi_started_is_kept_and_only_once(tmp_path):
    """A download is WIMI's own only when its address AND its page match an
    image fetch waiting for it, and only the first such one: a download the
    page starts for another address, from another page, a save of the page,
    or a second one for the same address is not claimed (so it is refused,
    as every other download is)."""
    from app.browser_pane import BrowserPaneController

    class Pane:
        _claim_image_download = BrowserPaneController._claim_image_download
        _image_download_dir = BrowserPaneController._image_download_dir

        def __init__(self):
            self._profile_dir = tmp_path
            self._image_downloads = {}
            self.accepted_image_downloads = []

    pane, ours, theirs = Pane(), object(), object()
    url = 'https://cdn.example/q/ecg.png'
    pane._image_downloads[url] = [{'token': 'abc', 'page': ours, 'found': {},
                                   'reply': lambda r: None, 'claimed': False}]
    for other in (FakeDownload('https://cdn.example/q/other.png', ours),
                  FakeDownload(url, theirs), FakeDownload(url, ours, save=True)):
        assert pane._claim_image_download(other) is False
        assert not other.accepted
    mine = FakeDownload(url, ours)
    assert pane._claim_image_download(mine) is True
    assert mine.accepted and mine.name == 'abc.part'
    assert Path(mine.directory) == tmp_path / 'image_fetch'
    again = FakeDownload(url, ours)
    assert pane._claim_image_download(again) is False and not again.accepted
    assert pane.accepted_image_downloads == [url]


# -- pure pieces -------------------------------------------------------------------

def test_the_chat_lines_name_the_host_only():
    listed = json.dumps({'kind': 'bank_images', 'host': 'bank.example', 'items': []})
    copied = json.dumps({'status': 'applied', 'proposal_id': 4, 'host': 'bank.example'})
    assert bank_read_notice('bank_list_images', listed, False) == \
        'WIMI listed the images on the page at bank.example'
    assert bank_read_notice('add_bank_image_to_entry', copied, False) == \
        'WIMI copied an image from bank.example to an entry'
    assert bank_read_notice('add_bank_image_to_entry',
                            json.dumps({'error': 'x', 'code': 'stale_ref'}), False) is None
    assert bank_read_notice('add_bank_image_to_entry', copied, True) is None


def test_the_action_rows_and_words():
    """The list is a row; the copy files a change, so the panel draws its
    notice and then its change line, as for every other image added."""
    assert 'bank_list_images' in ACTION_TOOLS
    assert 'add_bank_image_to_entry' not in ACTION_TOOLS
    row = finished_action('bank_list_images', {}, json.dumps(
        {'host': 'b.example', 'total': 3, 'items': [{}, {}]}), False)['action']
    assert (row['verb'], row['target'], row['result']) == \
        ('List images', 'b.example', '3 images, listing 2')
    assert finished_action('add_bank_image_to_entry', {}, '{}', False) == {}
    assert playful_words('add_bank_image_to_entry', {}) == 'Fetching a picture from the page'


def test_the_image_list_is_a_page_read_and_is_trimmed_like_one():
    assert 'bank_list_images' in PAGE_READ_TOOLS
    line = superseded_line('bank_list_images', json.dumps({'host': 'b.example'}), 4)
    assert line == '[image list of b.example at step 4, superseded]'
    conv = Conversation()
    conv.add_user('copy the ECG')
    conv.add_assistant('', [{'id': 'c', 'name': 'bank_list_images', 'arguments': {}}])
    conv.add_tool_result('c', 'bank_list_images', '{}')
    assert conv.touched_bank_page()


def test_the_list_reply_stays_under_the_cap():
    items = [{'ref': f'i1-{n}', 'alt': 'x' * 80, 'width': 1, 'height': 1,
              'host': 'h' * 200, 'path': '/' + 'p' * 199, 'in_view': True}
             for n in range(100)]
    out = images_reply({'host': 'b', 'title': 't', 'total': 100, 'items': items})
    assert len(json.dumps(out, indent=2).encode()) <= MAX_REPLY_BYTES
    assert out['listed'] == len(out['items']) < 100
    assert images_reply({'items': items, 'total': 100}, limit=3)['listed'] == 3


def test_the_pages_data_url_is_decoded_and_anything_else_is_refused():
    data = png_bytes()
    url = 'data:image/png;base64,' + base64.b64encode(data).decode()
    assert page_image_bytes(url) == data
    assert page_image_bytes('data:image/png,raw') is None
    assert page_image_bytes('http://x/y.png') is None
    assert page_image_bytes(None) is None
    assert '403' in page_image_refusal('image_http', status=403)
