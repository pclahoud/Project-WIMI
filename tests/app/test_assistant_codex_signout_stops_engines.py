"""#1232: *Sign this computer out* empties the computer's Codex folder even
while an app-server is running on it.

On Windows a running ``codex app-server`` holds its SQLite files open
(``state_5``, ``logs_2``, ``thread_history_1``…), a file another process
holds open cannot be deleted, and ``rmtree(ignore_errors=True)`` hid that:
machine B found 18 files left behind. So WIMI now stops every app-server it
has running on that folder first, retries the removal, and reports (and
later removes) whatever is still there.

A held file only fails to delete on Windows, so here the hold is simulated:
``shutil.rmtree`` refuses a file while a fake app-server "holds" it, the way
Windows does, and the fake lets go when WIMI stops it. The stop itself is
also run for real against the scripted app-server on its own event loop.

No real sign-in, no real ``codex``, nothing contacts OpenAI.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import threading
from pathlib import Path

import pytest

from app.assistant import engine_signin as es
from app.assistant.engine_install import CODEX
from app.assistant.engine_signin import EngineLaunch
from app.assistant.engines import chatgpt_plan as cp
from app.assistant.engines.codex_scripted import ScriptedAppServer
from tests.app._engine_fakes import fake_keystore

pytestmark = pytest.mark.unit

DEVICE = "device-1"
STATE_FILES = ("state_5.sqlite", "state_5.sqlite-wal", "logs_2.sqlite", "logs_2.sqlite-wal")


def _ctx(tmp_path, uuid="uuid-a", *, system="windows"):
    return es.SignInContext(
        app_data_dir=tmp_path / "app_data", profile_uuid=uuid, device_id=DEVICE,
        keystore=fake_keystore()[0], system=system, home=tmp_path / "home",
        env={"HOME": str(tmp_path / "home")}, keychain_has=lambda service: False,
        runner=lambda args, env: 0)


def _computer_with_state(tmp_path) -> Path:
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    for name in STATE_FILES:
        (computer / name).write_text("state")
    return computer


class _Hold:
    """Windows' rule for an open file, simulated: ``rmtree`` deletes what it
    can and raises on what a running app-server holds."""

    def __init__(self, monkeypatch, held):
        self.held = set(held)
        self.attempts = 0
        real = shutil.rmtree

        def rmtree(path, *args, **kwargs):
            assert not kwargs.get("ignore_errors"), "#1232: never silently"
            self.attempts += 1
            path = Path(path)
            if not self.held:
                return real(path)
            for p in sorted(path.rglob("*"), reverse=True):
                if p.is_dir():
                    if not any(p.iterdir()):
                        p.rmdir()
                elif p.name not in self.held:
                    p.unlink()
            raise PermissionError(32, "being used by another process")
        monkeypatch.setattr(es.shutil, "rmtree", rmtree)


def _stops(monkeypatch, hold=None):
    """Record every stop WIMI asks for; a stop lets go of the held files."""
    calls = []

    def stop(home, **kwargs):
        calls.append((home, Path(home, "auth.json").exists()))
        if hold is not None:
            hold.held.clear()
        return 1
    monkeypatch.setattr(cp, "stop_codex_sessions", stop)
    return calls


def test_the_computers_app_servers_are_stopped_before_its_folder_is_emptied(
        tmp_path, monkeypatch):
    computer = _computer_with_state(tmp_path)
    hold = _Hold(monkeypatch, STATE_FILES)
    calls = _stops(monkeypatch, hold)
    ctx = _ctx(tmp_path)
    es.choose_computer(ctx, CODEX)
    left = []
    assert es.sign_out_computer(ctx, CODEX, confirmed=True, left_behind=left) is True
    # Stopped first, while the sign-in was still there to log out with.
    assert calls and calls[0] == (str(computer), True)
    assert left == []
    assert not computer.exists()


def test_files_still_held_are_reported_never_hidden(tmp_path, monkeypatch):
    """The control: when nothing lets go, the removal is retried and what is
    left is named (relative, never read) instead of swallowed."""
    computer = _computer_with_state(tmp_path)
    hold = _Hold(monkeypatch, STATE_FILES[:2])
    _stops(monkeypatch)  # stopping lets go of nothing here
    monkeypatch.setattr(es.time, "sleep", lambda s: None)
    ctx = _ctx(tmp_path)
    left = []
    assert es.sign_out_computer(ctx, CODEX, confirmed=True, left_behind=left) is True
    assert left == sorted(STATE_FILES[:2])
    assert hold.attempts == es.CLEAR_ATTEMPTS
    assert not (computer / "auth.json").exists(), "the sign-in itself is gone either way"


def test_the_next_computer_sign_in_removes_what_was_left(tmp_path, monkeypatch):
    computer = _computer_with_state(tmp_path)
    (computer / "auth.json").unlink()  # signed out, state left behind
    calls = _stops(monkeypatch)
    started = []

    class Flow:
        def __init__(self, *args, **kwargs):
            started.append(args)

        def start(self):
            return self
    monkeypatch.setattr(es, "SignInFlow", Flow)
    es.start_sign_in(_ctx(tmp_path), CODEX, "/fake/codex", "computer")
    assert calls == [(str(computer), False)]
    assert computer.is_dir() and list(computer.iterdir()) == []
    assert started


def test_a_sign_in_over_files_still_in_use_is_refused(tmp_path, monkeypatch):
    computer = _computer_with_state(tmp_path)
    (computer / "auth.json").unlink()
    _Hold(monkeypatch, STATE_FILES[:1])
    _stops(monkeypatch)
    monkeypatch.setattr(es.time, "sleep", lambda s: None)
    with pytest.raises(es.SignInError):
        es.start_sign_in(_ctx(tmp_path), CODEX, "/fake/codex", "computer")


def test_a_profiles_own_sign_out_stops_its_app_servers(tmp_path, monkeypatch):
    calls = _stops(monkeypatch)
    ctx = _ctx(tmp_path, system="linux")
    own = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX)
    own.mkdir(parents=True)
    (own / "auth.json").write_text('{"fake": "own"}')
    es._write_choice(ctx, CODEX, es.CHOICE_PROFILE)
    assert es.sign_out_profile(ctx, CODEX) is True
    assert calls == [(str(own), True)]


# -- the stop itself, on a real event loop ---------------------------------------------

class _LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


def _launch(home: Path, cwd: Path) -> EngineLaunch:
    return EngineLaunch("codex", "scripted-codex", {"CODEX_HOME": str(home)}, str(home),
                        str(cwd), None, "wimi", {"args": []})


def test_stop_codex_sessions_closes_every_app_server_on_that_folder(tmp_path):
    ours = tmp_path / "assistant_engines" / "computer" / DEVICE / "codex"
    other = tmp_path / "assistant_engines" / "profiles" / "u2" / "codex"
    for folder in (ours, other):
        folder.mkdir(parents=True)
    runner = _LoopThread()
    try:
        sessions = []
        for home in (ours, ours, other):
            session = cp.CodexSession(ScriptedAppServer(), (), str(home))
            runner.run(session.open(_launch(home, tmp_path)))
            sessions.append(session)
        assert all(s.alive for s in sessions)

        assert cp.stop_codex_sessions(str(ours)) == 2
        assert [s.alive for s in sessions] == [False, False, True]
        assert cp.stop_codex_sessions(str(ours)) == 0, "a stopped one is forgotten"
        assert cp.stop_codex_sessions(str(tmp_path / "elsewhere")) == 0

        runner.run(sessions[2].aclose())
        assert cp.stop_codex_sessions(str(other)) == 0
    finally:
        runner.close()


def test_the_bridge_says_when_files_were_left(tmp_path, monkeypatch):
    from tests.app.test_bridge_assistant_engines import World
    world = World(tmp_path)
    try:
        world.bridge._engine_test_overrides["system"] = "windows"
        data_dir = world.bridge._engines_data_dir()
        computer = es.computer_dir(data_dir, world.master.get_device_id(), CODEX)
        computer.mkdir(parents=True)
        (computer / "auth.json").write_text('{"fake": "computer"}')
        (computer / "state_5.sqlite").write_text("state")
        _Hold(monkeypatch, ["state_5.sqlite"])
        _stops(monkeypatch)
        monkeypatch.setattr(es.time, "sleep", lambda s: None)
        data = world.ok("signOutAssistantEngineComputer", "codex", True)
        assert data["left_behind"] == 1
        assert data["notice"] == es.LEFT_BEHIND_SENTENCE
        assert "state_5" not in json.dumps(data), "names never leave Python"
    finally:
        world.close()
