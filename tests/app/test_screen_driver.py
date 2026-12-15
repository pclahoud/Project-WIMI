"""#984 Wave 5: the screen driver's rules, without an event loop.

``ScreenChannel`` is everything the driver does that is not Qt; the tests
hand it a ``post`` that delivers on another thread, as the queued signal
does, and an ``emit`` standing in for ``assistantEvent``.

* The allowlist has no save, delete, submit or profile switch, and
  ``ai_screen.js`` carries the same list.
* A command for another profile than the window's is refused.
* A token is one-use, expires, and is no good after a profile switch.
* No answer in time is ``screen_not_ready``; a command sent from the GUI
  thread is refused rather than deadlocking.
* The driver imports nothing from ``database``, and nothing on this path
  loads a page for the assistant.
"""
from __future__ import annotations

import ast
import json
import re
import threading
from pathlib import Path

import pytest

from app.screen_driver import ACTIONS, MODES, NOT_AVAILABLE, ScreenChannel

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / "src" / "app" / "screen_driver.py"
AI_SCREEN = ROOT / "src" / "web" / "js" / "ai_screen.js"

FORBIDDEN = ("save", "delete", "remove", "submit", "accept", "reject",
             "profile", "switch", "write", "apply", "undo", "eval", "load")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _channel(user_id=7, page=None, clock=None, on_gui_thread=lambda: False):
    """A channel whose 'page' answers in a thread, like the real GUI."""
    sent = []
    state = {"user_id": user_id}

    def emit(text):
        command = json.loads(text)
        sent.append(command)
        if page is not None:
            answer = page(command)
            if answer is not None:
                threading.Thread(target=channel.resolve,
                                 args=(command["command_id"], answer)).start()

    def post(text):
        threading.Thread(target=channel.deliver, args=(text,)).start()

    channel = ScreenChannel(post=post, emit=emit,
                            open_user_id=lambda: state["user_id"],
                            on_gui_thread=on_gui_thread,
                            clock=clock or Clock())
    return channel, sent, state


def test_the_allowlist_matches_ai_screen_js_and_holds_nothing_that_writes():
    js = AI_SCREEN.read_text(encoding="utf-8")
    match = re.search(r"const ACTIONS = \[([^\]]*)\];", js)
    assert match, "ai_screen.js must declare its ACTIONS list"
    js_actions = tuple(re.findall(r"'([a-z_]+)'", match.group(1)))
    assert js_actions == ACTIONS
    for action in ACTIONS:
        for word in FORBIDDEN:
            assert word not in action, (action, word)
    # #1104 (owner, 2026-11-23: "move at once"): the outside client's
    # "offer" mode, a Go there box, is gone; every client moves directly.
    assert MODES == ("direct",)


def test_the_offer_is_gone_from_the_channel_and_the_page():
    """#1104 removed #984 answer 18's Go there offer. The channel refuses the
    old mode rather than passing it on, and the page carries no offer box,
    so a stale caller cannot bring it back by sending ``mode: offer``."""
    posted = []
    channel = ScreenChannel(post=posted.append, emit=lambda _t: None,
                            open_user_id=lambda: 7)
    reply = channel.request({"action": "navigate", "url": "calendar.html",
                             "user_id": 7, "mode": "offer"}, timeout=0.05)
    assert reply["code"] == "not_allowed" and posted == []
    js = AI_SCREEN.read_text(encoding="utf-8")
    assert "showOffer" not in js and "ai-screen-offer" not in js
    assert "Unknown mode." in js  # the page refuses any mode but direct


def test_the_driver_imports_nothing_from_database():
    tree = ast.parse(DRIVER.read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    assert names, "the walk found no imports at all"
    assert not [n for n in names if n.split(".")[0] == "database"], names


def test_nothing_on_the_screen_path_loads_a_page():
    """The page leaves itself; a scripted unload of a dirty form wedges the
    tab (CLAUDE.md). load_page / setUrl / .load( must not appear."""
    paths = [DRIVER, ROOT / "src" / "mcp_tools" / "screens.py",
             ROOT / "src" / "mcp_tools" / "bank_page.py",  # #1078
             ROOT / "src" / "app" / "bridge_domains" / "screen.py"]
    for path in paths:
        code = "\n".join(l for l in path.read_text(encoding="utf-8").splitlines()
                         if not l.strip().startswith("#"))
        code = re.sub(r'"""[\s\S]*?"""', "", code)
        for banned in ("load_page", "setUrl(", ".load(", "runJavaScript"):
            assert banned not in code, (path.name, banned)


def test_a_command_reaches_the_page_and_its_answer_comes_back():
    channel, sent, _ = _channel(page=lambda c: {"ok": True, "status": "here",
                                                "route": "dashboard"})
    result = channel.request({"action": "status", "user_id": 7}, timeout=2)
    assert result == {"ok": True, "status": "here", "route": "dashboard"}
    assert sent[0]["kind"] == "screen" and sent[0]["action"] == "status"


def test_a_command_for_another_profile_is_refused():
    channel, sent, state = _channel(page=lambda c: {"ok": True})
    state["user_id"] = 8
    result = channel.request({"action": "status", "user_id": 7}, timeout=2)
    assert result["code"] == "profile_mismatch"
    assert sent == [], "nothing may reach the page for another profile"


def test_no_open_profile_is_refused():
    channel, sent, state = _channel(page=lambda c: {"ok": True})
    state["user_id"] = None
    assert channel.request({"action": "status", "user_id": 7}, timeout=2)["code"] == "no_open_profile"
    assert sent == []


def test_an_action_off_the_list_never_leaves_python():
    channel, sent, _ = _channel(page=lambda c: {"ok": True})
    for action in ("save", "delete", "submit", "switch_profile"):
        assert channel.request({"action": action, "user_id": 7}, timeout=1)["code"] == "not_allowed"
    assert sent == []


def test_no_answer_is_screen_not_ready():
    channel, _, _ = _channel(page=lambda c: None)
    result = channel.request({"action": "status", "user_id": 7}, timeout=0.2)
    assert result["code"] == "screen_not_ready"


def test_a_command_from_the_gui_thread_is_refused_not_deadlocked():
    channel, sent, _ = _channel(on_gui_thread=lambda: True)
    assert channel.request({"action": "status", "user_id": 7})["code"] == "wrong_thread"
    assert sent == []


def test_a_navigation_carries_a_one_use_token_for_its_arrival():
    channel, sent, _ = _channel(page=lambda c: {"ok": True, "status": "left"})
    channel.request({"action": "navigate", "user_id": 7, "url": "index.html",
                     "arrival": {"prefill": {"proposal_id": 3}}, "mode": "direct"},
                    timeout=2)
    token = sent[0]["token"]
    assert "arrival" not in sent[0], "the payload is pulled with the token, never pushed"
    assert sent[0]["expires_in_s"] == ScreenChannel.TOKEN_TTL_S
    assert channel.take_token(token) == {"prefill": {"proposal_id": 3}}
    assert channel.take_token(token) is None


def test_a_token_expires():
    clock = Clock()
    channel, _, _ = _channel(clock=clock)
    token = channel.issue_token({"x": 1}, 7)
    clock.now += ScreenChannel.TOKEN_TTL_S + 1
    assert channel.take_token(token) is None


def test_a_token_is_no_good_after_a_profile_switch():
    channel, _, state = _channel()
    token = channel.issue_token({"x": 1}, 7)
    state["user_id"] = 9
    assert channel.take_token(token) is None


def test_a_refused_navigation_spends_its_token():
    channel, sent, _ = _channel(page=lambda c: {"ok": False, "code": "unsaved_changes"})
    result = channel.request({"action": "navigate", "user_id": 7, "url": "index.html",
                              "mode": "direct"}, timeout=2)
    assert result["code"] == "unsaved_changes"
    assert channel.take_token(sent[0]["token"]) is None


def test_the_stable_string():
    assert NOT_AVAILABLE == "screen control not available"


def test_a_command_delivered_after_the_tool_gave_up_is_dropped():
    """The GUI thread got to a command only after request() had timed out
    and answered screen_not_ready: it must not then move the screen or
    leave a live token behind that answer."""
    posted, emitted = [], []
    channel = ScreenChannel(post=posted.append, emit=emitted.append,
                            open_user_id=lambda: 7)
    reply = channel.request({"action": "navigate", "url": "calendar.html",
                             "user_id": 7, "mode": "direct"}, timeout=0.05)
    assert reply["code"] == "screen_not_ready"
    channel.deliver(posted[0])
    assert emitted == []
    assert channel._tokens == {}
