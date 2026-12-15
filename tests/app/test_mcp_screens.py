"""#984 Wave 5: the screen tools, through the MCP SDK's in-memory client.

* With no window every tool answers the stable "screen control not
  available"; on stdio with a hint naming the HTTP endpoint (#1104).
* Every client's move is direct (#1104, owner 2026-11-23: "move at once",
  replacing #984 answer 18's offer). Each command names the served profile.
* ``open_entry_in_form`` (#1117 Wave 3) opens the entry form on one entry
  by id -- the entry an assistant just made -- and saves nothing. It
  replaced ``open_entry_proposal_in_form`` and
  ``open_note_proposal_in_quick_note``, which filled a form from a pending
  proposal; since Wave 2 nothing waits for a form, and both are gone.
* highlight_card points only at a card on the Analytics page open now.
"""
from __future__ import annotations

import json

import pytest

from database import MasterDatabase, UserDatabase, proposal_ops
from mcp_server import build_server
from mcp_tools.context import stdio_context
from mcp_tools.screens import TOOL_NAMES

from tests.app._mcp_seed import call, seed_profile, surface_in_memory

import asyncio

pytestmark = pytest.mark.unit


class FakeDriver:
    def __init__(self, answers=None):
        self.commands = []
        self.answers = answers or {}

    def request(self, command, timeout=None):
        self.commands.append(command)
        answer = self.answers.get(command["action"], {"ok": True, "status": "left"})
        return answer(command) if callable(answer) else answer


@pytest.fixture
def folder(tmp_path):
    proposal_ops.register_builtin_ops()
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "dana")
    device_id = master.get_device_id()
    master.close()
    return {"data": data, "profile": profile, "device_id": device_id}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _server(folder, driver=None, transport="in-app"):
    """``in-app`` is an outside client of the server WIMI runs; ``stdio``
    has no window and so no driver."""
    ctx = stdio_context(folder["data"], dev_tools=True)
    ctx.transport = transport
    if driver is not None:
        ctx.screen = lambda: driver
    return build_server(ctx)


ARGS = {"open_screen": {"screen": "dashboard"}, "open_subject": {"subject_id": 1},
        "open_entry_in_form": {"entry_id": 1},
        "highlight_card": {"card": "tag_chart"}}


def test_every_tool_is_served_and_says_it_can_never_save(folder):
    server = _server(folder)
    assert set(TOOL_NAMES) <= set(asyncio.run(surface_in_memory(server))["tools"])

    async def descriptions():
        tools = (await server.list_tools())
        return {t.name: t.description for t in tools}
    described = asyncio.run(descriptions())
    assert "Saves nothing" in described["open_entry_in_form"]
    # The retired form-filling tools are not served (#1117 Wave 3).
    assert "open_entry_proposal_in_form" not in described
    assert "open_note_proposal_in_quick_note" not in described


def test_with_no_window_every_tool_says_so(folder):
    server = _server(folder, transport="stdio")
    for name in TOOL_NAMES:
        reply = call(server, name, ARGS[name])
        assert reply["error"] == "screen control not available", name
        assert "Streamable HTTP" in reply["hint"] and "--mcp-server" in reply["hint"], name


def test_a_windowed_server_with_no_driver_yet_gives_no_stdio_hint(folder):
    reply = call(_server(folder, transport="in-app"), "open_screen", {"screen": "dashboard"})
    assert reply["error"] == "screen control not available"
    assert "hint" not in reply


def test_an_outside_client_moves_at_once_for_the_served_profile(folder):
    """#1104: the outside client's move is direct, as the panel's is."""
    driver = FakeDriver()
    reply = call(_server(folder, driver), "open_screen",
                 {"screen": "analytics", "exam_id": folder["profile"].exam_id})
    assert reply["status"] == "left" and "Nothing has been saved" in reply["message"]
    command = driver.commands[0]
    assert command["mode"] == "direct"
    assert command["user_id"] == folder["profile"].user_id
    assert command["url"] == f"analytics_dashboard.html?exam={folder['profile'].exam_id}"


@pytest.mark.parametrize("transport", ["in-app", "panel"])
def test_every_client_moves_directly(folder, transport):
    driver = FakeDriver({"navigate": {"ok": True, "status": "left"}})
    reply = call(_server(folder, driver, transport=transport), "open_screen",
                 {"screen": "settings"})
    assert reply["status"] == "left"
    assert driver.commands[0]["mode"] == "direct"


def test_no_tool_description_offers_go_there(folder):
    """The offer is gone (#1104); a description still promising one would
    tell the model the student has to press something."""
    server = _server(folder)

    async def descriptions():
        return {t.name: t.description for t in await server.list_tools()}
    for name, text in asyncio.run(descriptions()).items():
        if name in TOOL_NAMES:
            assert "Go there" not in text and "offer" not in text.lower(), name


def test_a_refusal_is_passed_on_with_its_code(folder):
    driver = FakeDriver({"navigate": {"ok": False, "code": "unsaved_changes",
                                      "message": "unsaved"}})
    reply = call(_server(folder, driver), "open_screen", {"screen": "dashboard"})
    assert reply["code"] == "unsaved_changes"


def test_a_screen_that_is_not_a_destination_never_reaches_the_window(folder):
    driver = FakeDriver()
    for screen in ("profile-select", "entry-form", "nowhere"):
        reply = call(_server(folder, driver), "open_screen", {"screen": screen})
        assert reply["code"] == "not_a_destination", screen
    assert driver.commands == []


def test_open_subject_builds_the_deep_dive_address(folder):
    gui = _gui(folder)
    try:
        sid = gui.fetchone("SELECT id FROM subject_nodes")["id"]
    finally:
        gui.close()
    driver = FakeDriver()
    call(_server(folder, driver), "open_subject", {"subject_id": sid})
    assert driver.commands[0]["url"] == (
        f"subject_deep_dive.html?subject={sid}&exam={folder['profile'].exam_id}")
    assert call(_server(folder, driver), "open_subject", {"subject_id": 99999})["code"] == "not_found"


def test_open_entry_in_form_names_the_session_and_the_entry(folder):
    gui = _gui(folder)
    try:
        sid = gui.fetchone("SELECT id FROM subject_nodes")["id"]
        entry = gui.create_question_entry(
            review_session_id=folder["profile"].session_id, question_id="Q-7",
            user_answer="A", correct_answer="C", primary_subject_ids=[sid],
            assistant_review=True)
    finally:
        gui.close()
    driver = FakeDriver()
    reply = call(_server(folder, driver), "open_entry_in_form", {"entry_id": entry.id})
    assert reply["status"] == "left", reply
    command = driver.commands[0]
    assert command["url"] == (
        f"question_entry.html?session_id={folder['profile'].session_id}&entry={entry.id}")
    assert command["arrival"] == {}
    assert command["label"] == "the entry form, on entry Q-7"
    # It moves the screen and writes nothing: the entry still waits.
    gui = _gui(folder)
    try:
        assert gui.get_question_entry(entry.id).assistant_review is True
    finally:
        gui.close()


def test_open_entry_in_form_refuses_an_unknown_entry(folder):
    driver = FakeDriver()
    reply = call(_server(folder, driver), "open_entry_in_form", {"entry_id": 99999})
    assert reply["code"] == "not_found"
    assert driver.commands == []


def test_highlight_needs_analytics_open(folder):
    driver = FakeDriver({"status": {"ok": True, "status": "here", "route": "dashboard"}})
    reply = call(_server(folder, driver), "highlight_card", {"card": "tag_chart"})
    assert reply["code"] == "not_on_analytics"
    assert [c["action"] for c in driver.commands] == ["status"]
    assert call(_server(folder, driver), "highlight_card", {"card": "nope"})["code"] == "unknown_card"


def test_a_hidden_card_is_never_claimed(folder):
    driver = FakeDriver({
        "status": {"ok": True, "status": "here", "route": "analytics"},
        "highlight": {"ok": False, "code": "card_hidden", "message": "hidden"}})
    reply = call(_server(folder, driver), "highlight_card",
                 {"card": "cross_dimension_heatmap"})
    assert reply["code"] == "card_hidden"
    assert driver.commands[-1] == {"action": "highlight", "card": "cross_dimension_heatmap",
                                   "user_id": folder["profile"].user_id}
