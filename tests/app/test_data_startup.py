"""#1259 Wave 0: which folder a launch opens, and what it asks first."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app import data_folder, data_move, data_startup
from app.data_startup import StartupWindows, prepare

pytestmark = pytest.mark.unit
SRC = Path(data_folder.__file__).resolve().parents[1]


class Answers(StartupWindows):
    def __init__(self, answer=None, move=None):
        super().__init__()
        self.answer, self._move = answer, move
        self.said, self.asked, self.moves = [], 0, []

    def say(self, title, text):
        self.said.append((title, text))

    def ask_for_old_folder(self, root):
        self.asked += 1
        return self.answer

    def move(self, old, root):
        self.moves.append(old)
        if self._move:
            raise self._move
        return data_move.move_data(old, root)


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """A release WIMI.app in ``tmp_path/prog``, a scratch home, and no look
    at the real /Applications."""
    if sys.platform == 'win32':
        pytest.skip('pretends to be a Mac; the lock would need fcntl')
    home, program = tmp_path / 'home', tmp_path / 'prog'
    home.mkdir()
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    # Where a bundle finds the migrations' SQL.
    monkeypatch.setattr(sys, '_MEIPASS', str(SRC), raising=False)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(sys, 'executable',
                        str(program / 'WIMI.app' / 'Contents' / 'MacOS' / 'WIMI'))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    real = data_move.old_data_candidates
    monkeypatch.setattr(data_move, 'old_data_candidates',
                        lambda p, h: real(p, h, tmp_path / 'Applications'))
    return tmp_path


def seed(folder: Path) -> Path:
    from database import MasterDatabase
    MasterDatabase(data_dir=folder, error_logger=None).close()
    return folder


def run(windows, **kw):
    got = prepare(windows=windows, **kw)
    if got is None:
        return None
    got.lock.release()
    return got.app_data_dir


# -- The rule -----------------------------------------------------------------

def test_the_root_on_each_platform(monkeypatch, tmp_path):
    repo = Path(data_folder.__file__).resolve().parents[2]
    assert data_folder.user_data_root() == repo
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(sys, 'platform', 'darwin')
    support = tmp_path / 'Library' / 'Application Support'
    assert data_folder.user_data_root() == support / 'WIMI'
    assert data_folder.resolve_app_data_dir() == support / 'WIMI' / 'app_data'
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'L'))
    assert data_folder.user_data_root() == tmp_path / 'L' / 'WIMI'
    monkeypatch.delenv('LOCALAPPDATA')
    assert data_folder.user_data_root() == tmp_path / 'AppData' / 'Local' / 'WIMI'


def test_a_test_build_never_shares_or_looks_for_a_students_data(frozen, monkeypatch):
    seed(frozen / 'prog' / 'app_data')
    monkeypatch.setattr(sys, '_wimi_test_build', True, raising=False)
    windows = Answers()
    folder = run(windows)
    assert folder.parent.name == 'WIMI-test'
    assert not windows.moves and not windows.asked


# -- A launch -----------------------------------------------------------------

def test_old_data_beside_the_program_moves_without_a_question(frozen):
    old = seed(frozen / 'prog' / 'app_data')
    windows = Answers()
    folder = run(windows)
    assert folder == data_folder.user_data_root() / 'app_data'
    assert windows.moves == [old] and not windows.asked
    title, text = windows.said[0]
    assert title == 'Your data has moved'
    assert str(folder) in text and data_move.MOVED_NAME in text
    assert 'Nothing was deleted' in text
    again = Answers()
    assert run(again) == folder
    assert not again.said and not again.moves, 'the notice shows once'


def test_start_fresh_is_remembered(frozen):
    windows = Answers(StartupWindows.FRESH)
    folder = run(windows)
    assert folder.is_dir() and windows.asked == 1
    seed(frozen / 'home' / 'Downloads' / 'app_data')
    again = Answers()
    assert run(again) == folder and not again.asked and not again.moves


def test_closing_the_question_opens_nothing_and_asks_again(frozen):
    assert run(Answers(None)) is None
    root = data_folder.user_data_root()
    assert not (root / 'app_data').exists()
    windows = Answers(StartupWindows.FRESH)
    run(windows)
    assert windows.asked == 1


def test_a_chosen_folder_is_moved(frozen):
    old = seed(frozen / 'Documents' / 'WIMI' / 'app_data')
    folder = run(Answers(old))
    assert data_move.holds_data(folder) and not old.exists()


def test_a_failed_move_opens_the_old_folder_and_says_why(frozen):
    old = seed(frozen / 'prog' / 'app_data')
    windows = Answers(move=data_move.MoveFailed('the disk is full.'))
    assert run(windows) == old
    title, text = windows.said[0]
    assert title == 'Your data has not moved'
    assert str(old) in text and 'because the disk is full.' in text
    again = Answers()
    assert data_move.holds_data(run(again)) and again.moves == [old]


def test_a_folder_another_program_holds_is_not_opened(frozen):
    """An older WIMI holding the old folder: refuse, never open it (#1298)."""
    old = seed(frozen / 'prog' / 'app_data')
    windows = Answers(move=data_move.FolderInUse(
        'another program is using it. Quit any older WIMI that is open.'))
    assert run(windows) is None
    title, text = windows.said[0]
    assert title == 'Close the other WIMI first'
    assert str(old) in text and 'another program is using it' in text
    assert data_move.holds_data(old)
    again = Answers()
    assert data_move.holds_data(run(again)) and again.moves == [old]


def test_the_lock_refusal_is_a_folder_in_use():
    assert issubclass(data_move.FolderInUse, data_move.MoveFailed)
    import inspect
    assert 'raise FolderInUse(' in inspect.getsource(data_move)


def test_a_second_wimi_is_refused(frozen):
    first = prepare(windows=Answers(StartupWindows.FRESH))
    windows = Answers()
    assert prepare(windows=windows) is None
    assert windows.said[0][0] == 'WIMI is already open'
    first.lock.release()


def test_app_data_dir_is_an_answer_already(frozen):
    seed(frozen / 'prog' / 'app_data')
    windows = Answers()
    assert run(windows, app_data_override=str(frozen / 'mine')) == frozen / 'mine'
    assert not windows.moves and not windows.asked


def test_staging_left_by_a_killed_move_is_cleared(frozen):
    root = data_folder.user_data_root()
    (root / 'moving-20260101000000' / 'users').mkdir(parents=True)
    run(Answers(StartupWindows.FRESH))
    assert not list(root.glob('moving-*'))


def test_a_folder_that_cannot_be_made_is_a_sentence(frozen):
    (frozen / 'home' / 'Library').write_text('a file in the way')
    windows = Answers()
    assert prepare(windows=windows) is None
    assert windows.said[0][0] == 'WIMI cannot open its data folder'


# -- Settings -----------------------------------------------------------------

def test_settings_reads_the_folder_and_the_move(frozen):
    import json
    from app.bridge import DatabaseBridge
    from database import MasterDatabase
    seed(frozen / 'prog' / 'app_data')
    folder = run(Answers())
    for where, moved in ((folder, True), (frozen / 'other', False)):
        master = MasterDatabase(data_dir=where, error_logger=None)
        try:
            bridge = DatabaseBridge(master_db=master, user_db=None)
            data = json.loads(bridge.getDataFolder())['data']
        finally:
            master.close()
        assert data['path'] == str(where)
        assert bool(data.get('moved')) is moved
        if moved:
            assert data['moved']['old_folder_renamed'] is True
