"""#1259 Wave 0: moving the data folder, and what a failure leaves behind.

Every test passes its own folders in. None may reach the real
``~/Library/Application Support/WIMI`` or ``/Applications/WIMI``.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app import data_move
from app.data_move import MoveFailed, move_data
from database import MasterDatabase, UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def old(tmp_path):
    """An ``app_data`` as an older WIMI leaves it, with two profiles."""
    folder = tmp_path / 'Old WIMI' / 'app_data'
    master = MasterDatabase(data_dir=folder, error_logger=None)
    for name in ('alice', 'bob'):
        user = master.create_user(username=name, display_name=name)
        uid = getattr(user, 'id', user)
        db = UserDatabase(db_path=master.ensure_user_database(uid), user_id=uid,
                          username=name, device_id=master.get_device_id())
        db.create_exam_context(exam_name=f'{name} exam')
        db.close()
    master.close()
    (folder / 'media' / 'user_1_alice').mkdir(parents=True)
    (folder / 'media' / 'user_1_alice' / 'a.png').write_bytes(os.urandom(3000))
    (folder / 'plugins' / 'empty').mkdir(parents=True)
    (folder / 'browser_pane' / 'cache').mkdir(parents=True)
    (folder / 'browser_pane' / 'cache' / 'junk').write_bytes(b'x' * 100)
    (folder / 'browser_pane' / 'storage').mkdir()
    (folder / 'browser_pane' / 'storage' / 'Cookies').write_bytes(b'cookie')
    tool = folder / 'assistant_engines' / 'tool'
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\n')
    tool.chmod(0o755)
    return folder


@pytest.fixture
def root(tmp_path):
    path = tmp_path / 'Application Support' / 'WIMI'
    path.mkdir(parents=True)
    return path


def rows(folder: Path) -> dict:
    out = {}
    for path in [folder / 'users.db', *sorted((folder / 'users').glob('*.db'))]:
        conn = sqlite3.connect(path)
        out[path.name] = list(conn.iterdump())
        conn.close()
    return out


def files(folder: Path) -> dict:
    """Every path but the databases, whose ``-wal`` a lock may fold in."""
    return {p.relative_to(folder).as_posix():
            hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else 'dir'
            for p in folder.rglob('*') if '.db' not in p.name}


def assert_not_moved(old, root, before):
    assert old.is_dir()
    assert (rows(old), files(old)) == before
    assert not (root / 'app_data' / 'users.db').exists()
    assert not list(root.glob('moving-*')), 'staging left behind'
    assert data_move.read_record(root) is None


# -- The move -----------------------------------------------------------------

def test_everything_arrives_and_the_old_folder_is_kept(old, root):
    before, contents = rows(old), files(old)
    record = move_data(old, root)
    new = root / 'app_data'

    assert rows(new) == before
    kept = {k: v for k, v in contents.items() if not k.startswith('browser_pane/cache')}
    assert files(new) == kept
    assert record.skipped == ['browser_pane/cache']
    assert record.databases == 3 and record.rows > 0

    renamed = old.with_name(data_move.MOVED_NAME)
    assert not old.exists(), 'an old WIMI would go on writing there'
    assert rows(renamed) == before
    readme = (renamed / 'README.txt').read_text(encoding='utf-8')
    assert str(new) in readme and 'Nothing in it was deleted' in readme
    assert data_move.read_record(root) == record
    assert record.old_folder_renamed and record.old_folder_now == str(renamed)


def test_the_device_id_is_kept_and_the_profiles_open(old, root):
    master = MasterDatabase(data_dir=old, error_logger=None)
    device = master.get_device_id()
    master.close()
    move_data(old, root)
    master = MasterDatabase(data_dir=root / 'app_data', error_logger=None)
    try:
        assert master.get_device_id() == device
        for user in master.get_all_users():
            db = UserDatabase(db_path=master.ensure_user_database(user.id),
                              user_id=user.id, username=user.username,
                              device_id=device)
            try:
                assert [e.exam_name for e in db.get_all_exam_contexts()] \
                    == [f'{user.username} exam']
            finally:
                db.close()
    finally:
        master.close()


def test_work_still_in_the_wal_comes_too(old, root):
    """#155's hazard: after a crash the newest rows are only in ``-wal``."""
    path = old / 'users.db'
    subprocess.run([sys.executable, '-c', (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1])\n"
        "c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute('CREATE TABLE late(x)')\n"
        "c.execute(\"INSERT INTO late VALUES ('newest')\")\n"
        "c.commit()\n"
        "os._exit(0)\n"), str(path)], check=True)
    assert (old / 'users.db-wal').stat().st_size > 0, 'the case was not set up'
    move_data(old, root)
    conn = sqlite3.connect(root / 'app_data' / 'users.db')
    assert conn.execute('SELECT x FROM late').fetchall() == [('newest',)]
    conn.close()


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX modes and links')
def test_modes_and_links_survive(old, root, tmp_path):
    engines = old / 'assistant_engines'
    outside = tmp_path / 'outside'
    outside.write_text('mine')
    (engines / 'relative').symlink_to('tool')
    (engines / 'inside').symlink_to(engines / 'tool')
    (engines / 'outside').symlink_to(outside)
    (engines / 'folder').symlink_to(old / 'plugins')
    (engines / 'dangling').symlink_to('nowhere')
    move_data(old, root)
    new = root / 'app_data' / 'assistant_engines'
    assert os.access(new / 'tool', os.X_OK)
    assert os.readlink(new / 'relative') == 'tool'
    assert os.readlink(new / 'inside') == str(new / 'tool')
    assert os.readlink(new / 'outside') == str(outside)
    assert (new / 'folder').is_symlink() and (new / 'folder').is_dir()
    assert os.readlink(new / 'dangling') == 'nowhere'


def test_a_damaged_archived_profile_does_not_stop_the_move(old, root):
    (old / 'archive' / 'gone.db').write_bytes(b'not a database')
    move_data(old, root)
    assert (root / 'app_data' / 'archive' / 'gone.db').read_bytes() == b'not a database'


def test_something_in_the_way_is_kept(old, root):
    (root / 'app_data').mkdir()
    (root / 'app_data' / 'note.txt').write_text('keep')
    move_data(old, root)
    aside, = root.glob('app_data-before-move-*')
    assert (aside / 'note.txt').read_text() == 'keep'


def test_progress_reaches_the_end(old, root):
    seen = []
    move_data(old, root, lambda done, total: seen.append(done / total))
    assert seen == sorted(seen) and seen[-1] == 1


# -- Failures: the student is never half-moved --------------------------------

def _fail_space(mp):
    import collections
    usage = collections.namedtuple('usage', 'total used free')
    mp.setattr(data_move.shutil, 'disk_usage', lambda p: usage(10, 9, 1))


def _fail_copy(mp):
    def full(*a):
        raise OSError(28, 'No space left on device', 'a.png')
    mp.setattr(data_move, '_copy_file', full)


def _fail_rows(mp):
    real, calls = data_move._row_counts, []

    def short(conn):
        calls.append(1)
        counts = real(conn)
        return {**counts, 'users': -1} if len(calls) == 1 else counts
    mp.setattr(data_move, '_row_counts', short)


def _fail_hash(mp):
    mp.setattr(data_move, '_sha256', lambda path, meter: 'different')


def _fail_device(mp):
    real = data_move._copy_database

    def copy(conn, source, dest):
        n = real(conn, source, dest)
        if dest.name == 'users.db':
            c = sqlite3.connect(dest)
            c.execute("UPDATE app_settings SET setting_value = 'other' "
                      "WHERE setting_key = 'device.id'")
            c.commit()
            c.close()
        return n
    mp.setattr(data_move, '_copy_database', copy)


def _fail_switch(mp):
    real = os.rename

    def refuse(src, dst, **kw):
        if os.path.basename(str(src)).startswith('moving-'):
            raise PermissionError(13, 'Permission denied', str(src))
        return real(src, dst, **kw)
    mp.setattr(data_move.os, 'rename', refuse)


@pytest.mark.parametrize('plant, says', [
    (_fail_space, 'not enough free space'),
    (_fail_copy, 'the disk is full'),
    (_fail_rows, 'was not complete'),
    (_fail_hash, 'did not match'),
    (_fail_device, 'identity'),
    (_fail_switch, 'Permission denied'),
])
def test_a_failure_leaves_the_old_folder_in_use(old, root, monkeypatch, plant, says):
    before = rows(old), files(old)
    with monkeypatch.context() as mp:
        plant(mp)
        with pytest.raises(MoveFailed) as exc:
            move_data(old, root)
    assert says in str(exc.value)
    assert_not_moved(old, root, before)
    move_data(old, root)        # the next launch tries again
    assert rows(root / 'app_data') == before[0]


@pytest.mark.parametrize('which', ['users.db', 'users'])
@pytest.mark.parametrize('mode', ['rw', 'ro'])
def test_an_idle_program_holding_a_database_stops_the_move(old, root, which, mode):
    """An old WIMI left open, or an app's MCP server (read-only). Moving
    under it would leave its later work in the old folder."""
    path = old / which if which == 'users.db' else sorted((old / 'users').glob('*.db'))[-1]
    before = rows(old), files(old)
    holder = subprocess.Popen([sys.executable, '-c', (
        "import sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1], uri=True)\n"
        "c.execute('SELECT count(*) FROM sqlite_master').fetchone()\n"
        "print('open', flush=True)\n"
        "sys.stdin.read()\n"), f'{path.as_uri()}?mode={mode}'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        holder.stdout.readline()
        with pytest.raises(MoveFailed, match='another program is using it'):
            move_data(old, root)
    finally:
        holder.stdin.close()
        holder.wait()
        holder.stdout.close()
    assert_not_moved(old, root, before)


def test_an_old_folder_that_cannot_be_renamed_does_not_undo_the_move(old, root, monkeypatch):
    real = Path.rename

    def refuse(self, target):
        if self == old:
            raise PermissionError(13, 'in use')
        return real(self, target)
    monkeypatch.setattr(Path, 'rename', refuse)
    monkeypatch.setattr(data_move.time, 'sleep', lambda s: None)
    record = move_data(old, root)
    assert (root / 'app_data' / 'users.db').is_file() and old.is_dir()
    assert not record.old_folder_renamed and record.old_folder_now == str(old)
    assert (old / 'README.txt').is_file()


def test_the_lock_is_held_for_the_whole_copy(old, root, monkeypatch):
    """Nobody may open a database between its copy and the switch."""
    real, tried = data_move._check_device_id, []

    def check(source, staging, locked):
        for path in [old / 'users.db', *(old / 'users').glob('*.db')]:
            conn = sqlite3.connect(path, timeout=0)
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
            conn.close()
            tried.append(path)
        return real(source, staging, locked)
    monkeypatch.setattr(data_move, '_check_device_id', check)
    move_data(old, root)
    assert len(tried) == 3


# -- Finding and choosing -----------------------------------------------------

def _make(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / 'users.db').write_bytes(b'')
    return folder


def test_the_search_order(tmp_path):
    program, home, apps = (tmp_path / n for n in ('prog', 'home', 'apps'))
    places = [program, home / 'Downloads', home / 'Downloads' / 'WIMI', apps,
              apps / 'WIMI']

    def search():
        return list(data_move.old_data_candidates(program, home, apps, 'darwin'))
    assert search() == [p / 'app_data' for p in places]
    for place in reversed(places):
        made = _make(place / 'app_data')
        assert data_move.find_old_data(iter(search()), tmp_path / 'new') == made


def test_windows_looks_only_beside_the_program(tmp_path):
    assert list(data_move.old_data_candidates(
        tmp_path, tmp_path, tmp_path, 'win32')) == [tmp_path / 'app_data']


def test_a_translocated_app_is_not_searched_beside(tmp_path):
    program = tmp_path / 'AppTranslocation' / 'X' / 'd'
    found = list(data_move.old_data_candidates(program, tmp_path, tmp_path, 'darwin'))
    assert not any('AppTranslocation' in str(p) for p in found)


def test_a_folder_we_may_not_read_holds_nothing(monkeypatch, tmp_path):
    def denied(self):
        raise PermissionError(1, 'Operation not permitted')
    monkeypatch.setattr(Path, 'is_file', denied)
    assert data_move.holds_data(tmp_path) is False


def test_choosing_the_folder(tmp_path, root):
    data = _make(tmp_path / 'Mine' / 'app_data')
    assert data_move.chosen_data_folder(tmp_path / 'Mine', root) == data
    assert data_move.chosen_data_folder(data, root) == data
    with pytest.raises(ValueError, match='no WIMI data'):
        data_move.chosen_data_folder(tmp_path, root)
    _make(root / 'app_data')
    with pytest.raises(ValueError, match='uses already'):
        data_move.chosen_data_folder(root, root)


def test_the_lock_keeps_a_second_wimi_out(tmp_path):
    path = tmp_path / 'wimi.lock'
    first, second = data_move.FolderLock(path), data_move.FolderLock(path)
    assert first.acquire() and not second.acquire()
    first.release()
    assert second.acquire()
    second.release()
