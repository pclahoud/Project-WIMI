"""An outside MCP client gets the assistant panel's tools (#1104).

Owner, 2026-11-23: *"i'd like for it to be 1-1 experience"*. An app
connected to the server WIMI runs (SSE or Streamable HTTP, the ``in-app``
transport) gets the screen moves at once, ``read_bank_page``, the nine
``bank_*`` tools and the memory writes, behind the panel's own switches;
stdio, which has no window, gets none of those. What an outside client does
in the pane is drawn on the pane's activity bar, which names the client,
holds its Stop until Resume and answers its Allow / Don't prompts. These
pin, through the MCP SDK's in-memory client with a stand-in window:

* registration per transport, including the real in-app server;
* the switches, for an outside client;
* Stop and Resume from the bar, and that the panel's Stop and the bar's are
  separate;
* an irreversible click asked on the bar, never in the panel;
* the client's name, cleaned for display and deciding nothing;
* an outside client's memory write, done on the GUI thread, and asked on the
  bar after the connection read the page.
"""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import time

import pytest

from app.browser_control import BROWSER_TOOL_NAMES, BrowserConfirmations
from app.outside_activity import (
    MAX_CLIENT_LABEL, UNKNOWN_CLIENT, OutsideActivity, client_label,
)
from mcp_tools.pane_access import OUTSIDE_STOPPED_MESSAGE, PANE_TRANSPORTS, STDIO_HINT

pytestmark = pytest.mark.unit

CLIENT = "Claude Desktop"
WRITES = {"remember", "update_memory", "forget_memory"}
# #1153 Wave 5: the question bank page's images are pane tools too.
PANE_TOOLS = set(BROWSER_TOOL_NAMES) | {"read_bank_page", "bank_list_images",
                                        "add_bank_image_to_entry"}


class FakeDriver:
    """The window: answers pane actions and page reads like the pane, and
    carries the panel's confirmations and the outside clients' activity."""

    def __init__(self, label="Next", timeout=2.0):
        self.calls = []
        self.confirmations = BrowserConfirmations(timeout_s=timeout)
        self.outside = OutsideActivity(timeout_s=timeout,
                                       abort=lambda: self.calls.append(("abort", {})))
        self.label = label

    def browser_action(self, action, args, timeout=None):
        self.calls.append((action, args))
        base = {"ok": True, "host": "bank.example", "title": "Block 3"}
        if action == "resolve":
            return {**base, "label": self.label, "kind": "button", "editable": False,
                    "password": False, "dialog_text": "", "disabled": False, "count": 1}
        if action == "find":
            return {**base, "total": 1, "matches": [{"n": 1, "label": "Next"}]}
        return base

    def read_bank_page(self, timeout=None):
        self.calls.append(("read", {}))
        return {"ok": True, "host": "bank.example", "title": "Block 3", "text": "Q1"}

    def actions(self):
        return [a for a, _ in self.calls]


@pytest.fixture
def profile(tmp_path):
    from database import MasterDatabase, UserDatabase
    from mcp_tools.context import ServedProfile
    from tests.app._mcp_seed import seed_profile
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    seeded = seed_profile(master, "otto")
    device = master.get_device_id()

    def settings(**fields):
        db = UserDatabase(seeded.db_path, seeded.user_id, "otto", device_id=device)
        try:
            db.update_device_settings(**fields)
        finally:
            db.close()

    settings(browser_control_enabled=1, bank_page_read_enabled=1)
    served = ServedProfile(seeded.user_id, "otto", seeded.db_path, device, "open_in_wimi")
    yield {"served": served, "data": tmp_path / "data", "settings": settings,
           "seeded": seeded}
    master.close()


def _outside_server(profile, driver, memory=None):
    from mcp_server import build_server
    from mcp_tools.context import ServerContext
    return build_server(ServerContext(
        app_data_dir=profile["data"], profile_resolver=lambda: profile["served"],
        transport="in-app", screen=lambda: driver, dev_tools=False, memory=memory))


def _call(server, name, args=None, client=CLIENT):
    from tests.app._mcp_seed import call
    return call(server, name, args or {}, client_name=client)


def _tools(ctx):
    from mcp_server import build_server
    from tests.app._mcp_seed import surface_in_memory
    return set(asyncio.run(surface_in_memory(build_server(ctx)))["tools"])


# -- registration per transport ------------------------------------------------

def test_the_panel_and_the_in_app_server_get_the_tools_and_stdio_does_not(tmp_path):
    from app.assistant.client import panel_context
    from mcp_tools.context import ServerContext, stdio_context

    def no_profile():
        raise AssertionError("listing tools must not open a profile")

    hop = lambda op, args: {}  # noqa: E731
    assert PANE_TRANSPORTS == ("panel", "in-app")
    in_app = _tools(ServerContext(app_data_dir=tmp_path, profile_resolver=no_profile,
                                  transport="in-app", memory=hop))
    panel = _tools(panel_context(app_data_dir=tmp_path, profile_resolver=no_profile,
                                 student_messages=[], memory=hop))
    stdio_ctx = stdio_context(tmp_path)
    stdio_ctx.memory = hop  # even with a hop forced on, stdio has no window
    stdio = _tools(stdio_ctx)
    assert PANE_TOOLS | WRITES <= in_app
    assert PANE_TOOLS | WRITES <= panel
    assert not (PANE_TOOLS | WRITES) & stdio
    # One tool list, the 1-1 the owner asked for, less ask_user, which is the
    # panel's alone (#1193 Wave 8, owner's Q11: "No, panel only"), and the
    # two progress tools, which draw a long job's steps in the panel (#1193
    # Wave 9): an outside client asks and lists its steps in its own chat.
    panel_only = {"ask_user", "set_progress_steps", "mark_progress_step"}
    assert panel_only <= panel and not panel_only & (in_app | stdio)
    assert in_app == panel - panel_only


def test_the_real_in_app_server_carries_the_outside_memory_hop(tmp_path):
    from app.bridge import DatabaseBridge
    from database import MasterDatabase
    from tests.app._mcp_seed import surface_in_memory
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    try:
        bridge = DatabaseBridge(master_db=master, user_db=None)
        tools = set(asyncio.run(surface_in_memory(bridge._build_in_app_mcp_server()))["tools"])
    finally:
        master.close()
    assert PANE_TOOLS | WRITES <= tools


def test_stdio_says_where_the_pane_and_screen_are():
    from mcp_server import INSTRUCTIONS
    assert "--mcp-server" in INSTRUCTIONS and "Streamable HTTP" in INSTRUCTIONS
    assert "Go there" not in INSTRUCTIONS
    assert "Settings, MCP Server" in STDIO_HINT


# -- the switches ----------------------------------------------------------------

def test_with_the_control_switch_off_an_outside_client_reaches_nothing(profile):
    profile["settings"](browser_control_enabled=0)
    driver = FakeDriver()
    for name, args in (("bank_find", {"text": "Next"}), ("bank_click", {"label": "Next"}),
                       ("bank_navigate", {"url": "https://bank.example/"})):
        body = _call(_outside_server(profile, driver), name, args)
        assert body["code"] == "browser_control_off", body
    assert driver.calls == [] and driver.outside.lines() == []


def test_with_the_read_switch_off_an_outside_client_reads_nothing(profile):
    profile["settings"](bank_page_read_enabled=0)
    driver = FakeDriver()
    body = _call(_outside_server(profile, driver), "read_bank_page")
    assert body["code"] == "bank_read_off", body
    assert driver.calls == [] and driver.outside.lines() == []


def test_the_proposing_switch_governs_an_outside_client(profile):
    profile["settings"](mcp_write_enabled=0)
    body = _call(_outside_server(profile, FakeDriver()), "propose_note",
                 {"content_html": "A loose thought"})
    assert body["code"] == "writes_off", body


def test_each_action_and_read_is_a_line_on_the_bar_with_the_panels_text(profile):
    driver = FakeDriver()
    events = []
    driver.outside.listener = events.append
    server = _outside_server(profile, driver)
    found = _call(server, "bank_find", {"text": "Next"})
    clicked = _call(server, "bank_click", {"label": "Next"})
    read = _call(server, "read_bank_page")
    assert found["ok"] and clicked["ok"] and read["host"] == "bank.example"
    assert driver.outside.lines() == [
        {"client": CLIENT, "text": found["notice"]},
        {"client": CLIENT, "text": "The assistant clicked “Next” on bank.example"},
        {"client": CLIENT, "text": "WIMI read the page at bank.example"},
    ]
    assert {"kind": "outside_acting", "client": CLIENT} in events
    # The panel draws from the reply; nothing is recorded for it.
    from app.assistant.client import build_panel_server, panel_context
    panel_driver = FakeDriver()
    ctx = panel_context(app_data_dir=profile["data"], profile_resolver=lambda: profile["served"],
                        student_messages=lambda: [], screen=lambda: panel_driver,
                        dev_tools=False)
    from tests.app._mcp_seed import call
    assert call(build_panel_server(ctx), "bank_find", {"text": "Next"})["ok"]
    assert panel_driver.outside.lines() == []


# -- Stop and Resume on the bar ------------------------------------------------------

def test_stop_on_the_bar_refuses_everything_from_that_client_until_resume(profile):
    driver = FakeDriver()
    server = _outside_server(profile, driver)
    driver.outside.stop(CLIENT)
    for name, args in (("bank_find", {"text": "Next"}), ("read_bank_page", {})):
        body = _call(server, name, args)
        assert body["code"] == "stopped" and body["error"] == OUTSIDE_STOPPED_MESSAGE, body
    assert driver.calls == []
    # Another client is not stopped by it.
    assert _call(server, "bank_find", {"text": "Next"}, client="Other app")["ok"]
    driver.calls.clear()
    # The panel's per-turn reset is not Resume.
    driver.confirmations.begin_turn()
    assert _call(server, "bank_find", {"text": "Next"})["code"] == "stopped"
    driver.outside.resume(CLIENT)
    assert _call(server, "bank_find", {"text": "Next"})["ok"]


def test_the_panels_stop_does_not_stop_an_outside_client(profile):
    driver = FakeDriver()
    driver.confirmations.stop()
    assert _call(_outside_server(profile, driver), "bank_find", {"text": "Next"})["ok"]


def test_stop_ends_the_action_under_way_only_for_the_client_acting():
    aborted = []
    outside = OutsideActivity(abort=lambda: aborted.append(1))
    with outside.acting(CLIENT):
        outside.stop("Other app")
        assert aborted == []
        outside.stop(CLIENT)
        assert aborted == [1]
    outside.resume(CLIENT)
    outside.stop(CLIENT)  # nothing under way now
    assert aborted == [1]


# -- Allow / Don't on the bar -----------------------------------------------------------

def _wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def _click_answered_on_the_bar(profile, driver, answer):
    asked = []
    driver.outside.listener = lambda e: asked.append(e) if e["kind"] == "browser_confirm" else None

    def student():
        if not _wait_for(lambda: asked):
            return
        if answer == "allow":
            driver.outside.answer(asked[0]["client"], asked[0]["id"], True)
        elif answer == "deny":
            driver.outside.answer(asked[0]["client"], asked[0]["id"], False)
        elif answer == "stop":
            driver.outside.stop(asked[0]["client"])
    threading.Thread(target=student, daemon=True).start()
    body = _call(_outside_server(profile, driver), "bank_click", {"label": "Submit answers"})
    return body, asked


def test_an_irreversible_click_is_asked_on_the_bar_and_allowed_there(profile):
    driver = FakeDriver(label="Submit answers")
    body, asked = _click_answered_on_the_bar(profile, driver, "allow")
    assert asked and asked[0]["client"] == CLIENT and asked[0]["label"] == "Submit answers"
    assert body["ok"], body
    assert driver.actions() == ["resolve", "click"]
    assert driver.confirmations.pending() == []  # never in the panel


@pytest.mark.parametrize("answer, code", [
    ("deny", "not_allowed"), ("timeout", "not_answered"), ("stop", "stopped")])
def test_without_allow_on_the_bar_the_click_does_not_happen(profile, answer, code):
    driver = FakeDriver(label="Submit answers", timeout=0.3)
    body, asked = _click_answered_on_the_bar(profile, driver, answer)
    assert asked, "the student was never asked"
    assert body["code"] == code, body
    assert "click" not in driver.actions(), driver.calls


def test_the_panel_cannot_answer_an_outside_clients_prompt(profile):
    driver = FakeDriver(label="Submit answers", timeout=0.4)
    asked = []
    driver.outside.listener = lambda e: asked.append(e) if e["kind"] == "browser_confirm" else None

    def panel_tries():
        if _wait_for(lambda: asked):
            driver.confirmations.answer(asked[0]["id"], True)
    threading.Thread(target=panel_tries, daemon=True).start()
    body = _call(_outside_server(profile, driver), "bank_click", {"label": "Submit answers"})
    assert body["code"] == "not_answered", body
    assert "click" not in driver.actions()


def test_with_no_bar_there_is_no_one_to_ask_and_no_click(profile):
    driver = FakeDriver(label="Submit answers")
    body = _call(_outside_server(profile, driver), "bank_click", {"label": "Submit answers"})
    assert body["code"] == "no_one_to_ask", body
    assert "click" not in driver.actions()


# -- the client's name ---------------------------------------------------------------

@pytest.mark.parametrize("raw, shown", [
    ("Claude Desktop", "Claude Desktop"),
    ("  Claude\n\tCode  ", "Claude Code"),
    ("Evil‮ppa", "Evil ppa"),            # a bidi override is not drawn
    ("<b>bold</b>", "<b>bold</b>"),           # kept as text; the bar draws plain text
    ("", UNKNOWN_CLIENT), ("\n​", UNKNOWN_CLIENT), (None, UNKNOWN_CLIENT),
    (42, UNKNOWN_CLIENT),
])
def test_the_client_name_is_cleaned_for_display(raw, shown):
    assert client_label(raw) == shown


def test_a_long_client_name_is_cut():
    shown = client_label("x" * 500)
    assert len(shown) == MAX_CLIENT_LABEL and shown.endswith("…")


def test_the_name_decides_nothing(profile):
    """A client calling itself the panel is still an outside client: its
    Stop is the bar's and its line goes on the bar."""
    from app.assistant.client import PANEL_CLIENT_NAME
    driver = FakeDriver()
    driver.confirmations.stop()  # the panel is stopped; an outside client is not
    server = _outside_server(profile, driver)
    assert _call(server, "bank_find", {"text": "Next"}, client=PANEL_CLIENT_NAME)["ok"]
    assert driver.outside.lines()[0]["client"] == PANEL_CLIENT_NAME


def test_every_label_on_the_bar_is_plain_text():
    """The bar is Qt chrome; a QLabel on AutoText renders markup in a
    client's name. Read from the source, since this file runs no Qt."""
    from pathlib import Path
    import re
    source = (Path(__file__).resolve().parents[2] / "src" / "app"
              / "browser_pane_activity.py").read_text(encoding="utf-8")
    labels = re.findall(r"(\w+) = (_plain\()?QLabel\(", source)
    assert labels and all(wrapped for _name, wrapped in labels), labels
    assert "setTextFormat(Qt.TextFormat.PlainText)" in source
    assert "RichText" not in source and "setHtml" not in source


# -- memory, shared ----------------------------------------------------------------------

class GuiThread:
    """WIMI's GUI thread, as the screen driver's call_on_gui reaches it: a
    queue drained on the main thread while the tool runs on a worker."""

    def __init__(self):
        self.q = queue.Queue()
        self.ran_on_main = []

    def post(self, fn):
        self.q.put(fn)

    def drain_while(self, worker):
        while worker.is_alive() or not self.q.empty():
            try:
                fn = self.q.get(timeout=0.02)
            except queue.Empty:
                continue
            self.ran_on_main.append(threading.current_thread() is threading.main_thread())
            fn()


@pytest.fixture
def window(profile):
    """A DatabaseBridge with the profile open and a screen driver whose GUI
    hop is :class:`GuiThread`."""
    from app.bridge import DatabaseBridge
    from app.screen_driver import ScreenChannel
    from database import MasterDatabase, UserDatabase
    master = MasterDatabase(data_dir=profile["data"], error_logger=None)
    seeded = profile["seeded"]
    db = UserDatabase(seeded.db_path, seeded.user_id, "otto", device_id=master.get_device_id())
    bridge = DatabaseBridge(master_db=master, user_db=db)
    gui = GuiThread()
    driver = FakeDriver()
    driver.channel = ScreenChannel(post=lambda t: None, emit=lambda t: None,
                                   open_user_id=lambda: db.user_id, post_call=gui.post)
    bridge._screen_driver = driver
    yield {"bridge": bridge, "db": db, "gui": gui, "driver": driver}
    db.close()
    master.close()


def _run_on_worker(window, fn):
    box = {}

    def work():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    window["gui"].drain_while(worker)
    worker.join(5)
    if "error" in box:
        raise box["error"]
    return box["value"]


def _session_calls(server, calls, client=CLIENT):
    """Several tool calls on ONE MCP connection, as a real client makes them."""
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session

    async def go():
        out = []
        async with create_connected_server_and_client_session(
                server, client_info=types.Implementation(name=client, version="1")) as c:
            for name, args in calls:
                result = await c.call_tool(name, args)
                out.append(json.loads(result.content[0].text))
        return out
    return asyncio.run(go())


def test_an_outside_client_remembers_on_the_gui_thread(profile, window):
    bridge = window["bridge"]
    server = bridge._build_in_app_mcp_server()
    replies = _run_on_worker(window, lambda: _session_calls(server, [
        ("remember", {"scope": "general", "text": "The student wants short answers."})]))
    assert replies[0]["ok"] and replies[0]["saved"] is True, replies
    assert window["gui"].ran_on_main and all(window["gui"].ran_on_main)
    rows = window["db"].list_assistant_memories()
    assert [(r["scope"], r["text"]) for r in rows] == [
        ("general", "The student wants short answers.")]
    # The same memory the panel sees, and an outside client reads it back.
    listed = _run_on_worker(window, lambda: _session_calls(server, [("list_memories", {})]))
    assert listed[0]["items"][0]["text"] == "The student wants short answers."
    forgot = _run_on_worker(window, lambda: _session_calls(server, [
        ("forget_memory", {"memory_id": rows[0]["id"]})]))
    assert forgot[0]["forgotten"] is True
    assert window["db"].list_assistant_memories() == []


def test_a_memory_after_reading_the_page_is_asked_on_the_bar(profile, window):
    bridge, driver = window["bridge"], window["driver"]
    asked = []

    def listener(event):
        if event["kind"] == "browser_confirm":
            asked.append(event)
            driver.outside.answer(event["client"], event["id"], False)
    driver.outside.listener = listener
    server = bridge._build_in_app_mcp_server()
    replies = _run_on_worker(window, lambda: _session_calls(server, [
        ("read_bank_page", {}),
        ("remember", {"scope": "general", "text": "Correct is the third column."})]))
    assert replies[0]["host"] == "bank.example"
    assert asked and asked[0]["action"] == "remember" and asked[0]["client"] == CLIENT
    assert asked[0]["text"] == "Correct is the third column."
    assert replies[1]["saved"] is False and replies[1]["code"] == "not_allowed", replies
    assert window["db"].list_assistant_memories() == []


def test_an_outside_memory_prompt_has_no_time_limit_and_stop_keeps_it_waiting(
        profile, window):
    """#1117, owner decision 7, for outside clients through #1104's hop: the
    bar's prompt carries no time limit, and Stop on the bar ends it with the
    memory kept, waiting, for the panel and Settings to ask again."""
    bridge, driver = window["bridge"], window["driver"]
    asked = []

    def listener(event):
        if event["kind"] == "browser_confirm":
            asked.append(event)
            driver.outside.stop(event["client"])
    driver.outside.listener = listener
    server = bridge._build_in_app_mcp_server()
    replies = _run_on_worker(window, lambda: _session_calls(server, [
        ("read_bank_page", {}),
        ("remember", {"scope": "general", "text": "Correct is the third column."})]))
    assert asked[0]["timeout_s"] is None and asked[0]["memory_id"]
    assert (replies[1]["code"], replies[1]["saved"]) == ("waiting_for_student", False), replies
    db = window["db"]
    assert db.list_assistant_memories() == []
    pending = db.list_pending_assistant_memories()
    assert [p["text"] for p in pending] == ["Correct is the third column."]
    # Settings answers it later.
    assert json.loads(bridge.answerAssistantMemory(pending[0]["id"], True))["success"]
    assert [m["text"] for m in db.list_assistant_memories()] == ["Correct is the third column."]


def test_an_outside_memory_prompt_ends_on_a_profile_switch(profile, window):
    """A profile switch ends every outside memory prompt unanswered, without
    stopping the client."""
    from app.outside_activity import OutsideActivity
    outside = OutsideActivity()
    outside.listener = lambda e: None
    box = {}
    worker = threading.Thread(target=lambda: box.update(out=outside.confirmations_for(
        CLIENT).request(action="remember", label="x", host="in general",
                        wait_forever=True, extra={"memory_id": 7})), daemon=True)
    worker.start()
    for _ in range(100):
        if outside.pending():
            break
        time.sleep(0.01)
    assert outside.release_memory_prompts("stopped") == 1
    worker.join(2)
    assert box["out"] == "stopped" and not outside.stopped(CLIENT)


def test_a_memory_before_any_page_read_is_saved_without_asking(profile, window):
    bridge, driver = window["bridge"], window["driver"]
    asked = []
    driver.outside.listener = lambda e: asked.append(e) if e["kind"] == "browser_confirm" else None
    server = bridge._build_in_app_mcp_server()
    replies = _run_on_worker(window, lambda: _session_calls(server, [
        ("remember", {"scope": "general", "text": "Blocks are 40 questions."})]))
    assert replies[0]["saved"] is True and asked == []


def test_an_outside_memory_is_refused_after_a_profile_switch(profile, window):
    bridge = window["bridge"]
    real = bridge._mcp_served_profile
    served = real()
    from mcp_tools.context import ServedProfile
    bridge._mcp_served_profile = lambda: ServedProfile(
        served.user_id + 99, served.username, served.db_path, served.device_id,
        served.chosen_by)
    try:
        reply = _run_on_worker(window, lambda: bridge._outside_memory_hop(
            "remember", {"scope": "general", "text": "x", "_who": {"client": CLIENT}}))
    finally:
        bridge._mcp_served_profile = real
    assert reply["code"] == "profile_changed", reply
    assert window["db"].list_assistant_memories() == []


# -- the server says "running" only once it answers ------------------------------

def test_start_waits_for_the_port_and_gives_up_on_a_dead_thread(tmp_path):
    """startMcpServer used to report running after a one-second join, before
    the port was bound; a client connecting at once failed. It now waits for
    the port, and a thread that dies or never binds is a failure."""
    import socket as _socket
    from app.bridge import DatabaseBridge
    bridge = DatabaseBridge(master_db=None, user_db=None)
    bridge.MCP_LISTEN_TIMEOUT_S = 0.3
    stop = threading.Event()
    bridge._mcp_thread = threading.Thread(target=stop.wait, daemon=True)
    bridge._mcp_thread.start()
    with _socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    assert bridge._mcp_wait_until_listening(free) is False  # alive, never binds
    with _socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        listening.listen(1)
        assert bridge._mcp_wait_until_listening(listening.getsockname()[1]) is True
        bridge._mcp_error = "boom"
        assert bridge._mcp_wait_until_listening(listening.getsockname()[1]) is False
    stop.set()
