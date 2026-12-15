"""The assistant's control of the question bank pane, without Qt (#1079).

Owner, 2026-11-21 (#1079 comment 14555): "Yes, full control", with four
safeguards: its own switch, off by default; every action a line in the
chat; Stop halts it; and a confirmation before a click whose label looks
irreversible, decided by the button's text.

This file covers the rules and the tools' logic with a stand-in window
driver; ``test_browser_pane_control.py`` drives the real pane in Qt.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

from app.assistant.conversation import Conversation, bank_read_notice
from app.assistant.loop import summarise_tool_result
from app.browser_control import (
    BROWSER_TOOL_NAMES, BrowserConfirmations, KEYS, canonical_key,
    looks_irreversible, short_label, web_address,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


# -- the irreversible-label rule ------------------------------------------------

@pytest.mark.parametrize("label", [
    "Submit", "Submit answers", "SUBMIT ANSWERS", "End Block", "End block",
    "End", "End test", "Finish", "Finish block", "Reset", "Reset test",
    "Delete", "Delete note", "Remove", "Clear answers", "Discard", "Erase",
    "Pay now", "Buy", "Purchase subscription", "Checkout", "Confirm",
    "Log out", "Sign out", "Logout", "Exit test", "Exit block",
    "Start over", "Unsubscribe", "Submit feedback", "  submit\n answers ",
])
def test_these_labels_ask_first(label):
    assert looks_irreversible(label)


@pytest.mark.parametrize("label", [
    "Next", "Previous", "Mark", "Show explanation", "Lab values", "Settings",
    "Endocrine", "Submitted", "Weekend review", "Calendar", "Recent",
    "Blocked", "Ending", "Pause", "Suspend", "Exit full screen", "Yes", "OK",
    "", "Clearance (renal)", "Resettlement",
])
def test_these_do_not(label):
    assert not looks_irreversible(label)


def test_yes_in_a_dialog_about_ending_the_block_asks():
    dialog = "End block? You will not be able to change your answers. Yes No"
    assert looks_irreversible("Yes", dialog)
    assert looks_irreversible("OK", dialog)
    assert looks_irreversible("I'm sure", dialog)
    assert not looks_irreversible("No", dialog)
    assert not looks_irreversible("Cancel", dialog)
    # The same "Yes" under a harmless question does not ask.
    assert not looks_irreversible("Yes", "Show the explanation? Yes No")


# -- addresses and keys ---------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("https://www.uworld.com/app", "https://www.uworld.com/app"),
    ("http://127.0.0.1:8000/a", "http://127.0.0.1:8000/a"),
    ("uworld.com/app/index.html", "https://uworld.com/app/index.html"),
    ("  HTTPS://example.org  ", "HTTPS://example.org"),
])
def test_web_addresses_open(text, expected):
    assert web_address(text) == (True, expected)


@pytest.mark.parametrize("text", [
    "javascript:alert(1)", "JaVaScRiPt:alert(1)", "file:///etc/passwd",
    "data:text/html,<b>x</b>", "blob:https://x/1", "about:blank",
    "chrome://settings", "view-source:https://x", "ftp://x.org/a",
    "", "   ", "https://", "https://exa mple.org", "localhost:8000",
])
def test_everything_else_is_refused(text):
    ok, message = web_address(text)
    assert not ok and message


def test_the_key_allow_list():
    assert set(KEYS) == {"Enter", "Tab", "Escape", "ArrowUp", "ArrowDown",
                         "ArrowLeft", "ArrowRight", "PageUp", "PageDown",
                         "Home", "End", "Space"}
    assert canonical_key("enter") == "Enter"
    assert canonical_key("Return") == "Enter"
    assert canonical_key("esc") == "Escape"
    assert canonical_key("pagedown") == "PageDown"
    for refused in ("Delete", "Backspace", "F5", "a", "Ctrl+A", "Meta", ""):
        assert canonical_key(refused) is None, refused


def test_short_label():
    assert short_label("  a\n b  ") == "a b"
    cut = short_label("x" * 100, 40)
    assert len(cut) == 40 and cut.endswith("…")


# -- the confirmation handshake ---------------------------------------------------

def _broker(timeout=2.0):
    broker = BrowserConfirmations(timeout_s=timeout)
    events = []
    broker.notify = events.append
    return broker, events


def _ask(broker, box, **kw):
    box["outcome"] = broker.request(action="click", label="Submit answers",
                                    host="bank.example", **kw)


def _wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while not pred() and time.monotonic() < end:
        time.sleep(0.01)
    return pred()


@pytest.mark.parametrize("allow, outcome", [(True, "allow"), (False, "deny")])
def test_the_students_answer_decides(allow, outcome):
    broker, events = _broker()
    box = {}
    worker = threading.Thread(target=_ask, args=(broker, box))
    worker.start()
    assert _wait_for(lambda: events)
    asked = events[0]
    assert asked["kind"] == "browser_confirm" and asked["label"] == "Submit answers"
    assert asked["host"] == "bank.example" and len(asked["id"]) >= 16
    assert broker.pending()[0]["id"] == asked["id"]
    assert broker.answer(asked["id"], allow) is True
    worker.join(3)
    assert box["outcome"] == outcome
    assert events[-1] == {"kind": "browser_confirm_closed", "id": asked["id"],
                          "outcome": outcome}
    assert broker.pending() == []
    assert broker.answer(asked["id"], True) is False, "answered once only"


def test_no_answer_is_no():
    broker, events = _broker(timeout=0.2)
    box = {}
    _ask(broker, box)
    assert box["outcome"] == "timeout"
    assert events[-1]["outcome"] == "timeout"


def test_stop_ends_the_wait_and_refuses_what_comes_after():
    broker, events = _broker(timeout=30)
    halted = []
    broker.on_stop.append(lambda: halted.append(True))
    box = {}
    worker = threading.Thread(target=_ask, args=(broker, box))
    start = time.monotonic()
    worker.start()
    assert _wait_for(lambda: events)
    broker.stop()
    worker.join(3)
    assert box["outcome"] == "stopped" and time.monotonic() - start < 5
    assert halted == [True]
    assert broker.stopped
    again = {}
    _ask(broker, again)
    assert again["outcome"] == "stopped", "after Stop, nothing more is asked"
    broker.begin_turn()
    assert not broker.stopped


def test_with_no_panel_there_is_no_one_to_ask():
    broker = BrowserConfirmations(timeout_s=5)
    assert broker.request(action="click", label="Submit", host="h") == "no_panel"


def test_an_unknown_id_decides_nothing():
    broker, _events = _broker()
    assert broker.answer("not-an-id", True) is False


# -- the tools, with a stand-in window -------------------------------------------

class FakeDriver:
    """Answers browser_action like the pane would, and records the calls."""

    def __init__(self, label="Next", **found):
        self.calls = []
        self.confirmations = BrowserConfirmations(timeout_s=found.pop("timeout", 2.0))
        self.label = label
        self.found = found
        self.active = {"label": "Search", "kind": "input", "editable": True,
                       "password": False, "dialog_text": "", "form_submit_label": ""}

    def browser_action(self, action, args, timeout=None):
        self.calls.append((action, args))
        base = {"ok": True, "host": "bank.example", "title": "Block 3"}
        if action == "resolve":
            return {**base, "label": self.label, "kind": "button", "editable": False,
                    "password": False, "dialog_text": "", "disabled": False, "count": 1,
                    **self.found}
        if action == "active":
            return {**base, **self.active}
        if action == "type":
            return {**base, "typed_chars": len(args["text"])}
        return base

    def actions(self):
        return [a for a, _ in self.calls]


@pytest.fixture
def profile(tmp_path):
    from database import MasterDatabase, UserDatabase
    from mcp_tools.context import ServedProfile
    from tests.app._mcp_seed import seed_profile
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    seeded = seed_profile(master, "cleo")
    device = master.get_device_id()

    def switch(on: bool):
        db = UserDatabase(seeded.db_path, seeded.user_id, "cleo", device_id=device)
        try:
            db.update_device_settings(browser_control_enabled=1 if on else 0)
        finally:
            db.close()

    served = ServedProfile(seeded.user_id, "cleo", seeded.db_path, device, "open_in_wimi")
    switch(True)
    yield {"served": served, "data": tmp_path / "data", "switch": switch}
    master.close()


def _server(profile, driver):
    from app.assistant.client import build_panel_server, panel_context
    ctx = panel_context(app_data_dir=profile["data"], profile_resolver=lambda: profile["served"],
                        student_messages=lambda: [], screen=lambda: driver, dev_tools=False)
    return build_panel_server(ctx)


def _call(profile, driver, name, args=None):
    from tests.app._mcp_seed import call_text_in_memory
    return json.loads(asyncio.run(call_text_in_memory(_server(profile, driver), name, args or {})))


def test_every_windowed_transport_has_the_tools_and_stdio_does_not(tmp_path):
    """#1104 moved this from panel-only: the in-app SSE / Streamable HTTP
    server lists the nine tools too; stdio, which has no pane, never does."""
    from app.assistant.client import panel_context
    from mcp_server import build_server
    from mcp_tools.context import ServerContext, stdio_context
    from tests.app._mcp_seed import surface_in_memory

    def no_profile():
        raise AssertionError("listing tools must not open a profile")

    def names(ctx):
        return set(asyncio.run(surface_in_memory(build_server(ctx)))["tools"])

    assert not names(stdio_context(tmp_path)) & set(BROWSER_TOOL_NAMES)
    assert set(BROWSER_TOOL_NAMES) <= names(ServerContext(
        app_data_dir=tmp_path, profile_resolver=no_profile, transport="in-app"))
    assert set(BROWSER_TOOL_NAMES) <= names(panel_context(
        app_data_dir=tmp_path, profile_resolver=no_profile, student_messages=[]))


@pytest.mark.parametrize("name, args", [
    ("bank_navigate", {"url": "https://bank.example/"}), ("bank_back", {}),
    ("bank_reload", {}), ("bank_scroll", {}), ("bank_find", {"text": "Next"}),
    ("bank_click", {"label": "Next"}), ("bank_type", {"text": "x"}),
    ("bank_press_key", {"key": "Enter"}),
])
def test_with_the_switch_off_the_window_is_never_asked(profile, name, args):
    profile["switch"](False)
    driver = FakeDriver()
    body = _call(profile, driver, name, args)
    assert body["code"] == "browser_control_off", body
    assert "Control the bank page" in body["error"] and "Settings" in body["error"]
    assert driver.calls == []


def test_a_plain_click_is_done_and_shown(profile):
    driver = FakeDriver(label="Next")
    body = _call(profile, driver, "bank_click", {"label": "Next"})
    assert body["ok"] and body["label"] == "Next", body
    assert driver.actions() == ["resolve", "click"]
    assert driver.calls[1][1] == {"expect_label": "Next"}
    assert body["notice"] == "The assistant clicked “Next” on bank.example"
    assert driver.confirmations.pending() == []


def _click_with_answer(profile, driver, answer):
    """Click "Submit answers" while a thread plays the student."""
    asked = []
    driver.confirmations.notify = asked.append

    def student():
        if not _wait_for(lambda: asked):
            return
        if answer == "allow":
            driver.confirmations.answer(asked[0]["id"], True)
        elif answer == "deny":
            driver.confirmations.answer(asked[0]["id"], False)
        elif answer == "stop":
            driver.confirmations.stop()
    threading.Thread(target=student, daemon=True).start()
    return _call(profile, driver, "bank_click", {"label": "Submit answers"}), asked


def test_an_irreversible_click_waits_for_allow(profile):
    driver = FakeDriver(label="Submit answers")
    body, asked = _click_with_answer(profile, driver, "allow")
    assert asked and asked[0]["label"] == "Submit answers"
    assert body["ok"], body
    assert driver.actions() == ["resolve", "click"]


@pytest.mark.parametrize("answer, code", [
    ("deny", "not_allowed"), ("timeout", "not_answered"), ("stop", "stopped")])
def test_without_allow_the_click_does_not_happen(profile, answer, code):
    driver = FakeDriver(label="Submit answers", timeout=0.3)
    body, asked = _click_with_answer(profile, driver, answer)
    assert asked, "the student was never asked"
    assert body["code"] == code, body
    assert "click" not in driver.actions(), driver.calls
    if answer != "stop":
        assert "Submit answers" in body["error"]


def test_after_stop_every_action_is_refused_until_the_next_message(profile):
    driver = FakeDriver()
    driver.confirmations.stop()
    body = _call(profile, driver, "bank_find", {"text": "Next"})
    assert body["code"] == "stopped" and driver.calls == []
    driver.confirmations.begin_turn()
    assert _call(profile, driver, "bank_find", {"text": "Next"})["ok"]


def test_enter_on_a_submit_button_asks(profile):
    driver = FakeDriver(timeout=0.2)
    driver.active = {"label": "End Block", "kind": "button", "editable": False,
                     "password": False, "dialog_text": "", "form_submit_label": ""}
    driver.confirmations.notify = lambda ev: None
    body = _call(profile, driver, "bank_press_key", {"key": "Enter"})
    assert body["code"] == "not_answered", body
    assert "press_key" not in driver.actions()


def test_enter_in_a_form_whose_submit_looks_irreversible_asks(profile):
    driver = FakeDriver(timeout=0.2)
    driver.active.update(form_submit_label="Submit answers")
    driver.confirmations.notify = lambda ev: None
    assert _call(profile, driver, "bank_press_key", {"key": "Enter"})["code"] == "not_answered"
    driver.active.update(form_submit_label="Search")
    body = _call(profile, driver, "bank_press_key", {"key": "Enter"})
    assert body["ok"] and body["notice"] == "The assistant pressed Enter on bank.example"


def test_a_refused_key_never_reaches_the_window(profile):
    driver = FakeDriver()
    body = _call(profile, driver, "bank_press_key", {"key": "Delete"})
    assert body["code"] == "key_not_allowed" and driver.calls == []


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/hosts",
                                 "data:text/html,hi"])
def test_a_non_web_address_never_reaches_the_window(profile, url):
    driver = FakeDriver()
    body = _call(profile, driver, "bank_navigate", {"url": url})
    assert body["code"] == "not_a_web_address" and driver.calls == []


def test_what_typing_shows(profile):
    driver = FakeDriver()
    short = _call(profile, driver, "bank_type", {"text": "beta blockers"})
    assert short["notice"] == ("The assistant typed “beta blockers” into "
                               "“Search” on bank.example")
    long_text = "x" * 41
    longer = _call(profile, driver, "bank_type", {"text": long_text})
    assert long_text not in json.dumps(longer)
    assert longer["notice"] == "The assistant typed 41 characters into “Search” on bank.example"
    driver.active.update(password=True, label="Password")
    secret = _call(profile, driver, "bank_type", {"text": "hunter2"})
    assert "hunter2" not in json.dumps(secret)
    assert secret["notice"] == "The assistant typed into a password field on bank.example"


def test_typing_refuses_more_than_one_line_and_a_non_field(profile):
    driver = FakeDriver()
    assert _call(profile, driver, "bank_type", {"text": "a\nb"})["code"] == "one_line"
    assert driver.calls == []
    body = _call(profile, driver, "bank_type", {"text": "a", "label": "Next"})
    assert body["code"] == "not_a_field" and driver.actions() == ["resolve"]


def test_a_click_needs_exactly_one_target(profile):
    driver = FakeDriver()
    assert _call(profile, driver, "bank_click", {})["code"] == "one_target"
    assert _call(profile, driver, "bank_click", {"label": "a", "match": 1})["code"] == "one_target"
    assert driver.calls == []


# -- the line in the conversation -------------------------------------------------

def _reply(**extra):
    return json.dumps({"ok": True, "action": "click", "host": "bank.example",
                       "notice": "The assistant clicked “Next” on bank.example",
                       **extra})


def test_each_action_is_a_line():
    for name in BROWSER_TOOL_NAMES:
        out = summarise_tool_result(name, _reply(), False)
        assert out["notice"].startswith("The assistant clicked"), name


def test_a_refused_action_is_not_drawn_as_done():
    refused = json.dumps({"error": "off", "code": "browser_control_off"})
    assert bank_read_notice("bank_click", refused, False) is None
    assert bank_read_notice("bank_click", _reply(), True) is None
    assert bank_read_notice("list_exams", _reply(), False) is None


def test_the_transcript_keeps_each_action():
    conversation = Conversation()
    conversation.add_user("Open the next question")
    conversation.add_assistant("", [{"id": "c1", "name": "bank_click", "arguments": {}}])
    conversation.add_tool_result("c1", "bank_click", _reply())
    # #1079 follow-up: an action is drawn as its row.
    row = conversation.transcript()[1]
    assert row["role"] == "action" and row["action"]["verb"] == "Click", row
    assert row["action"]["state"] == "done"


# -- nothing but the student can switch it on or answer for them -------------------

def _code(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_no_tool_and_no_screen_path_can_change_the_switch_or_answer():
    src = ROOT / "src"
    reachable = sorted((src / "mcp_tools").glob("*.py")) + [
        src / "app" / "screen_driver.py", src / "app" / "bridge_domains" / "screen.py",
        src / "app" / "browser_pane_control.py", src / "web" / "js" / "ai_screen.js"]
    for path in reachable:
        code = _code(path)
        for banned in ("update_device_settings", "browser_control_enabled=",
                       "setBrowserControlEnabled", "answerBrowserConfirmation",
                       ".answer("):
            assert banned not in code, (path.name, banned)
    writers = sorted(p.name for p in (src / "app").rglob("*.py")
                     if "browser_control_enabled=" in _code(p))
    assert writers == ["assistant_panel.py", "assistant_settings.py"], writers
    answerers = sorted(p.name for p in (src / "app").rglob("*.py")
                       if "confirmations.answer(" in _code(p))
    assert answerers == ["assistant_panel.py"], answerers


def test_the_panel_answers_only_a_trusted_press():
    js = _code(ROOT / "src/web/js/assistant.js")
    body = js[js.index("async function answerConfirm"):]
    body = body[:body.index("\n    }\n")]
    assert "if (!event.isTrusted) return;" in body
    assert body.index("isTrusted") < body.index("answerBrowserConfirmation")
    assert "innerHTML" not in js


def test_no_assistant_can_propose_the_switch(tmp_path):
    from database import UserDatabase
    from database.exceptions import ValidationError
    db = UserDatabase(tmp_path / "u.db", 1, "u", device_id="dev-a")
    try:
        with pytest.raises(ValidationError, match="no assistant can propose it"):
            db.validate_preference_changes({"browser_control_enabled": True})
    finally:
        db.close()


# -- the student's two switches ---------------------------------------------------

def test_the_settings_slot_and_the_panel_slot_write_one_setting(tmp_path):
    from app.bridge import DatabaseBridge
    from app.bridge_domains.assistant_panel import AssistantPanelBridge
    from database import UserDatabase
    db = UserDatabase(tmp_path / "u.db", 1, "u", device_id="dev-a")
    try:
        bridge = DatabaseBridge(master_db=None, user_db=db)
        settings = lambda: json.loads(bridge.getAssistantSettings())["data"]  # noqa: E731
        assert settings()["browser_control_enabled"] is False
        assert json.loads(bridge.setBrowserControlEnabled(True))["data"][
            "browser_control_enabled"] is True
        assert db.is_browser_control_enabled() is True
        panel = AssistantPanelBridge(bridge)
        state = json.loads(panel.getPanelState())["data"]
        assert state["browser_control_enabled"] is True
        reply = json.loads(panel.setBrowserControlEnabled(False))
        assert reply["success"] and reply["data"]["browser_control_enabled"] is False
        assert settings()["browser_control_enabled"] is False
        assert db.is_bank_page_read_enabled() is False, "reading is a separate switch"
    finally:
        db.close()
    assert json.loads(DatabaseBridge(master_db=None, user_db=None)
                      .setBrowserControlEnabled(True))["success"] is False


def test_the_panels_stop_and_answer_reach_the_confirmations(tmp_path):
    from app.bridge_domains.assistant_panel import AssistantPanelBridge

    class Bridge:
        user_db = None
        _screen_driver = type("D", (), {})()

    bridge = Bridge()
    bridge._screen_driver.confirmations = BrowserConfirmations(timeout_s=5)
    panel = AssistantPanelBridge(bridge)
    events = []
    panel._from_jobs = events.append
    state = json.loads(panel.getPanelState())["data"]
    assert state["confirmations"] == []
    broker = bridge._screen_driver.confirmations
    broker.notify = events.append
    box = {}
    worker = threading.Thread(target=_ask, args=(broker, box))
    worker.start()
    assert _wait_for(lambda: events)
    pending_id = events[0]["id"]
    assert json.loads(panel.getPanelState())["data"]["confirmations"][0]["id"] == pending_id
    assert json.loads(panel.answerBrowserConfirmation(pending_id, True))["success"]
    worker.join(3)
    assert box["outcome"] == "allow"
    assert not json.loads(panel.answerBrowserConfirmation(pending_id, True))["success"]
    worker = threading.Thread(target=_ask, args=(broker, box))
    worker.start()
    assert _wait_for(lambda: len(events) >= 3)
    panel.cancel()
    worker.join(3)
    assert box["outcome"] == "stopped"


def test_the_message_bar_has_the_switch_beside_send():
    html = _code(ROOT / "src/web/html/assistant.html")
    actions = html[html.index('class="assistant-form-actions"'):]
    actions = actions[:actions.index('id="assistant-send"')]
    assert 'id="assistant-browser-toggle"' in actions
    assert "Control the bank page" in actions
    assert "checked" not in actions.replace('type="checkbox"', "")


def test_settings_offers_the_checkbox_with_its_costs():
    html = _code(ROOT / "src/web/html/settings.html")
    start = html.rindex('<div class="form-group">', 0, html.index('id="assistant_browser_control"'))
    box = html[start:]
    box = box[:box.index("</div>")]
    assert "Let WIMI control the question bank page" in box
    assert "terms of use may forbid automated use" in box
    assert "asks you in the panel" in box and "Stop halts it" in box
    assert "data-field" not in box
    assert "checked" not in box.replace('type="checkbox"', "")


# -- #1096: a menu's click-away backdrop ----------------------------------------------

class BackdropDriver(FakeDriver):
    """The pane's click answers as it does after clicking a backdrop away;
    with ``backdrop_label`` set, it first asks for that backdrop (a name that
    looks irreversible) until the click comes back with it allowed."""

    def __init__(self, label="Next", backdrop_label=None, **found):
        super().__init__(label, **found)
        self.backdrop_label = backdrop_label

    def browser_action(self, action, args, timeout=None):
        if action != "click":
            return super().browser_action(action, args, timeout)
        self.calls.append((action, args))
        base = {"ok": True, "host": "bank.example", "title": "Block 3"}
        if self.backdrop_label and args.get("backdrop_allowed") != self.backdrop_label:
            return {"ok": False, "code": "backdrop_needs_allow", "message": "asks",
                    "backdrop_label": self.backdrop_label}
        return {**base, "action": "click", "navigated": False, "closed_backdrop": True}


def test_a_click_past_a_menu_backdrop_says_so(profile):
    driver = BackdropDriver(label="Next")
    body = _call(profile, driver, "bank_click", {"label": "Next"})
    assert body["ok"] and body["closed_backdrop"] is True, body
    assert body["notice"] == ("The assistant closed a menu's backdrop, then clicked "
                              "“Next” on bank.example")
    assert driver.actions() == ["resolve", "click"]
    assert driver.confirmations.pending() == []


def test_typing_past_a_menu_backdrop_says_so(profile):
    driver = BackdropDriver(label="Search", editable=True)
    body = _call(profile, driver, "bank_type", {"text": "beta", "label": "Search"})
    assert body["ok"] and body["closed_backdrop"] is True, body
    assert body["notice"].startswith("The assistant closed a menu's backdrop, then typed")


def test_a_backdrop_whose_name_looks_irreversible_asks_first(profile):
    """The dismiss click asks only when the backdrop's own name looks
    irreversible (a nameless backdrop, the usual kind, never asks)."""
    driver = BackdropDriver(label="Next", backdrop_label="End block")
    asked = []
    driver.confirmations.notify = asked.append

    def student():
        if _wait_for(lambda: asked):
            driver.confirmations.answer(asked[0]["id"], True)
    threading.Thread(target=student, daemon=True).start()
    body = _call(profile, driver, "bank_click", {"label": "Next"})
    assert [a["label"] for a in asked if "label" in a] == ["End block"], asked
    assert body["ok"] and body["closed_backdrop"] is True, body
    assert driver.calls[-1][1] == {"expect_label": "Next", "backdrop_allowed": "End block"}


def test_a_backdrop_whose_name_looks_irreversible_is_not_clicked_on_dont(profile):
    driver = BackdropDriver(label="Next", backdrop_label="End block", timeout=0.3)
    asked = []
    driver.confirmations.notify = asked.append

    def student():
        if _wait_for(lambda: asked):
            driver.confirmations.answer(asked[0]["id"], False)
    threading.Thread(target=student, daemon=True).start()
    body = _call(profile, driver, "bank_click", {"label": "Next"})
    assert body["code"] == "not_allowed", body
    assert [args.get("backdrop_allowed") for a, args in driver.calls if a == "click"] == [None]


def test_the_row_says_the_backdrop_was_closed():
    from app.assistant.actions import finished_action
    reply = json.dumps({"ok": True, "label": "Next", "navigated": False,
                        "closed_backdrop": True, "host": "bank.example"})
    row = finished_action("bank_click", {"label": "Next"}, reply, False)["action"]
    assert row["result"] == "closed a menu’s backdrop, then done", row
    plain = json.dumps({"ok": True, "label": "Next", "navigated": False})
    assert finished_action("bank_click", {"label": "Next"}, plain, False)["action"][
        "result"] == "done"
