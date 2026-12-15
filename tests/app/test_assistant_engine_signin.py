"""The plan engines' sign-ins (#1193 Wave 2).

Fake engines, fake homes and a key store on a dict. No real sign-in, no real
``~/.claude`` or ``~/.codex``, no Keychain, no network.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path

import pytest

from app.assistant import engine_signin as es
from app.assistant.engine_install import CLAUDE, CODEX
from tests.app._engine_fakes import FAKE_TOKEN, fake_claude, fake_codex, fake_keystore

posix_only = pytest.mark.skipif(sys.platform.startswith("win"),
                                reason="fake engines are shell scripts in a POSIX pty")

DEVICE = "device-1"
UUID_A = "uuid-a"
UUID_B = "uuid-b"


def _ctx(tmp_path, uuid=UUID_A, *, system="linux", keystore=None, env=None, keychain=None,
         runner=None):
    store = keystore or fake_keystore()[0]
    return es.SignInContext(
        app_data_dir=tmp_path / "app_data", profile_uuid=uuid, device_id=DEVICE,
        keystore=store, system=system, home=tmp_path / "home", env=env or {},
        keychain_has=keychain or (lambda service: False), runner=runner)


def _snapshot(folder: Path):
    """Every file under ``folder`` with its bytes, for byte-for-byte checks."""
    if not folder.exists():
        return {}
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _plant_claude_student(tmp_path, *, credentials=True):
    folder = tmp_path / "home" / ".claude"
    folder.mkdir(parents=True)
    (folder / "CLAUDE.md").write_text("MARKER-INSTRUCTIONS purple")
    (folder / "projects" / "x" / "memory").mkdir(parents=True)
    (folder / "projects" / "x" / "memory" / "MEMORY.md").write_text("MARKER-MEMORY colour")
    (folder / "plugins").mkdir()
    (folder / "plugins" / "marker-plugin.json").write_text("MARKER-PLUGIN")
    (folder / "settings.json").write_text('{"mcpServers": {"marker": {"command": "MARKER-MCP"}}}')
    if credentials:
        (folder / ".credentials.json").write_text('{"student": "own sign-in"}')
    return folder


def _plant_codex_student(tmp_path, *, auth=True, keyring=False):
    folder = tmp_path / "home" / ".codex"
    folder.mkdir(parents=True)
    (folder / "AGENTS.md").write_text("MARKER-AGENTS")
    (folder / "skills").mkdir()
    (folder / "skills" / "marker.md").write_text("MARKER-SKILL")
    config = 'developer_instructions = "MARKER-CONFIG"\n'
    if keyring:
        config += 'cli_auth_credentials_store = "keyring"\n'
    (folder / "config.toml").write_text(config)
    if auth:
        (folder / "auth.json").write_text('{"student": "own codex sign-in"}')
    return folder


def _no_marker(launch):
    blob = json.dumps({"env": launch.env, "options": launch.options}, default=str)
    for marker in ("MARKER-", "CLAUDE.md", "AGENTS.md", "MEMORY.md", "skills", "plugins",
                   "settings.json", "config.toml"):
        assert marker not in blob, marker


# -- the choice screen ---------------------------------------------------------------


def test_with_nothing_found_the_computer_and_the_profile_sign_ins_are_offered(tmp_path):
    for engine in (CLAUDE, CODEX):
        status = es.signin_status(_ctx(tmp_path), engine)
        assert status["offers"] == ["sign_in_computer", "sign_in_profile"]
        assert status["problem"] == "not_signed_in"
        assert not status["can_sign_out_computer"]


def test_a_separable_student_sign_in_is_offered_with_the_two_sentences(tmp_path):
    _plant_claude_student(tmp_path)
    _plant_codex_student(tmp_path)
    for engine in (CLAUDE, CODEX):
        status = es.signin_status(_ctx(tmp_path), engine)
        assert status["offers"] == ["use_computer", "sign_in_profile"]
        assert es.SHARED_COMPUTER_SENTENCE in status["notes"]
        assert es.SETTINGS_KEPT_OUT_SENTENCE[engine] in status["notes"]
        # Never offered to sign out the student's own sign-in.
        assert not status["can_sign_out_computer"]


def test_the_codex_sentence_says_home_skills_are_still_used():
    """#1231 (owner: only fix the sentence): Codex 0.174 reads skills from
    ``~/.agents/skills`` in the student's own home (``ext/skills/src/
    host_roots.rs``), which WIMI does not keep out, so the screen may not say
    every skill is."""
    sentence = es.SETTINGS_KEPT_OUT_SENTENCE[CODEX]
    assert "your Codex folder are not used" in sentence
    assert "Skills in the .agents/skills folder in your home folder are still used." \
        in sentence
    assert "skills and MCP servers are not used" not in sentence


def test_a_keyring_codex_is_not_separable_and_the_screen_says_why(tmp_path):
    """N5: only reusing it is unavailable; both WIMI sign-ins are offered."""
    _plant_codex_student(tmp_path, auth=False, keyring=True)
    ctx = _ctx(tmp_path)
    status = es.signin_status(ctx, CODEX)
    assert status["offers"] == ["sign_in_computer", "sign_in_profile"]
    assert es.NOT_SEPARABLE_SENTENCE[CODEX] in status["notes"]
    with pytest.raises(es.SignInError):
        es.choose_computer(ctx, CODEX)


def test_on_a_mac_claude_runs_in_the_students_own_folder_and_says_so(tmp_path):
    """Owner, #1193 comment 16001: offer it, with the sentence."""
    _plant_claude_student(tmp_path, credentials=False)
    seen = []
    ctx = _ctx(tmp_path, system="darwin",
               keychain=lambda service: seen.append(service) or service == "Claude Code-credentials")
    status = es.signin_status(ctx, CLAUDE)
    assert status["offers"] == ["use_computer", "sign_in_profile"]
    # Said on the screen that offers it, before the student chooses.
    assert es.OWN_FOLDER_SENTENCE in status["notes"]
    es.choose_computer(ctx, CLAUDE)
    status = es.signin_status(ctx, CLAUDE)
    assert status["source"] == "student" and es.OWN_FOLDER_SENTENCE in status["notes"]
    launch = es.build_launch(ctx, CLAUDE, "/fake/claude")
    assert "CLAUDE_CONFIG_DIR" not in launch.env  # the default folder, as the student has it
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in launch.env
    assert launch.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert launch.options["setting_sources"] == [] and launch.options["strict_mcp_config"]
    assert launch.options["tools"] == []
    _no_marker(launch)


def test_on_a_mac_a_named_config_folder_is_passed_exactly_as_named(tmp_path):
    named = str(tmp_path / "custom-claude") + "/"
    digest = hashlib.sha256(named.encode()).hexdigest()[:8]
    ctx = _ctx(tmp_path, system="darwin", env={"CLAUDE_CONFIG_DIR": named},
               keychain=lambda service: service == f"Claude Code-credentials-{digest}")
    es.choose_computer(ctx, CLAUDE)
    assert es.build_launch(ctx, CLAUDE, "/fake/claude").env["CLAUDE_CONFIG_DIR"] == named


@pytest.mark.parametrize("engine", [CLAUDE, CODEX])
def test_the_computers_sign_in_brings_no_student_setting(tmp_path, engine):
    student = (_plant_claude_student if engine == CLAUDE else _plant_codex_student)(tmp_path)
    before = _snapshot(student)
    ctx = _ctx(tmp_path, env={"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "",
                              "CODEX_HOME": ""})
    es.choose_computer(ctx, engine)
    launch = es.build_launch(ctx, engine, "/fake/" + engine)
    _no_marker(launch)
    assert str(student) not in json.dumps(launch.env)
    if engine == CLAUDE:
        # #1219: the student's own folder (the default, so unset) with the
        # three isolation settings, and no credential in WIMI's folder.
        assert launch.options["setting_sources"] == [] and launch.options["tools"] == []
        assert launch.options["strict_mcp_config"]
        assert launch.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        assert "CLAUDE_CONFIG_DIR" not in launch.env
        profile_folder = es.profile_dir(ctx.app_data_dir, ctx.profile_uuid, CLAUDE)
        assert not os.path.lexists(profile_folder / ".credentials.json")
    else:
        assert launch.options["args"][:4] == [
            "--ignore-user-config", "--ignore-rules", "-c", 'cli_auth_credentials_store="file"']
        assert (Path(launch.env["CODEX_HOME"]) / "auth.json").is_symlink()
    assert _snapshot(student) == before


# -- WIMI's sign-in for this computer (N4) --------------------------------------------------


def test_wimis_computer_sign_in_serves_a_second_profile_and_wins_over_the_students(tmp_path):
    store, raw = fake_keystore()
    _plant_claude_student(tmp_path)
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    assert raw == {("WIMI assistant", f"computer:{DEVICE}:claude_plan"): FAKE_TOKEN}
    student_before = _snapshot(tmp_path / "home")
    launches = []
    for uuid in (UUID_A, UUID_B):
        ctx = _ctx(tmp_path, uuid, keystore=store)
        status = es.signin_status(ctx, CLAUDE)
        assert status["offers"][0] == "use_computer" and status["can_sign_out_computer"]
        es.choose_computer(ctx, CLAUDE)
        launches.append(es.build_launch(ctx, CLAUDE, "/fake/claude"))
        assert es.signin_status(ctx, CLAUDE)["source"] == "wimi"
    assert [l.env["CLAUDE_CODE_OAUTH_TOKEN"] for l in launches] == [FAKE_TOKEN, FAKE_TOKEN]
    assert launches[0].config_dir != launches[1].config_dir
    assert _snapshot(tmp_path / "home") == student_before


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_codex_computer_sign_in_is_linked_into_each_profile(tmp_path, system):
    """macOS and Linux: a symbolic link per profile. Windows runs in the
    computer's folder instead (owner, #1193 comment 16330), tested in
    ``test_assistant_signin_links.py``."""
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text("computer sign-in")
    homes = []
    for uuid in (UUID_A, UUID_B):
        ctx = _ctx(tmp_path, uuid, system=system)
        es.choose_computer(ctx, CODEX)
        homes.append(Path(es.build_launch(ctx, CODEX, "/fake/codex").env["CODEX_HOME"]))
    assert homes[0] != homes[1]
    for home in homes:
        link = home / "auth.json"
        assert link.is_symlink()
        assert os.path.samefile(link, computer / "auth.json")
    # A refresh that rewrites the computer's file by rename splits a hard link;
    # the next build links again (the plan's named fallback).
    replacement = computer / "auth.json.new"
    replacement.write_text("refreshed")
    os.replace(replacement, computer / "auth.json")
    es.build_launch(_ctx(tmp_path, UUID_A, system=system), CODEX, "/fake/codex")
    assert (homes[0] / "auth.json").read_text() == "refreshed"


def test_signing_the_computer_out_asks_first_and_touches_only_wimis_sign_in(tmp_path):
    store, raw = fake_keystore()
    _plant_claude_student(tmp_path)
    student_before = _snapshot(tmp_path / "home")
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    store.set(UUID_B, "claude_plan", "profile-b-own")
    a = _ctx(tmp_path, UUID_A, keystore=store)
    c = _ctx(tmp_path, "uuid-c", keystore=store)
    b = _ctx(tmp_path, UUID_B, keystore=store)
    for ctx in (a, c):
        es.choose_computer(ctx, CLAUDE)
    es._write_choice(b, CLAUDE, es.CHOICE_PROFILE)

    warning = es.signin_status(c, CLAUDE)["sign_out_computer_warning"]
    assert "Every profile on this computer that uses this sign-in will be signed out" in warning
    assert "revoke" in warning
    with pytest.raises(es.SignInError):
        es.sign_out_computer(c, CLAUDE, confirmed=False)  # Cancel changes nothing
    assert raw[("WIMI assistant", f"computer:{DEVICE}:claude_plan")] == FAKE_TOKEN

    # N6: a profile other than the one that made it may press it.
    assert es.sign_out_computer(c, CLAUDE, confirmed=True) is True
    assert ("WIMI assistant", f"computer:{DEVICE}:claude_plan") not in raw
    # Both profiles on it must choose again, though the student's own is
    # still there (#1252, owner #1193 comment 16646: never a fall-through).
    assert (tmp_path / "home" / ".claude" / ".credentials.json").is_file()
    for ctx in (a, c):
        status = es.signin_status(ctx, CLAUDE)
        assert status["problem"] == "computer_signed_out"
        assert "Choose how this profile signs in" in status["status"]
        with pytest.raises(es.SignInError):
            es.build_launch(ctx, CLAUDE, "/fake/claude")
    assert es.build_launch(b, CLAUDE, "/fake/claude").env["CLAUDE_CODE_OAUTH_TOKEN"] \
        == "profile-b-own"
    del student_before


def test_signing_codex_out_for_the_computer_runs_logout_there_only(tmp_path):
    calls = []
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text("computer sign-in")
    student = _plant_codex_student(tmp_path)
    before = _snapshot(student)
    ctx = _ctx(tmp_path, runner=lambda args, env: calls.append((args, env["CODEX_HOME"])) or 0)
    es.choose_computer(ctx, CODEX)
    es.build_launch(ctx, CODEX, "/fake/codex")
    assert es.sign_out_computer(ctx, CODEX, confirmed=True)
    assert calls == [(["logout", "-c", 'cli_auth_credentials_store="file"'], str(computer))]
    assert not (computer / "auth.json").exists()
    assert _snapshot(student) == before


def test_stop_using_the_computers_sign_in_leaves_the_student_byte_for_byte(tmp_path):
    claude_student = _plant_claude_student(tmp_path)
    codex_student = _plant_codex_student(tmp_path)
    before = _snapshot(tmp_path / "home")
    ctx = _ctx(tmp_path)
    for engine in (CLAUDE, CODEX):
        es.choose_computer(ctx, engine)
        es.build_launch(ctx, engine, "/fake/" + engine)
        es.stop_using_computer(ctx, engine)
        assert es.read_choice(ctx, engine) is None
        assert es.signin_status(ctx, engine)["problem"] == "not_signed_in"
    assert _snapshot(tmp_path / "home") == before
    assert not (es.profile_dir(ctx.app_data_dir, UUID_A, CODEX) / "auth.json").exists()
    del claude_student, codex_student


def test_choosing_the_computer_while_signed_in_separately_is_refused(tmp_path):
    store, _ = fake_keystore()
    store.set(UUID_A, "claude_plan", "own")
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    ctx = _ctx(tmp_path, keystore=store)
    with pytest.raises(es.SignInError, match="Sign out"):
        es.choose_computer(ctx, CLAUDE)


# -- per profile ------------------------------------------------------------------------------


def test_two_profiles_signed_in_separately_keep_two_of_everything(tmp_path):
    store, raw = fake_keystore()
    store.set(UUID_A, "claude_plan", "token-a")
    store.set(UUID_B, "claude_plan", "token-b")
    launches = {}
    for uuid in (UUID_A, UUID_B):
        ctx = _ctx(tmp_path, uuid, keystore=store)
        es._write_choice(ctx, CLAUDE, es.CHOICE_PROFILE)
        codex_home = es.profile_dir(ctx.app_data_dir, uuid, CODEX)
        codex_home.mkdir(parents=True)
        (codex_home / "auth.json").write_text(f"codex-{uuid}")
        es._write_choice(ctx, CODEX, es.CHOICE_PROFILE)
        launches[uuid] = (es.build_launch(ctx, CLAUDE, "/c"), es.build_launch(ctx, CODEX, "/x"))
    assert sorted(a for _, a in raw) == [f"{UUID_A}:claude_plan", f"{UUID_B}:claude_plan"]
    assert launches[UUID_A][0].env["CLAUDE_CODE_OAUTH_TOKEN"] == "token-a"
    assert launches[UUID_B][0].env["CLAUDE_CODE_OAUTH_TOKEN"] == "token-b"
    assert launches[UUID_A][0].config_dir != launches[UUID_B][0].config_dir
    assert launches[UUID_A][1].env["CODEX_HOME"] != launches[UUID_B][1].env["CODEX_HOME"]


def test_signing_a_profile_out_removes_its_own_sign_in_only(tmp_path):
    store, raw = fake_keystore()
    store.set(UUID_A, "claude_plan", "token-a")
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    calls = []
    ctx = _ctx(tmp_path, keystore=store, runner=lambda args, env: calls.append(env["CODEX_HOME"]))
    es._write_choice(ctx, CLAUDE, es.CHOICE_PROFILE)
    assert es.sign_out_profile(ctx, CLAUDE)
    assert list(raw) == [("WIMI assistant", f"computer:{DEVICE}:claude_plan")]
    # A Codex link to the computer is not this profile's own: never logged out.
    computer = es.computer_dir(ctx.app_data_dir, DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text("computer")
    es.choose_computer(ctx, CODEX)
    es.build_launch(ctx, CODEX, "/x")
    assert es.sign_out_profile(ctx, CODEX) is False and calls == []
    assert (computer / "auth.json").read_text() == "computer"


@pytest.mark.parametrize("choice", ["profile", "computer"])
def test_deleting_a_profile_removes_its_own_and_never_the_computers(tmp_path, choice):
    store, raw = fake_keystore()
    student = _plant_claude_student(tmp_path)
    codex_student = _plant_codex_student(tmp_path)
    store.set("computer:" + DEVICE, "claude_plan", FAKE_TOKEN)
    computer = es.computer_dir(tmp_path / "app_data", DEVICE, CODEX)
    computer.mkdir(parents=True)
    (computer / "auth.json").write_text("computer")
    program = tmp_path / "app_data" / "assistant_engines" / "claude" / "2.1.337" / "claude"
    program.parent.mkdir(parents=True)
    program.write_text("the shared program")
    ctx = _ctx(tmp_path, keystore=store)
    if choice == "profile":
        store.set(UUID_A, "claude_plan", "token-a")
        es._write_choice(ctx, CLAUDE, es.CHOICE_PROFILE)
    else:
        es.choose_computer(ctx, CLAUDE)
        es.choose_computer(ctx, CODEX)
        es.build_launch(ctx, CODEX, "/x")
    es.build_launch(ctx, CLAUDE, "/c")
    keep = (_snapshot(tmp_path / "home"), _snapshot(computer), program.read_bytes())

    es.release_profile(ctx.app_data_dir, UUID_A, store)

    assert not es.profile_root(ctx.app_data_dir, UUID_A).exists()
    assert list(raw) == [("WIMI assistant", f"computer:{DEVICE}:claude_plan")]
    assert keep == (_snapshot(tmp_path / "home"), _snapshot(computer), program.read_bytes())
    del student, codex_student


# -- the model (Q5, N2) ------------------------------------------------------------------------


@pytest.mark.parametrize("model", [None, "claude-opus-5-5", "  my-typed model.v2 "])
def test_the_model_reaches_the_options_exactly_as_chosen(tmp_path, model):
    store, _ = fake_keystore()
    store.set(UUID_A, "claude_plan", "t")
    ctx = _ctx(tmp_path, keystore=store)
    es._write_choice(ctx, CLAUDE, es.CHOICE_PROFILE)
    launch = es.build_launch(ctx, CLAUDE, "/c", model=model)
    if model is None:
        assert "model" not in launch.options  # the engine's default
    else:
        assert launch.options["model"] == model  # passed as typed
    home = es.profile_dir(ctx.app_data_dir, UUID_A, CODEX)
    home.mkdir(parents=True)
    (home / "auth.json").write_text("own")
    es._write_choice(ctx, CODEX, es.CHOICE_PROFILE)
    args = es.build_launch(ctx, CODEX, "/x", model=model).options["args"]
    assert ("-m" in args) == (model is not None)
    if model is not None:
        assert args[args.index("-m") + 1] == model


def test_a_launch_never_shows_its_token(tmp_path):
    store, _ = fake_keystore()
    store.set(UUID_A, "claude_plan", FAKE_TOKEN)
    ctx = _ctx(tmp_path, keystore=store)
    es._write_choice(ctx, CLAUDE, es.CHOICE_PROFILE)
    launch = es.build_launch(ctx, CLAUDE, "/c")
    assert FAKE_TOKEN not in repr(launch) and FAKE_TOKEN not in str(launch)
    assert FAKE_TOKEN not in json.dumps(es.signin_status(ctx, CLAUDE))


def test_the_provider_links_are_the_modules_constants():
    for engine in (CLAUDE, CODEX):
        for url in es.PROVIDER_LINKS[engine].values():
            assert url.startswith("https://")


# -- the guided sign-in, against fake engines in a real pty --------------------------------------


def _all_text(caplog, flow_states):
    return caplog.text + json.dumps(flow_states)


@posix_only
def test_claude_sign_in_stores_the_token_and_never_shows_it(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin")
    ctx = _ctx(tmp_path, keystore=store)
    flow = es.start_sign_in(ctx, CLAUDE, str(program), es.CHOICE_PROFILE)
    states = [flow.state()]
    final = flow.wait(30)
    states.append(final)
    assert final["state"] == "done", final
    assert final["link"] == "https://claude.ai/oauth/authorize?code=true&state=fake"
    assert final["code_box"] is True
    assert raw == {("WIMI assistant", f"{UUID_A}:claude_plan"): FAKE_TOKEN}
    assert es.read_choice(ctx, CLAUDE) == es.CHOICE_PROFILE
    for piece in (FAKE_TOKEN, FAKE_TOKEN[-29:], FAKE_TOKEN[13:40]):
        assert piece not in _all_text(caplog, states)
    assert flow._parser.tail == ""


@posix_only
def test_the_computer_sign_in_is_stored_under_the_computer_account(tmp_path):
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin")
    ctx = _ctx(tmp_path, keystore=store)
    assert es.start_sign_in(ctx, CLAUDE, str(program), es.CHOICE_COMPUTER).wait(30)["state"] \
        == "done"
    assert raw == {("WIMI assistant", f"computer:{DEVICE}:claude_plan"): FAKE_TOKEN}
    assert es.read_choice(ctx, CLAUDE) == es.CHOICE_COMPUTER
    assert not (tmp_path / "home").exists()  # nothing in the student's ~/.claude
    second = _ctx(tmp_path, UUID_B, keystore=store)
    assert es.signin_status(second, CLAUDE)["offers"][0] == "use_computer"


@posix_only
def test_the_capture_stops_at_the_line_break_when_the_next_line_is_glued_on(tmp_path):
    """Wave 0 macOS item 3: spaces are cursor moves, so the next line's words
    run together; a capture that crossed the break took 22 more characters."""
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin", glue_next_line=True)
    flow = es.start_sign_in(_ctx(tmp_path, keystore=store), CLAUDE, str(program),
                            es.CHOICE_PROFILE)
    assert flow.wait(30)["state"] == "done"
    assert list(raw.values()) == [FAKE_TOKEN]


@posix_only
@pytest.mark.parametrize("bad", [FAKE_TOKEN[:-1], FAKE_TOKEN + "Storethistoken"])
def test_a_token_of_the_wrong_length_is_refused_and_never_shown(tmp_path, caplog, bad):
    caplog.set_level(logging.DEBUG)
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin", token=bad, glue_next_line=False)
    flow = es.start_sign_in(_ctx(tmp_path, keystore=store), CLAUDE, str(program),
                            es.CHOICE_PROFILE)
    final = flow.wait(30)
    assert final["state"] == "failed" and "nothing was saved" in final["message"]
    assert raw == {}
    assert bad[13:60] not in _all_text(caplog, [final])


@posix_only
def test_a_code_the_page_shows_can_be_pasted(tmp_path):
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin", wait_for_code=True)
    flow = es.start_sign_in(_ctx(tmp_path, keystore=store), CLAUDE, str(program),
                            es.CHOICE_PROFILE)
    import time
    for _ in range(100):
        if flow.state()["code_box"]:
            break
        time.sleep(0.05)
    with pytest.raises(es.SignInError):
        flow.submit_code("two\nlines")
    flow.submit_code("CODE-1234")
    assert flow.wait(30)["state"] == "done"
    assert list(raw.values()) == [FAKE_TOKEN]


@posix_only
def test_a_sign_in_can_be_cancelled_and_saves_nothing(tmp_path):
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin", wait_for_code=True)
    flow = es.start_sign_in(_ctx(tmp_path, keystore=store), CLAUDE, str(program),
                            es.CHOICE_PROFILE)
    flow.cancel()
    final = flow.wait(30)
    assert final["state"] == "cancelled" and raw == {}
    assert es.read_choice(_ctx(tmp_path), CLAUDE) is None


@posix_only
def test_a_sign_in_past_its_limit_is_ended(tmp_path):
    store, raw = fake_keystore()
    program = fake_claude(tmp_path / "bin", wait_for_code=True)
    flow = es.start_sign_in(_ctx(tmp_path, keystore=store), CLAUDE, str(program),
                            es.CHOICE_PROFILE, limit=0.5)
    final = flow.wait(30)
    assert final["state"] == "failed" and "five minutes" in final["message"]
    assert raw == {}


@posix_only
@pytest.mark.parametrize("device", [False, True])
def test_codex_sign_in_writes_its_own_file_in_the_profiles_folder(tmp_path, device):
    program = fake_codex(tmp_path / "bin", device=device)
    student = _plant_codex_student(tmp_path)
    before = _snapshot(student)
    ctx = _ctx(tmp_path)
    flow = es.start_sign_in(ctx, CODEX, str(program), es.CHOICE_PROFILE, device_code=device)
    final = flow.wait(30)
    assert final["state"] == "done", final
    assert final["link"] == "https://auth.openai.com/oauth/authorize?client=fake"
    if device:
        assert final["user_code"] == "WXYZ-12345"
        assert final["hint"] == es.DEVICE_CODE_SENTENCE
    home = es.profile_dir(ctx.app_data_dir, UUID_A, CODEX)
    assert es._own_codex_file(home / "auth.json")
    assert es.signin_status(ctx, CODEX)["source"] == "profile"
    assert _snapshot(student) == before


@posix_only
def test_signing_a_profile_in_separately_never_writes_through_a_link(tmp_path):
    program = fake_codex(tmp_path / "bin")
    student = _plant_codex_student(tmp_path)
    before = _snapshot(student)
    ctx = _ctx(tmp_path)
    es.choose_computer(ctx, CODEX)
    es.build_launch(ctx, CODEX, "/x")  # links the student's auth.json in
    assert es.start_sign_in(ctx, CODEX, str(program), es.CHOICE_PROFILE).wait(30)["state"] \
        == "done"
    assert _snapshot(student) == before
    assert es.signin_status(ctx, CODEX)["source"] == "profile"


@posix_only
def test_a_codex_sign_in_that_fails_says_so(tmp_path):
    program = fake_codex(tmp_path / "bin", fail=True)
    final = es.start_sign_in(_ctx(tmp_path), CODEX, str(program), es.CHOICE_PROFILE).wait(30)
    assert final["state"] == "failed" and "code 1" in final["message"]


def test_screen_text_turns_cursor_moves_into_spaces_and_breaks():
    assert es.screen_text("a\x1b[1Cb\x1b[2;1Hc\x1b[32md\x1b[0m\r\n") == "a b\ncd\n"


def test_the_module_imports_neither_qt_nor_database():
    source = Path(es.__file__).read_text(encoding="utf-8")
    assert "PyQt6" not in source
    assert "from database" not in source and "import database" not in source
