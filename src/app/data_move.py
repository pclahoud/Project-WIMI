"""Move a built WIMI's data from beside the program to the per-user folder
(#1259 Wave 0). No Qt here; ``app.data_startup`` has the windows.

The rule is **copy, check, then switch, and never delete**:

1. every database is locked for the whole move, so nothing can write to it;
2. the folder is copied into a staging folder next to its final place;
3. every database's rows and every other file's bytes are compared;
4. one rename makes the copy WIMI's data;
5. the old folder is renamed, with a README in it, and kept.

A failure before step 4 raises :class:`MoveFailed` with a sentence for the
student, removes the staging folder and leaves the old folder as it was, so
WIMI can go on using it. (Closing a locked database folds its ``-wal`` file
into it, as quitting WIMI does. No row changes.) A failure after step 4 can
only be about tidying the old folder, and never undoes the move.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

DATA_DIR = 'app_data'
MASTER_DB = 'users.db'
MOVED_NAME = 'app_data-moved-to-WIMI-user-folder'
README_NAME = 'README.txt'
RECORD_NAME = 'moved-from.json'
FRESH_NAME = 'started-fresh.json'
LOCK_NAME = 'wimi.lock'
STAGING_PREFIX = 'moving-'

#: Not copied: Chromium's cache and a scratch folder. Both are remade.
SKIPPED = frozenset({'browser_pane/cache', 'browser_pane/image_fetch', LOCK_NAME})

#: Free space wanted beyond the size of the folder.
SPACE_MARGIN = 200 * 1024 * 1024

_CHUNK = 1024 * 1024
Progress = Callable[[int, int], None]


class MoveFailed(Exception):
    """The move did not happen. ``str()`` finishes "could not move it because"."""


class FolderInUse(MoveFailed):
    """The move did not happen because another program has a database open.

    Startup must not open the old folder then: that program is most likely an
    older WIMI, and a newer one opening the same profiles would migrate them
    under it (owner, 2026-12-17: refuse to start instead).
    """


@dataclass
class MoveRecord:
    """What a move did: shown once afterwards, and kept for Settings."""
    when: str
    moved_from: str
    moved_to: str
    old_folder_now: str
    old_folder_renamed: bool
    databases: int = 0
    rows: int = 0
    files: int = 0
    links: int = 0
    skipped: List[str] = field(default_factory=list)


# -- Finding the old folder ---------------------------------------------------

def holds_data(app_data: Path) -> bool:
    """Is this a WIMI data folder? A folder macOS will not let us read says no."""
    try:
        return (Path(app_data) / MASTER_DB).is_file()
    except OSError:
        return False


def old_data_candidates(program: Path, home: Path,
                        applications: Path = Path('/Applications'),
                        platform: str = sys.platform) -> Iterator[Path]:
    """Where an older build may have left ``app_data``, in order.

    Beside the program, then on macOS the places the zip was unpacked to or
    dragged to. Lazy, because looking in Downloads can make macOS ask the
    student for permission, and an earlier match means it need not.
    """
    if '/AppTranslocation/' not in str(program):
        yield Path(program) / DATA_DIR
    if platform == 'darwin':
        for place in (Path(home) / 'Downloads', Path(applications)):
            yield place / DATA_DIR
            yield place / 'WIMI' / DATA_DIR


def find_old_data(candidates: Iterator[Path], root: Path) -> Optional[Path]:
    own = Path(root) / DATA_DIR
    for candidate in candidates:
        if candidate != own and holds_data(candidate):
            return candidate
    return None


def chosen_data_folder(picked: Path, root: Path) -> Path:
    """The data folder in what the student picked, or :class:`ValueError`
    with a sentence. They may pick the WIMI folder or ``app_data`` itself."""
    picked = Path(picked)
    for candidate in (picked / DATA_DIR, picked):
        if holds_data(candidate):
            if _inside(candidate, Path(root)):
                raise ValueError("That is the folder this WIMI uses already. "
                                 "Choose the folder your old WIMI was in.")
            return candidate
    raise ValueError(
        f"There is no WIMI data in “{picked.name or picked}”. Choose the folder "
        "that holds your old WIMI application and a folder called app_data.")


def _inside(path: Path, folder: Path) -> bool:
    try:
        return Path(os.path.realpath(path)).is_relative_to(os.path.realpath(folder))
    except OSError:
        return False


# -- What was decided before --------------------------------------------------

def started_fresh(root: Path) -> bool:
    return (Path(root) / FRESH_NAME).is_file()


def record_started_fresh(root: Path) -> None:
    _write_json(Path(root) / FRESH_NAME,
                {'when': datetime.now().isoformat(timespec='seconds')})


def read_record(root: Path) -> Optional[MoveRecord]:
    try:
        data = json.loads((Path(root) / RECORD_NAME).read_text(encoding='utf-8'))
        return MoveRecord(**data)
    except (OSError, ValueError, TypeError):
        return None


def _write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n',
                    encoding='utf-8')


# -- One WIMI per folder ------------------------------------------------------

class FolderLock:
    """An advisory lock held for the life of the process.

    The operating system drops it when the process ends, however it ends, so
    a crash never leaves a student locked out.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._file = None

    def acquire(self) -> bool:
        """False only when another WIMI holds it. A disk that cannot lock
        (some network shares) must not stop WIMI opening."""
        try:
            handle = open(self.path, 'a+b')
        except OSError:
            return True
        try:
            if sys.platform == 'win32':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            return exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK,
                                     errno.EWOULDBLOCK)
        self._file = handle
        return True

    def release(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


# -- The move -----------------------------------------------------------------

def remove_stale_staging(root: Path) -> None:
    """Staging left by a move that was killed. Only ever our own copy, and
    only called while holding the root's lock."""
    for entry in Path(root).glob(STAGING_PREFIX + '*'):
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(_os(entry), ignore_errors=True)


def move_data(source: Path, root: Path,
              progress: Optional[Progress] = None) -> MoveRecord:
    """Move ``source`` (an ``app_data`` folder) to ``root/app_data``."""
    source, root = Path(source), Path(root)
    final = root / DATA_DIR
    report = progress or (lambda done, total: None)
    staging = root / f'{STAGING_PREFIX}{datetime.now():%Y%m%d%H%M%S}'
    locked: List[Tuple[Path, sqlite3.Connection]] = []
    try:
        databases = _databases(source)
        for rel in databases:
            locked.append((rel, _lock_database(source / rel)))
        plain = list(_plain_entries(source, databases))
        total = _size(source, databases, plain)
        _check_space(root, total)

        record = MoveRecord(
            when=datetime.now().isoformat(timespec='seconds'),
            moved_from=str(source), moved_to=str(final),
            old_folder_now=str(source), old_folder_renamed=False,
            skipped=sorted(s for s in SKIPPED
                           if s != LOCK_NAME and (source / s).exists()))
        meter = _Meter(report, total * 2)
        os.makedirs(_os(staging))
        for rel, conn in locked:
            record.rows += _copy_database(conn, source / rel, staging / rel)
            record.databases += 1
            meter.add(2 * _file_size(source / rel))
        for rel, kind in plain:
            if kind == 'dir':
                os.makedirs(_os(staging / rel), exist_ok=True)
                shutil.copystat(_os(source / rel), _os(staging / rel))
            elif kind == 'link':
                _copy_link(source, rel, staging, final)
                record.links += 1
            else:
                _copy_file(source / rel, staging / rel, meter)
                record.files += 1
        _check_device_id(source, staging, locked)

        _clear_the_way(final)
        _write_json(root / RECORD_NAME, asdict(record))
        try:
            os.rename(_os(staging), _os(final))
        except OSError:
            (root / RECORD_NAME).unlink(missing_ok=True)
            raise
    except MoveFailed:
        raise
    except sqlite3.Error as exc:
        raise MoveFailed(f"a database could not be copied ({exc}).") from exc
    except OSError as exc:
        raise MoveFailed(_os_reason(exc)) from exc
    finally:
        # Before the rename below: Windows will not rename a folder that
        # holds an open file.
        for _rel, conn in locked:
            _unlock(conn)
        if staging.exists():
            shutil.rmtree(_os(staging), ignore_errors=True)

    _retire_old_folder(source, record)
    try:
        _write_json(root / RECORD_NAME, asdict(record))
    except OSError:
        pass
    report(1, 1)
    return record


def _databases(source: Path) -> List[Path]:
    """WIMI's own databases, relative to ``source``. ``archive/`` is not here:
    a damaged old archive must not stop the move, so it is copied as files."""
    found = [Path(MASTER_DB)]
    users = source / 'users'
    if users.is_dir():
        found += sorted(p.relative_to(source) for p in users.glob('*.db')
                        if p.is_file() and not p.is_symlink())
    return found


def _lock_database(path: Path) -> sqlite3.Connection:
    """Open ``path`` so that nothing else can have it open.

    In WAL mode ``BEGIN EXCLUSIVE`` alone only keeps other writers out, and an
    old WIMI sitting idle would go on to write into the renamed folder.
    ``locking_mode=EXCLUSIVE`` needs the lock every open connection holds, so
    it fails while any other program has the file open (measured). That lock
    outlives the transaction, which has to end here: ``backup()`` answers
    "locked" to a source inside its own write transaction, and Python retries
    that for ever.
    """
    conn = sqlite3.connect(str(path), timeout=2, isolation_level=None,
                           check_same_thread=False)
    try:
        conn.execute('PRAGMA locking_mode=EXCLUSIVE')
        conn.execute('BEGIN EXCLUSIVE')
        conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
        conn.execute('ROLLBACK')
    except sqlite3.OperationalError as exc:
        conn.close()
        if 'locked' in str(exc) or 'busy' in str(exc):
            raise FolderInUse(
                "another program is using it. Quit any older WIMI that is "
                "open, and any app connected to it, such as Claude.") from exc
        raise
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _unlock(conn: sqlite3.Connection) -> None:
    try:
        if conn.in_transaction:
            conn.execute('ROLLBACK')
    except sqlite3.Error:
        pass
    conn.close()


def _row_counts(conn: sqlite3.Connection) -> dict:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {n: conn.execute(
        'SELECT count(*) FROM "{}"'.format(n.replace('"', '""'))).fetchone()[0]
        for n in names}


def _copy_database(conn: sqlite3.Connection, source: Path, dest: Path) -> int:
    """Copy through the locked connection, so committed work still in the
    ``-wal`` comes too (#155), and check the copy. Returns its row count."""
    os.makedirs(_os(dest.parent), exist_ok=True)
    copy = sqlite3.connect(str(dest))
    try:
        conn.backup(copy)
    finally:
        copy.close()
    copy = sqlite3.connect(str(dest))
    try:
        state = copy.execute('PRAGMA integrity_check').fetchone()[0]
        if state != 'ok':
            raise MoveFailed(f"the copy of {source.name} did not pass its check.")
        counts = _row_counts(copy)
    finally:
        copy.close()
    if counts != _row_counts(conn):
        raise MoveFailed(f"the copy of {source.name} was not complete.")
    shutil.copymode(_os(source), _os(dest))
    return sum(counts.values())


def _check_device_id(source, staging, locked) -> None:
    """This computer's identity must survive: settings and stored keys are
    filed under it."""
    query = "SELECT setting_value FROM app_settings WHERE setting_key = 'device.id'"

    def read(conn):
        try:
            return conn.execute(query).fetchone()
        except sqlite3.OperationalError:
            return None
    copy = sqlite3.connect(str(staging / MASTER_DB))
    try:
        same = read(copy) == read(dict(locked)[Path(MASTER_DB)])
    finally:
        copy.close()
    if not same:
        raise MoveFailed("this computer's identity was not copied correctly.")


def _plain_entries(source: Path, databases: List[Path]) -> Iterator[Tuple[Path, str]]:
    """Everything that is not one of WIMI's databases: ``(path, kind)``,
    folders before what is in them."""
    taken = {str(rel) + suffix for rel in databases
             for suffix in ('', '-wal', '-shm', '-journal')}

    def fail(exc):
        raise exc
    for here, dirs, files in os.walk(_os(source), onerror=fail):
        base = Path(os.path.relpath(here, _os(source)))
        for name in sorted(dirs):
            rel = base / name
            if os.path.islink(os.path.join(here, name)):
                yield rel, 'link'
            elif rel.as_posix() not in SKIPPED:
                yield rel, 'dir'
        dirs[:] = [d for d in dirs if (base / d).as_posix() not in SKIPPED
                   and not os.path.islink(os.path.join(here, d))]
        for name in sorted(files):
            rel, full = base / name, os.path.join(here, name)
            if str(rel) in taken or rel.as_posix() in SKIPPED:
                continue
            if os.path.islink(full):
                yield rel, 'link'
            elif os.path.isfile(full):      # not a socket or a pipe
                yield rel, 'file'


def _copy_file(source: Path, dest: Path, meter: '_Meter') -> None:
    read = hashlib.sha256()
    with open(_os(source), 'rb') as src, open(_os(dest), 'wb') as out:
        while chunk := src.read(_CHUNK):
            read.update(chunk)
            out.write(chunk)
            meter.add(len(chunk))
    shutil.copystat(_os(source), _os(dest))
    if _sha256(dest, meter) != read.hexdigest():
        raise MoveFailed(f"the copy of {source.name} did not match the original.")


def _sha256(path: Path, meter: '_Meter') -> str:
    digest = hashlib.sha256()
    with open(_os(path), 'rb') as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            meter.add(len(chunk))
    return digest.hexdigest()


def _copy_link(source: Path, rel: Path, staging: Path, final: Path) -> None:
    """Keep a link a link. One that names a place inside the old folder is
    pointed at the same place in the new one, or it would dangle."""
    target = os.readlink(_os(source / rel))
    if os.path.isabs(target):
        try:
            target = str(final / Path(target).relative_to(source))
        except ValueError:
            pass
    os.symlink(target, _os(staging / rel),
               target_is_directory=os.path.isdir(_os(source / rel)))


def _size(source: Path, databases: List[Path], plain) -> int:
    return (sum(_file_size(source / rel) for rel in databases)
            + sum(_file_size(source / rel) for rel, kind in plain if kind == 'file'))


def _file_size(path: Path) -> int:
    return os.lstat(_os(path)).st_size


def _check_space(root: Path, needed: int) -> None:
    free = shutil.disk_usage(root).free
    if free < needed + SPACE_MARGIN:
        raise MoveFailed(
            f"there is not enough free space: it needs about "
            f"{_human(needed + SPACE_MARGIN)} and {_human(free)} is free.")


def _clear_the_way(final: Path) -> None:
    """``final`` holds no ``users.db`` (the caller looked). An empty folder
    goes; anything else is kept under another name."""
    if not final.exists():
        return
    if holds_data(final):
        raise MoveFailed("the new folder already holds WIMI data.")
    try:
        final.rmdir()
    except OSError:
        final.rename(final.with_name(f'{DATA_DIR}-before-move-{time.time_ns()}'))


def _retire_old_folder(source: Path, record: MoveRecord) -> None:
    """Rename the old folder, so an old WIMI opened by habit cannot go on
    writing there, and leave a note. Nothing here may undo the move."""
    folder = source
    if source.name == DATA_DIR:
        target, n = source.with_name(MOVED_NAME), 2
        while target.exists():
            target, n = source.with_name(f'{MOVED_NAME}-{n}'), n + 1
        for attempt in range(3):
            try:
                source.rename(target)
            except OSError:
                time.sleep(0.2 * (attempt + 1))
            else:
                folder = target
                record.old_folder_renamed = True
                break
    record.old_folder_now = str(folder)
    try:
        (folder / README_NAME).write_text(_readme(record), encoding='utf-8')
    except OSError:
        pass


def _readme(record: MoveRecord) -> str:
    return (
        "WIMI moved your data\n"
        "====================\n\n"
        f"On {record.when[:10]} WIMI copied everything in this folder to:\n\n"
        f"    {record.moved_to}\n\n"
        "It checked the copy and uses that folder from now on. This folder is\n"
        "the old one. Nothing in it was deleted and WIMI no longer reads it.\n"
        "When you are sure your work is all there, you can delete it.\n\n"
        "To go back to this folder\n"
        "-------------------------\n"
        "Work done after the move is only in the new folder. Export each\n"
        "profile from Settings first (Profile, Export profile).\n\n"
        "1. Quit WIMI.\n"
        f"2. Rename this folder to {DATA_DIR}.\n"
        "3. Open your old copy of WIMI, the one beside this folder.\n")


class _Meter:
    def __init__(self, report: Progress, total: int):
        self._report, self._total, self._done = report, max(total, 1), 0

    def add(self, amount: int) -> None:
        self._done = min(self._done + amount, self._total)
        self._report(self._done, self._total)


def _os(path: Path) -> str:
    """The path for the operating system. On Windows, the long form: the
    assistant engines' trees can pass 260 characters."""
    text = str(path)
    if sys.platform == 'win32' and not text.startswith('\\\\'):
        return '\\\\?\\' + os.path.abspath(text)
    return text


def _human(size: int) -> str:
    return f'{size / 1e9:.1f} GB' if size >= 1e9 else f'{size / 1e6:.0f} MB'


def _os_reason(exc: OSError) -> str:
    if exc.errno == errno.ENOSPC:
        return "the disk is full."
    name = Path(exc.filename).name if isinstance(exc.filename, str) else ''
    detail = exc.strerror or str(exc)
    return f"{name}: {detail}." if name else f"{detail}."
