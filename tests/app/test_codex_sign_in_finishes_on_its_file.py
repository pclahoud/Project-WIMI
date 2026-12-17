"""#1265: a ChatGPT (Codex) sign-in finishes when its ``auth.json`` is there.

Machine B, release build, Windows: after *Sign this computer in through
WIMI* finished in the browser, Settings still read *"Not signed in with
ChatGPT yet"*; it changed only after leaving Settings and coming back. The
page redraws when the flow reports ``done`` (Claude's does, on the same
run). Claude's flow ends on the token it prints; Codex's waited for the
terminal to report the program's end with exit code 0, and on Windows
(ConPTY through pywinpty) neither is reliably seen. These fakes play a
terminal that behaves that way: no end reported, or an end with no exit code.

No program runs, no file holds a real sign-in, nothing reaches OpenAI.
"""
from __future__ import annotations

import time

from app.assistant import engine_signin as es
from app.assistant.engine_install import CODEX
from tests.app._engine_fakes import fake_keystore

DEVICE = "device-1"
LINK = ("If your browser did not open, navigate to this URL:\r\n"
        "https://auth.openai.com/oauth/authorize?client=fake\r\n")


def _ctx(tmp_path):
    return es.SignInContext(
        app_data_dir=tmp_path / "app_data", profile_uuid="uuid-a", device_id=DEVICE,
        keystore=fake_keystore()[0], system="windows",
        home=tmp_path / "home", env={"HOME": str(tmp_path / "home")},
        keychain_has=lambda service: False)


class WindowsLikeTerminal:
    """Prints the link, writes ``auth.json`` a moment later, then either
    keeps reading as empty forever (``ends=False``: the end never reported)
    or reports the end with no exit code (``ends=True``)."""

    def __init__(self, env, *, ends: bool, writes: bool = True):
        self.home = env["CODEX_HOME"]
        self.ends = ends
        self.writes = writes
        self.reads = 0
        self.killed = False

    def read(self, timeout=0.2):
        self.reads += 1
        time.sleep(0.02)
        if self.reads == 1:
            return LINK
        if self.reads == 5 and self.writes:
            with open(f"{self.home}/auth.json", "w") as handle:
                handle.write('{"fake": "sign-in"}')
        if self.ends and self.reads > 8:
            return None
        return ""

    def write(self, text):
        pass

    def exit_code(self):
        return None

    def kill(self):
        self.killed = True


def _start(tmp_path, scope, **terminal):
    made = []

    def factory(argv, env, cwd):
        made.append(WindowsLikeTerminal(env, **terminal))
        return made[0]

    ctx = _ctx(tmp_path)
    flow = es.start_sign_in(ctx, CODEX, "/fake/codex", scope, terminal_factory=factory,
                            limit=20.0)
    return ctx, flow, made


def test_a_computer_sign_in_finishes_though_the_program_end_is_never_seen(tmp_path):
    ctx, flow, made = _start(tmp_path, es.CHOICE_COMPUTER, ends=False)
    final = flow.wait(15)
    assert final["state"] == "done", final
    assert made[0].killed
    status = es.signin_status(ctx, CODEX)
    assert status["source"] == "wimi", status
    assert status["status"].startswith("Signed in with ChatGPT, using this computer's sign-in"), status


def test_a_sign_in_whose_end_has_no_exit_code_is_done_when_its_file_is_new(tmp_path):
    ctx, flow, _ = _start(tmp_path, es.CHOICE_PROFILE, ends=True)
    final = flow.wait(15)
    assert final["state"] == "done", final
    assert es.signin_status(ctx, CODEX)["source"] == "profile"


def test_an_older_file_is_not_read_as_a_finished_sign_in(tmp_path):
    """A profile signing in again over its own ``auth.json``: a program that
    ends without writing a new one has not signed in."""
    home = es.profile_dir(tmp_path / "app_data", "uuid-a", CODEX)
    home.mkdir(parents=True)
    (home / "auth.json").write_text('{"fake": "older"}')
    _, flow, _ = _start(tmp_path, es.CHOICE_PROFILE, ends=True, writes=False)
    final = flow.wait(15)
    assert final["state"] == "failed", final
    assert "Nothing was saved" in final["message"]
