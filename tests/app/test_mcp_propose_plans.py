"""#984 Wave 3: the propose_* tools file proposals and change nothing.

Each tool goes through ``mcp_tools.proposals.propose``, so the write switch
is read fresh and the proposal-writer connection may insert only into the
two proposal tables. These tests drive the real server (in memory) against
a seeded profile, and read the file back through the GUI's own connection.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools.context import stdio_context
from tests.app._mcp_seed import call, seed_profile

pytestmark = pytest.mark.unit

TOOLS = {
    "propose_planned_session", "propose_planned_session_change",
    "propose_planned_session_removal", "propose_weekly_goal",
    "propose_review_session", "propose_review_session_change", "propose_exam",
    "propose_exam_change", "propose_question_source",
    "propose_question_source_change", "propose_preferences",
    "propose_error_type", "propose_error_type_group",
    "propose_add_error_type_to_exam", "propose_remove_error_type_from_exam",
}


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "dana")
    device_id = master.get_device_id()
    master.close()
    return {"data": data, "profile": profile, "device_id": device_id}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _switch(folder, on):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=on)
    finally:
        gui.close()


def _server(folder):
    return build_server(stdio_context(folder["data"], dev_tools=False))


def _count(folder, table):
    gui = _gui(folder)
    try:
        return gui.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
    finally:
        gui.close()


def test_every_wave_3_tool_is_registered_in_a_release_shaped_server(folder):
    from tests.app._mcp_seed import surface_in_memory
    names = set(asyncio.run(surface_in_memory(_server(folder)))["tools"])
    assert TOOLS <= names, TOOLS - names
    # #1203 Wave 3: anki_delete_deck is the owner's (Q1 on #1203, "Allow,
    # ask first"): it always asks the student first. No WIMI tool deletes.
    assert not [n for n in names if "delete" in n and not n.startswith("anki_")]


def test_a_proposed_plan_writes_no_planned_session(folder):
    """Mutation check: have the tool call create_planned_session and this
    fails (the reply is an error, and with the authorizer relaxed a row
    appears)."""
    _switch(folder, True)
    exam_id = folder["profile"].exam_id
    reply = call(_server(folder), "propose_planned_session", {
        "planned_date": date.today().isoformat(), "exam_context_id": exam_id,
        "recurrence_rule": "FREQ=WEEKLY;BYDAY=MO", "rationale": "Mondays are free."})
    assert reply["status"] == "pending", reply
    assert reply["profile"] == "dana"
    assert "weekly series" in reply["preview"]["sentence"]
    assert reply["preview"]["review_in"]["label"] == "Review in Calendar"
    assert _count(folder, "planned_sessions") == 0
    assert _count(folder, "assistant_proposals") == 1


def test_writes_off_refuses_every_tool_with_the_setting_named(folder):
    exam_id = folder["profile"].exam_id
    server = _server(folder)
    for name, args in (
            ("propose_weekly_goal", {"target": 20}),
            ("propose_preferences", {"changes": {"theme_name": "midnight"}}),
            ("propose_error_type", {"exam_context_id": exam_id, "name": "Rushed"})):
        reply = call(server, name, args)
        assert reply["code"] == "writes_off", (name, reply)
        assert "Let assistants make changes" in reply["error"]  # renamed by #1117 Wave 2
    assert _count(folder, "assistant_proposals") == 0


def test_a_refusal_is_a_sentence_and_files_nothing(folder):
    _switch(folder, True)
    server = _server(folder)
    for name, args, word in (
            ("propose_preferences", {"changes": {"mcp_write_enabled": True}}, "yours to switch"),
            ("propose_preferences", {"changes": {"mcp_server_port": 9}}, "this computer"),
            ("propose_question_source", {"source_name": "X", "url": "javascript:alert(1)"},
             "web address"),
            ("propose_planned_session", {"planned_date": "2026-13-40"}, "YYYY-MM-DD")):
        reply = call(server, name, args)
        assert reply["code"] == "proposal_refused", (name, reply)
        assert word in reply["error"], (name, reply)
    assert _count(folder, "assistant_proposals") == 0


def test_one_session_files_every_tool_into_one_batch(folder):
    """batches_for(ctx): a plan and a goal from one MCP session are one batch,
    whichever tool module filed them."""
    _switch(folder, True)
    server = _server(folder)
    exam_id = folder["profile"].exam_id

    async def two():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(server) as client:
            a = json.loads((await client.call_tool("propose_weekly_goal", {
                "target": 20, "exam_context_id": exam_id})).content[0].text)
            b = json.loads((await client.call_tool("propose_planned_session", {
                "planned_date": (date.today() + timedelta(days=1)).isoformat(),
                "exam_context_id": exam_id})).content[0].text)
            return a, b

    a, b = asyncio.run(two())
    assert a["batch_id"] == b["batch_id"], (a, b)


def test_a_change_tool_takes_its_fields_from_changes(folder):
    _switch(folder, True)
    p = folder["profile"]
    reply = call(_server(folder), "propose_review_session_change", {
        "session_id": p.session_id, "changes": {"session_name": "Block 7"}})
    assert reply["status"] == "pending", reply
    gui = _gui(folder)
    try:
        gui.apply_proposals([reply["proposal_id"]])
        assert gui.get_review_session(p.session_id).session_name == "Block 7"
    finally:
        gui.close()


def test_get_settings_schema_lists_exactly_what_propose_preferences_accepts(folder):
    from database.domains.preferences import PREFERENCE_PROPOSABLE_FIELDS
    schema = call(_server(folder), "get_settings_schema", {})
    assert {f["name"] for f in schema["fields"]} == set(PREFERENCE_PROPOSABLE_FIELDS)
