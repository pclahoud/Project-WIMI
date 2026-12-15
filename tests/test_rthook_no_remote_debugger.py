"""The release build's runtime hook drops Qt WebEngine's remote-debugger
environment (#1080). Unit tests of the hook's function; the built artifact is
checked by ``tests/test_release_build_refuses_test_mode.py`` with
``WIMI_RELEASE_BINARY``."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

HOOK = Path(__file__).resolve().parents[1] / "packaging" / "rthook_no_remote_debugger.py"


@pytest.fixture(scope="module")
def strip():
    spec = importlib.util.spec_from_file_location("rthook_no_remote_debugger", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # not frozen here, so it changes nothing
    return module.strip_debugger


def test_a_release_drops_the_debugger_variable(strip):
    env = {"QTWEBENGINE_REMOTE_DEBUGGING": "12050", "PATH": "x"}
    assert strip(env, is_test_build=False) == ["QTWEBENGINE_REMOTE_DEBUGGING"]
    assert env == {"PATH": "x"}


def test_a_release_drops_only_the_debugger_flags(strip):
    env = {"QTWEBENGINE_CHROMIUM_FLAGS":
           "--disable-gpu --remote-debugging-port=9222 --remote-debugging-address=0.0.0.0"}
    removed = strip(env, is_test_build=False)
    assert env["QTWEBENGINE_CHROMIUM_FLAGS"] == "--disable-gpu"
    assert removed == ["--remote-debugging-port=9222", "--remote-debugging-address=0.0.0.0"]


def test_flags_that_were_only_the_debugger_leave_no_empty_variable(strip):
    env = {"QTWEBENGINE_CHROMIUM_FLAGS": "--remote-debugging-pipe"}
    strip(env, is_test_build=False)
    assert "QTWEBENGINE_CHROMIUM_FLAGS" not in env


def test_a_test_build_keeps_everything(strip):
    env = {"QTWEBENGINE_REMOTE_DEBUGGING": "12050",
           "QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu --remote-debugging-port=9222"}
    before = dict(env)
    assert strip(env, is_test_build=True) == []
    assert env == before


def test_nothing_to_strip_changes_nothing(strip):
    env = {"QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu"}
    assert strip(env, is_test_build=False) == []
    assert env == {"QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu"}


def test_the_hook_runs_only_in_a_frozen_bundle():
    """Run from a checkout (not frozen) it must change nothing, or importing
    it in a development run would strip the harness's own settings."""
    text = HOOK.read_text(encoding="utf-8")
    assert "if getattr(sys, 'frozen', False):" in text
    assert "getattr(sys, '_wimi_test_build', False)" in text
