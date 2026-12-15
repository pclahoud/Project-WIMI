"""The sign-in a profile reuses must survive the engine rewriting it (#1219),
and *Sign this computer out* must reach every profile that used it (#1220).

Fake homes, fake credential files and a key store on a dict. No file here
holds a real sign-in, and nothing contacts Anthropic or OpenAI. A "turn" is
simulated by doing to the credential file what each engine does to it:
Claude Code writes a new ``.credentials.json`` in its config folder and
renames it into place (measured on Windows machine B, 2026-12-12: the
profile's file was new, with link count 1, and the student's kept its old
time).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.assistant import engine_signin as es
from app.assistant.engine_install import CLAUDE, CODEX
from tests.app._engine_fakes import FAKE_TOKEN, fake_keystore

DEVICE = "device-1"
SYSTEMS = ["windows", "linux"]  # a hard link and a symbolic link
#: Where Codex's computer sign-in is a symbolic link per profile. Windows runs
#: in the computer's one folder instead (owner, #1193 comment 16330).
LINKING_SYSTEMS = ["linux", "darwin"]


def _ctx(tmp_path, uuid="uuid-a", *, system="linux", keystore=None, runner=None):
    return es.SignInContext(
        app_data_dir=tmp_path / "app_data", profile_uuid=uuid, device_id=DEVICE,
        keystore=keystore or fake_keystore()[0], system=system,
        home=tmp_path / "home", env={"HOME": str(tmp_path / "home")},
        keychain_has=lambda service: False, runner=runner)


def _plant_claude_student(tmp_path) -> Path:
    folder = tmp_path / "home" / ".claude"
    folder.mkdir(parents=True)
    (folder / "CLAUDE.md").write_text("MARKER-INSTRUCTIONS")
    (folder / ".credentials.json").write_text('{"fake": "student sign-in, turn 0"}')
    return folder


def _rewrite_by_rename(path: Path, text: str) -> None:
    """What a refresh does: a new file renamed over the old name."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    os.replace(temporary, path)


def _claude_turn(launch, home: Path, text: str) -> None:
    """Claude Code rewrites the credentials in the config folder it was given."""
    folder = Path(launch.env["CLAUDE_CONFIG_DIR"]) if "CLAUDE_CONFIG_DIR" in launch.env \
        else home / ".claude"
    _rewrite_by_rename(folder / ".credentials.json", text)


def _no_name(path: Path) -> bool:
    return not os.path.lexists(path)


# -- #1219: the student's own Claude sign-in ------------------------------------------


@pytest.mark.parametrize("system", SYSTEMS)
def test_every_turn_works_on_the_students_own_claude_sign_in(tmp_path, system):
    """Three turns, each rewriting the credentials by rename. Before #1219 the
    first turn split the link and the second was refused as "signed in
    separately", with a copy of the student's sign-in left in the profile."""
    student = _plant_claude_student(tmp_path)
    ctx = _ctx(tmp_path, system=system)
    es.choose_computer(ctx, CLAUDE)
    profile_folder = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CLAUDE)
    for turn in (1, 2, 3):
        launch = es.build_launch(ctx, CLAUDE, "/fake/claude")
        assert launch.source == "student"
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in launch.env
        _claude_turn(launch, tmp_path / "home", f'{{"fake": "refreshed, turn {turn}"}}')
        # The refresh reached the student's own file...
        assert (student / ".credentials.json").read_text() == \
            f'{{"fake": "refreshed, turn {turn}"}}'
        # ...and no copy of it is anywhere in WIMI's folders.
        assert _no_name(profile_folder / ".credentials.json")
        assert not list((tmp_path / "app_data").rglob(".credentials.json*"))
        status = es.signin_status(ctx, CLAUDE)
        assert status["problem"] is None and status["source"] == "student"
        assert "separately" not in status["status"]
    assert (student / ".credentials.json").stat().st_nlink == 1


@pytest.mark.parametrize("system", SYSTEMS)
def test_the_students_own_claude_folder_keeps_their_settings_out(tmp_path, system):
    """Wave 0 item 11: the student's folder is separable with the three
    isolation settings, which every Claude launch carries."""
    _plant_claude_student(tmp_path)
    ctx = _ctx(tmp_path, system=system)
    status = es.signin_status(ctx, CLAUDE)
    assert es.OWN_FOLDER_SENTENCE in status["notes"]  # said before it is chosen
    es.choose_computer(ctx, CLAUDE)
    launch = es.build_launch(ctx, CLAUDE, "/fake/claude")
    assert "CLAUDE_CONFIG_DIR" not in launch.env  # the student's default folder
    assert launch.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert launch.options["setting_sources"] == [] and launch.options["strict_mcp_config"]
    assert launch.options["tools"] == []
    assert "MARKER" not in repr(launch.options)


def test_a_named_claude_folder_is_used_exactly_as_named(tmp_path):
    named = tmp_path / "elsewhere"
    named.mkdir()
    (named / ".credentials.json").write_text('{"fake": "student"}')
    ctx = _ctx(tmp_path)
    ctx.env = {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(named)}
    es.choose_computer(ctx, CLAUDE)
    assert es.build_launch(ctx, CLAUDE, "/fake/claude").env["CLAUDE_CONFIG_DIR"] == str(named)


@pytest.mark.parametrize("leftover", ["copy", "link"])
@pytest.mark.parametrize("system", SYSTEMS)
def test_a_copy_left_by_an_earlier_build_is_removed_and_never_read_as_separate(
        tmp_path, system, leftover):
    """Machine B's state after the first turn: the profile holds a lone copy.
    The next turn runs, and the copy is gone; the student's file is untouched."""
    student = _plant_claude_student(tmp_path)
    before = (student / ".credentials.json").read_bytes()
    ctx = _ctx(tmp_path, system=system)
    es.choose_computer(ctx, CLAUDE)
    name = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CLAUDE) / ".credentials.json"
    name.parent.mkdir(parents=True, exist_ok=True)
    if leftover == "copy":
        name.write_text('{"fake": "split copy"}')
    elif system == "windows":
        os.link(student / ".credentials.json", name)
    else:
        os.symlink(student / ".credentials.json", name)
    status = es.signin_status(ctx, CLAUDE)
    assert status["problem"] is None and "separately" not in status["status"]
    es.build_launch(ctx, CLAUDE, "/fake/claude")
    assert _no_name(name)
    assert (student / ".credentials.json").read_bytes() == before


@pytest.mark.parametrize("system", SYSTEMS)
def test_stop_using_the_computer_removes_a_split_claude_copy(tmp_path, system):
    student = _plant_claude_student(tmp_path)
    before = (student / ".credentials.json").read_bytes()
    ctx = _ctx(tmp_path, system=system)
    es.choose_computer(ctx, CLAUDE)
    name = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CLAUDE) / ".credentials.json"
    name.parent.mkdir(parents=True, exist_ok=True)
    name.write_text('{"fake": "split copy"}')
    es.stop_using_computer(ctx, CLAUDE)
    assert _no_name(name)
    assert es.read_choice(ctx, CLAUDE) is None
    assert (student / ".credentials.json").read_bytes() == before


def test_a_claude_token_sign_in_never_leaves_a_file_in_the_profile(tmp_path):
    store, _ = fake_keystore()
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    ctx = _ctx(tmp_path, keystore=store)
    es.choose_computer(ctx, CLAUDE)
    name = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CLAUDE) / ".credentials.json"
    name.parent.mkdir(parents=True, exist_ok=True)
    name.write_text('{"fake": "leftover"}')
    assert es.build_launch(ctx, CLAUDE, "/fake/claude").env["CLAUDE_CODE_OAUTH_TOKEN"] == FAKE_TOKEN
    assert _no_name(name)


# -- #1219's shape on Codex: a link split under a profile on the computer ------------


@pytest.mark.parametrize("system", LINKING_SYSTEMS)
def test_a_split_codex_link_is_relinked_not_read_as_a_separate_sign_in(tmp_path, system):
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    ctx = _ctx(tmp_path, system=system)
    es.choose_computer(ctx, CODEX)
    home = Path(es.build_launch(ctx, CODEX, "/fake/codex").env["CODEX_HOME"])
    _rewrite_by_rename(home / "auth.json", '{"fake": "split"}')
    status = es.signin_status(ctx, CODEX)
    assert not status["profile_signed_in"]
    assert status["problem"] is None and status["source"] == "wimi"
    es.build_launch(ctx, CODEX, "/fake/codex")  # was refused: "signed in separately"
    assert os.path.samefile(home / "auth.json", computer / "auth.json")


# -- #1220: Sign this computer out reaches every profile that used it -----------------


def _signed_out_line(plan):
    return (f"This profile used this computer's {plan} sign-in, and it has been "
            f"signed out. Choose how this profile signs in again.")


@pytest.mark.parametrize("system", SYSTEMS)
def test_signing_the_codex_computer_out_leaves_no_sign_in_in_any_profile(tmp_path, system):
    calls = []
    runner = lambda args, env: calls.append(env["CODEX_HOME"]) or 0  # noqa: E731
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    (computer / "log").mkdir()
    (computer / "log" / "codex-login.log").write_text("fake log line")
    e = _ctx(tmp_path, "uuid-e", system=system, runner=runner)
    f = _ctx(tmp_path, "uuid-f", system=system, runner=runner)
    d = _ctx(tmp_path, "uuid-d", system=system, runner=runner)
    for ctx in (e, f):
        es.choose_computer(ctx, CODEX)
        es.build_launch(ctx, CODEX, "/fake/codex")
    own = es.profile_dir(d.app_data_dir, "uuid-d", CODEX) / "auth.json"
    own.parent.mkdir(parents=True)
    own.write_text('{"fake": "profile d own"}')
    es._write_choice(d, CODEX, es.CHOICE_PROFILE)

    assert es.sign_out_computer(f, CODEX, confirmed=True) is True
    assert calls == [str(computer)]  # logout ran once, in the computer's home
    assert _no_name(computer / "auth.json")
    for ctx in (e, f):
        assert _no_name(es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX) / "auth.json")
        status = es.signin_status(ctx, CODEX)
        assert status["problem"] == "computer_signed_out"
        assert status["status"] == _signed_out_line("ChatGPT")
        assert not status["profile_signed_in"]
        with pytest.raises(es.SignInError) as raised:
            es.build_launch(ctx, CODEX, "/fake/codex")
        assert str(raised.value) == _signed_out_line("ChatGPT")
    # A profile signed in separately is not touched.
    assert own.read_text() == '{"fake": "profile d own"}'
    assert es.signin_status(d, CODEX)["source"] == "profile"
    # No sign-in file is left under any profile.
    assert [p for p in (tmp_path / "app_data").rglob("auth.json") if p != own] == []
    # The computer's home held the sign-in and its login log, and nothing else.
    assert not computer.exists()


@pytest.mark.parametrize("system", LINKING_SYSTEMS)
def test_a_profile_split_from_the_computer_file_is_signed_out_too(tmp_path, system):
    """Machine B: after one profile relinked to a new computer sign-in, the
    other held a lone copy. Sign-out still removes it, by the recorded choice."""
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    ctx = _ctx(tmp_path, "uuid-e", system=system)
    es.choose_computer(ctx, CODEX)
    home = Path(es.build_launch(ctx, CODEX, "/fake/codex").env["CODEX_HOME"])
    _rewrite_by_rename(home / "auth.json", '{"fake": "split"}')
    es.sign_out_computer(ctx, CODEX, confirmed=True)
    assert _no_name(home / "auth.json")
    assert es.signin_status(ctx, CODEX)["problem"] == "computer_signed_out"


def test_signing_the_claude_computer_out_leaves_two_profiles_signed_out(tmp_path):
    """#1220 (a): Claude's computer sign-in is in the key store, never a file."""
    store, raw = fake_keystore()
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    profiles = [_ctx(tmp_path, uuid, keystore=store) for uuid in ("uuid-e", "uuid-f")]
    for ctx in profiles:
        es.choose_computer(ctx, CLAUDE)
        es.build_launch(ctx, CLAUDE, "/fake/claude")
    assert es.sign_out_computer(profiles[0], CLAUDE, confirmed=True) is True
    assert raw == {}
    for ctx in profiles:
        assert es.signin_status(ctx, CLAUDE)["status"] == _signed_out_line("Claude")
        assert not list(es.profile_root(ctx.app_data_dir, ctx.profile_uuid).rglob(
            ".credentials.json"))


@pytest.mark.parametrize("system", LINKING_SYSTEMS)
def test_stop_using_the_codex_computer_removes_a_split_copy(tmp_path, system):
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    ctx = _ctx(tmp_path, system=system)
    es.choose_computer(ctx, CODEX)
    home = Path(es.build_launch(ctx, CODEX, "/fake/codex").env["CODEX_HOME"])
    _rewrite_by_rename(home / "auth.json", '{"fake": "split"}')
    es.stop_using_computer(ctx, CODEX)
    assert _no_name(home / "auth.json")
    assert (computer / "auth.json").read_text() == '{"fake": "computer"}'
    assert es.signin_status(ctx, CODEX)["problem"] == "not_signed_in"


def test_signing_a_codex_profile_out_removes_its_login_log(tmp_path):
    ctx = _ctx(tmp_path)
    home = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX)
    (home / "log").mkdir(parents=True)
    (home / "log" / "codex-login.log").write_text("fake log line")
    (home / "sessions").mkdir()
    (home / "sessions" / "kept.jsonl").write_text("the profile's conversation")
    (home / "auth.json").write_text('{"fake": "own"}')
    es._write_choice(ctx, CODEX, es.CHOICE_PROFILE)
    assert es.sign_out_profile(ctx, CODEX) is True
    assert _no_name(home / "auth.json")
    assert _no_name(home / "log" / "codex-login.log")
    assert (home / "sessions" / "kept.jsonl").exists()


def test_a_students_rust_log_never_reaches_an_engine(tmp_path):
    """A raised ``RUST_LOG`` replaces Codex's log filter whole."""
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    ctx = _ctx(tmp_path)
    ctx.env = {"HOME": str(tmp_path / "home"), "RUST_LOG": "trace"}
    es.choose_computer(ctx, CODEX)
    assert "RUST_LOG" not in es.build_launch(ctx, CODEX, "/fake/codex").env


def test_signing_a_profile_in_over_a_split_computer_link_never_signs_the_computer_out(tmp_path):
    """``codex login`` signs out whatever ``auth.json`` it finds first. A
    name the computer's sign-in left must be gone before it runs."""
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    ctx = _ctx(tmp_path)
    es.choose_computer(ctx, CODEX)
    home = Path(es.build_launch(ctx, CODEX, "/fake/codex").env["CODEX_HOME"])
    _rewrite_by_rename(home / "auth.json", '{"fake": "split"}')
    seen = []

    def factory(argv, env, cwd):
        seen.append(os.path.lexists(home / "auth.json"))  # as codex login would find it
        raise OSError("no engine in this test")

    flow = es.start_sign_in(ctx, CODEX, "/fake/codex", es.CHOICE_PROFILE,
                            terminal_factory=factory)
    flow.wait(10)
    assert seen == [False]
    assert (computer / "auth.json").read_text() == '{"fake": "computer"}'


# -- Codex on Windows: the computer's one folder (owner, #1193 comment 16330) ---------


def _codex_save(home: Path, text: str) -> None:
    """What Codex 0.174.0 does to save ``auth.json`` (openai/codex
    ``rust-v0.174.0``, ``codex-rs/login/src/auth/storage.rs:274-295`` and
    ``storage_file.rs``): refuse a file with more than one link, else write a
    file beside it and rename it over."""
    target = home / "auth.json"
    if target.exists() and target.stat().st_nlink > 1:
        raise OSError("atomic credential replacement does not support hard-linked files")
    _rewrite_by_rename(target, text)


def _plant_wimi_codex_computer(tmp_path) -> Path:
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text('{"fake": "computer"}')
    return computer


def test_on_windows_profiles_run_in_the_computers_one_codex_folder(tmp_path):
    computer = _plant_wimi_codex_computer(tmp_path)
    profiles = [_ctx(tmp_path, uuid, system="windows") for uuid in ("uuid-e", "uuid-f")]
    for turn in (1, 2):
        for ctx in profiles:
            if turn == 1:
                es.choose_computer(ctx, CODEX)
            launch = es.build_launch(ctx, CODEX, "/fake/codex")
            assert launch.env["CODEX_HOME"] == str(computer)
            assert launch.config_dir == str(computer)
            assert launch.source == "wimi"
            # Each profile still has its own empty working folder.
            assert Path(launch.cwd) == es.work_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX)
            # No profile folder ever holds an auth.json, linked or not.
            assert _no_name(es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX) / "auth.json")
            # The one file keeps one link, so Codex's refresh is saved...
            assert (computer / "auth.json").stat().st_nlink == 1
            _codex_save(Path(launch.env["CODEX_HOME"]), f'{{"fake": "refresh {turn}"}}')
        # ...and every profile reads the refreshed file next turn.
        assert (computer / "auth.json").read_text() == f'{{"fake": "refresh {turn}"}}'
    for ctx in profiles:
        status = es.signin_status(ctx, CODEX)
        assert status["problem"] is None and status["source"] == "wimi"


def test_on_windows_a_hard_link_left_by_an_earlier_build_is_removed(tmp_path):
    """A profile linked before this change gave the computer's file a second
    link, and Codex would refuse to save its refresh."""
    computer = _plant_wimi_codex_computer(tmp_path)
    ctx = _ctx(tmp_path, system="windows")
    es._write_choice(ctx, CODEX, es.CHOICE_COMPUTER)
    name = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX) / "auth.json"
    name.parent.mkdir(parents=True)
    os.link(computer / "auth.json", name)
    with pytest.raises(OSError):
        _codex_save(computer, "refused while linked")
    es.build_launch(ctx, CODEX, "/fake/codex")
    assert _no_name(name)
    assert (computer / "auth.json").stat().st_nlink == 1
    _codex_save(computer, '{"fake": "saved"}')
    assert (computer / "auth.json").read_text() == '{"fake": "saved"}'


def _plant_codex_student(tmp_path, *, keyring=False) -> Path:
    folder = tmp_path / "home" / ".codex"
    folder.mkdir(parents=True)
    if keyring:
        (folder / "config.toml").write_text('cli_auth_credentials_store = "keyring"\n')
    else:
        (folder / "auth.json").write_text('{"fake": "student codex"}')
    return folder


@pytest.mark.parametrize("keyring", [False, True])
def test_on_windows_the_students_own_codex_sign_in_is_not_offered(tmp_path, keyring):
    student = _plant_codex_student(tmp_path, keyring=keyring)
    before = {p.name: p.read_bytes() for p in student.iterdir()}
    ctx = _ctx(tmp_path, system="windows")
    status = es.signin_status(ctx, CODEX)
    assert status["offers"] == ["sign_in_computer", "sign_in_profile"]
    assert es.WINDOWS_CODEX_SENTENCE in status["notes"]
    assert not status["computer"]["student_separable"]
    with pytest.raises(es.SignInError):
        es.choose_computer(ctx, CODEX)
    # With WIMI's computer sign-in it is used, never the student's.
    computer = _plant_wimi_codex_computer(tmp_path)
    es.choose_computer(ctx, CODEX)
    launch = es.build_launch(ctx, CODEX, "/fake/codex")
    assert launch.env["CODEX_HOME"] == str(computer)
    assert str(student) not in repr(launch.env.values())
    assert {p.name: p.read_bytes() for p in student.iterdir()} == before
    assert not list((tmp_path / "app_data" / "assistant_engines" / "profiles").rglob("auth.json"))


def test_elsewhere_the_students_own_codex_sign_in_is_still_offered(tmp_path):
    _plant_codex_student(tmp_path)
    status = es.signin_status(_ctx(tmp_path, system="darwin"), CODEX)
    assert status["offers"] == ["use_computer", "sign_in_profile"]
    assert es.WINDOWS_CODEX_SENTENCE not in status["notes"]


def test_on_windows_signing_the_computer_out_empties_the_shared_folder(tmp_path):
    calls = []
    runner = lambda args, env: calls.append(env["CODEX_HOME"]) or 0  # noqa: E731
    computer = _plant_wimi_codex_computer(tmp_path)
    profiles = [_ctx(tmp_path, uuid, system="windows", runner=runner)
                for uuid in ("uuid-e", "uuid-f")]
    for ctx in profiles:
        es.choose_computer(ctx, CODEX)
        es.build_launch(ctx, CODEX, "/fake/codex")
    # The shared working state Codex keeps there.
    (computer / "sessions").mkdir()
    (computer / "sessions" / "thread.jsonl").write_text("shared state")
    (computer / "log").mkdir()
    (computer / "log" / "codex-login.log").write_text("fake log line")
    own = _ctx(tmp_path, "uuid-d", system="windows", runner=runner)
    own_home = es.profile_dir(own.app_data_dir, "uuid-d", CODEX)
    own_home.mkdir(parents=True)
    (own_home / "auth.json").write_text('{"fake": "profile d own"}')
    es._write_choice(own, CODEX, es.CHOICE_PROFILE)

    assert es.sign_out_computer(profiles[1], CODEX, confirmed=True) is True
    assert calls == [str(computer)]
    assert not computer.exists()
    for ctx in profiles:
        status = es.signin_status(ctx, CODEX)
        assert status["problem"] == "computer_signed_out"
        assert status["status"] == _signed_out_line("ChatGPT")
        with pytest.raises(es.SignInError):
            es.build_launch(ctx, CODEX, "/fake/codex")
    # A profile signed in separately keeps its own folder and sign-in.
    launch = es.build_launch(own, CODEX, "/fake/codex")
    assert launch.env["CODEX_HOME"] == str(own_home)
    assert (own_home / "auth.json").read_text() == '{"fake": "profile d own"}'


@pytest.mark.parametrize("system", ["windows", "linux", "darwin"])
def test_a_separate_profile_sign_in_never_touches_the_computers_folder(tmp_path, system):
    computer = _plant_wimi_codex_computer(tmp_path)
    (computer / "sessions").mkdir()
    (computer / "sessions" / "thread.jsonl").write_text("shared state")
    before = {p.relative_to(computer).as_posix(): p.read_bytes()
              for p in computer.rglob("*") if p.is_file()}
    ctx = _ctx(tmp_path, system=system)
    es.choose_computer(ctx, CODEX)
    es.build_launch(ctx, CODEX, "/fake/codex")
    seen = []

    def factory(argv, env, cwd):
        seen.append((env["CODEX_HOME"], cwd))
        raise OSError("no engine in this test")

    flow = es.start_sign_in(ctx, CODEX, "/fake/codex", es.CHOICE_PROFILE,
                            terminal_factory=factory)
    flow.wait(10)
    home = str(es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CODEX))
    assert seen == [(home, home)]
    assert _no_name(Path(home) / "auth.json")
    after = {p.relative_to(computer).as_posix(): p.read_bytes()
             for p in computer.rglob("*") if p.is_file()}
    assert after == before


# -- #1252: after Sign this computer out, the profiles on it choose again ------------------


def _plant_codex_student_auth(tmp_path) -> Path:
    folder = tmp_path / "home" / ".codex"
    folder.mkdir(parents=True)
    (folder / "auth.json").write_text('{"fake": "student codex"}')
    return folder


@pytest.mark.parametrize("system", LINKING_SYSTEMS)
def test_codex_profiles_on_wimis_sign_in_choose_again_though_the_students_is_there(
        tmp_path, system):
    """The MacBook run (#1193 comment 16644): with ``~/.codex`` signed in,
    both profiles fell through to it after the computer's sign-out. The
    owner: "Make them choose again" (comment 16646)."""
    runner = lambda args, env: 0  # noqa: E731
    student = _plant_codex_student_auth(tmp_path)
    # A profile that chose the student's own before WIMI's sign-in existed.
    own = _ctx(tmp_path, "uuid-s", system=system, runner=runner)
    es.choose_computer(own, CODEX)
    assert es.read_computer_source(own, CODEX) == "student"
    es.build_launch(own, CODEX, "/fake/codex")
    computer = _plant_wimi_codex_computer(tmp_path)
    profiles = [_ctx(tmp_path, uuid, system=system, runner=runner)
                for uuid in ("uuid-e", "uuid-f")]
    for ctx in profiles:
        es.choose_computer(ctx, CODEX)
        assert es.read_computer_source(ctx, CODEX) == "wimi"
        assert es.build_launch(ctx, CODEX, "/fake/codex").source == "wimi"
    # The student's choice is kept while WIMI's sign-in exists, too.
    assert es.build_launch(own, CODEX, "/fake/codex").source == "student"

    assert es.sign_out_computer(profiles[0], CODEX, confirmed=True) is True
    assert _no_name(computer / "auth.json")
    for ctx in profiles:
        status = es.signin_status(ctx, CODEX)
        assert status["problem"] == "computer_signed_out"
        assert status["source"] is None
        assert status["status"] == _signed_out_line("ChatGPT")
        with pytest.raises(es.SignInError):
            es.build_launch(ctx, CODEX, "/fake/codex")
        # Choosing again is offered, and may now land on the student's own.
        assert status["offers"][0] == "use_computer"
    # The profile on the student's own sign-in keeps working, its link intact.
    status = es.signin_status(own, CODEX)
    assert status["problem"] is None and status["source"] == "student"
    launch = es.build_launch(own, CODEX, "/fake/codex")
    assert os.path.samefile(Path(launch.env["CODEX_HOME"]) / "auth.json",
                            student / "auth.json")
    assert (student / "auth.json").read_text() == '{"fake": "student codex"}'
    # A new choice records the source it was made on.
    es.choose_computer(profiles[0], CODEX)
    assert es.signin_status(profiles[0], CODEX)["source"] == "student"


def test_claude_profiles_on_wimis_sign_in_choose_again_though_the_students_is_there(tmp_path):
    store, raw = fake_keystore()
    student = _plant_claude_student(tmp_path)
    own = _ctx(tmp_path, "uuid-s", keystore=store)
    es.choose_computer(own, CLAUDE)  # the student's own, nothing else there
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    profiles = [_ctx(tmp_path, uuid, keystore=store) for uuid in ("uuid-e", "uuid-f")]
    for ctx in profiles:
        es.choose_computer(ctx, CLAUDE)
        assert es.build_launch(ctx, CLAUDE, "/fake/claude").source == "wimi"
    assert es.sign_out_computer(profiles[1], CLAUDE, confirmed=True) is True
    assert raw == {}
    for ctx in profiles:
        status = es.signin_status(ctx, CLAUDE)
        assert status["problem"] == "computer_signed_out"
        assert status["status"] == _signed_out_line("Claude")
        with pytest.raises(es.SignInError):
            es.build_launch(ctx, CLAUDE, "/fake/claude")
    launch = es.build_launch(own, CLAUDE, "/fake/claude")
    assert launch.source == "student" and "CLAUDE_CODE_OAUTH_TOKEN" not in launch.env
    assert (student / ".credentials.json").is_file()


@pytest.mark.parametrize("engine", [CLAUDE, CODEX])
def test_a_choice_recorded_before_1252_reads_as_before_and_chooses_again_after_sign_out(
        tmp_path, engine):
    """An older ``signin.json`` holds ``{engine: "computer"}`` and no source.
    It reads as it always did (WIMI's first, else the student's own); the
    computer's sign-out records ``wimi`` on it first, because while WIMI's
    sign-in is there it is the one such a profile uses."""
    store, _ = fake_keystore()
    runner = lambda args, env: 0  # noqa: E731
    if engine == CLAUDE:
        _plant_claude_student(tmp_path)
    else:
        _plant_codex_student_auth(tmp_path)
    old = _ctx(tmp_path, "uuid-o", keystore=store, runner=runner)
    path = es.profile_root(old.app_data_dir, "uuid-o") / "signin.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({engine: "computer"}))
    assert es.read_computer_source(old, engine) is None
    # No WIMI sign-in: the student's own, as before #1252.
    assert es.signin_status(old, engine)["source"] == "student"
    # A sign-out with nothing to sign out leaves it working on the student's.
    assert es.sign_out_computer(old, engine, confirmed=True) is False
    assert es.signin_status(old, engine)["source"] == "student"
    # WIMI's sign-in arrives: it wins, as before.
    if engine == CLAUDE:
        store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    else:
        _plant_wimi_codex_computer(tmp_path)
    assert es.signin_status(old, engine)["source"] == "wimi"
    assert es.sign_out_computer(old, engine, confirmed=True) is True
    assert json.loads(path.read_text()) == {engine: "computer", "sources": {engine: "wimi"}}
    assert es.signin_status(old, engine)["problem"] == "computer_signed_out"


def test_a_profile_or_stop_choice_drops_the_recorded_source(tmp_path):
    _plant_codex_student_auth(tmp_path)
    ctx = _ctx(tmp_path)
    es.choose_computer(ctx, CODEX)
    path = es.profile_root(ctx.app_data_dir, ctx.profile_uuid) / "signin.json"
    assert json.loads(path.read_text()) == {"codex": "computer", "sources": {"codex": "student"}}
    es.stop_using_computer(ctx, CODEX)
    assert json.loads(path.read_text()) == {}
    es._write_choice(ctx, CODEX, es.CHOICE_COMPUTER, "wimi")
    es._write_choice(ctx, CODEX, es.CHOICE_PROFILE)
    assert json.loads(path.read_text()) == {"codex": "profile"}
