"""#984 Wave 1: the MCP server's one write path files proposals and nothing
else.

* The write switch is read fresh on every call, so turning it on or off in
  Settings takes effect on the next call with no restart, on stdio too.
* The proposal-writer connection may INSERT into the two proposal tables
  and nothing else, and works whether or not this Python can switch off
  the close checkpoint -- CI runs 3.11, where the READER is opened
  ``mode=ro``. That branch is not installed here, so it is forced by
  setting ``base_db._CAN_SKIP_CHECKPOINT_ON_CLOSE`` to False.
* The reader keeps its Wave 0 guarantee: no checkpoint on close.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase, base_db, proposal_ops
from database.proposal_ops import Op, digest
from database.proposal_test_ops import register_test_ops, unregister_test_ops
from mcp_server import build_server
from mcp_tools import proposals as mcp_proposals
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import call, file_state, seed_profile

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def test_ops():
    register_test_ops()
    yield
    unregister_test_ops()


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
    return UserDatabase(p.db_path, p.user_id, p.username,
                        device_id=folder["device_id"])


def _set_switch(folder, on: bool):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=on)
    finally:
        gui.close()


def _server(folder, **kw):
    return build_server(stdio_context(folder["data"], dev_tools=True, **kw))


PROPOSE = ("propose_test_operation",
           {"op": "test.create_source", "payload": {"name": "UWorld"}})


def _proposal_rows(folder):
    conn = sqlite3.connect(folder["profile"].db_path)
    try:
        return conn.execute("SELECT id, batch_id, status FROM assistant_proposals").fetchall()
    finally:
        conn.close()


def test_writes_are_refused_with_the_switch_off_and_the_file_does_not_move(folder):
    before = file_state(folder["profile"].db_path)
    reply = call(_server(folder), *PROPOSE)
    assert reply["code"] == "writes_off", reply
    assert mcp_proposals.WRITE_SWITCH_LABEL in reply["error"]
    assert file_state(folder["profile"].db_path) == before


def test_the_switch_is_read_on_every_call_with_no_restart(folder):
    """Mutation check: cache the switch once (at import or per server) and
    the second call is still refused."""
    server = _server(folder)
    assert call(server, *PROPOSE)["code"] == "writes_off"
    _set_switch(folder, True)
    filed = call(server, *PROPOSE)
    assert filed["status"] == "pending", filed
    assert filed["profile"] == "dana"
    assert filed["preview"]["sentence"] == "Add a question bank called UWorld."
    _set_switch(folder, False)
    assert call(server, *PROPOSE)["code"] == "writes_off"
    assert len(_proposal_rows(folder)) == 1


def test_filing_writes_only_the_proposal_tables(folder):
    _set_switch(folder, True)
    gui = _gui(folder)
    try:
        sources_before = gui.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"]
        call(_server(folder), *PROPOSE)
        assert gui.fetchone("SELECT COUNT(*) AS n FROM question_sources")["n"] == sources_before
        assert gui.count_pending_proposals() == 1
    finally:
        gui.close()


def test_one_session_files_into_one_batch_and_names_its_client(folder):
    _set_switch(folder, True)
    server = _server(folder)

    async def two():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(server) as client:
            a = json.loads((await client.call_tool(*PROPOSE)).content[0].text)
            b = json.loads((await client.call_tool(
                "propose_test_operation",
                {"op": "test.create_source", "payload": {"name": "Amboss"},
                 "depends_on_proposal_id": a["proposal_id"]})).content[0].text)
            return a, b

    a, b = asyncio.run(two())
    assert a["batch_id"] == b["batch_id"], (a, b)
    third = call(server, *PROPOSE)
    assert third["batch_id"] != a["batch_id"], "a new session opens a new batch"
    gui = _gui(folder)
    try:
        batch = gui.get_assistant_batch(a["batch_id"])
        assert batch["origin_kind"] == "mcp"
        assert batch["origin_client"], "the client's self-reported name is kept"
        dep = gui.fetchone("SELECT depends_on_proposal_id AS d FROM assistant_proposals"
                           " WHERE id = ?", (b["proposal_id"],))["d"]
        assert dep == a["proposal_id"]
    finally:
        gui.close()


def test_a_refused_operation_is_reported_and_nothing_is_written(folder):
    _set_switch(folder, True)
    reply = call(_server(folder), "propose_test_operation",
                 {"op": "test.create_source",
                  "payload": {"name": "X", "url": "javascript:alert(1)"}})
    assert reply["code"] == "proposal_refused" and "http" in reply["error"]
    assert _proposal_rows(folder) == []


def test_the_dev_tool_files_test_operations_only(folder):
    _set_switch(folder, True)
    real = Op(name="real.thing", target_kind="x", title="x",
              validate=lambda db, p: p, describe=lambda db, p: {"sentence": "x", "fields": []},
              fingerprint=lambda db, p: digest("x"), capture=lambda db, p: None,
              apply=lambda db, p, d: None, applied_state=lambda db, p, r: "",
              inverse=lambda db, b, r: None, marks=lambda db, p, r: [])
    proposal_ops.register(real)
    try:
        reply = call(_server(folder), "propose_test_operation",
                     {"op": "real.thing", "payload": {}})
    finally:
        proposal_ops.unregister("real.thing")
    assert reply["code"] == "unknown_operation"
    assert _proposal_rows(folder) == []


def test_without_developer_tools_only_the_status_tool_is_added(folder):
    from tests.app._mcp_seed import surface_in_memory
    tools = asyncio.run(surface_in_memory(
        build_server(stdio_context(folder["data"], dev_tools=False))))["tools"]
    assert "get_proposal_status" in tools
    assert "propose_test_operation" not in tools


def test_get_proposal_status_reports_the_students_decision_and_note(folder):
    _set_switch(folder, True)
    server = _server(folder)
    filed = call(server, *PROPOSE)
    gui = _gui(folder)
    try:
        gui.reject_proposal(filed["proposal_id"], "I already have UWorld")
    finally:
        gui.close()
    status = call(server, "get_proposal_status", {"batch_id": filed["batch_id"]})
    assert status["profile"] == "dana"
    [p] = status["proposals"]
    assert p["status"] == "rejected" and p["reject_note"] == "I already have UWorld"
    assert call(server, "get_proposal_status", {"batch_id": 999})["code"] == "not_found"


# -- The writer connection --------------------------------------------------------

@pytest.mark.parametrize("can_skip", [True, False], ids=["py312+", "py311-forced"])
def test_the_write_route_works_on_both_pythons(folder, monkeypatch, can_skip):
    """CI runs Python 3.11, where the reader is opened mode=ro and can never
    insert; the proposal writer is an ordinary connection on both routes.
    The 3.11 branch is forced here, because 3.11 is not installed."""
    if can_skip and not base_db._CAN_SKIP_CHECKPOINT_ON_CLOSE:
        pytest.skip("this Python cannot switch off the close checkpoint")
    monkeypatch.setattr(base_db, "_CAN_SKIP_CHECKPOINT_ON_CLOSE", can_skip)
    _set_switch(folder, True)
    p = folder["profile"]
    reader = UserDatabase(p.db_path, p.user_id, p.username, read_only=True)
    try:
        uri = reader.conn.execute("PRAGMA database_list").fetchall()
        assert reader.conn is not None
        reader.conn.set_authorizer(None)  # prove it is mode=ro on 3.11, not just denied
        if can_skip:
            assert reader.conn.getconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE)
        else:
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                reader.conn.execute(
                    "INSERT INTO assistant_batches (uid, origin_kind) VALUES ('x', 'mcp')")
    finally:
        reader.close()
    filed = call(_server(folder), *PROPOSE)
    assert filed["status"] == "pending", (uri, filed)


@pytest.mark.skipif(not hasattr(sqlite3.Connection, "getconfig"),
                    reason="getconfig arrived in Python 3.12")
def test_the_reader_skips_the_close_checkpoint_and_the_writer_does_not(folder):
    p = folder["profile"]
    reader = UserDatabase(p.db_path, p.user_id, p.username, read_only=True)
    writer = UserDatabase(p.db_path, p.user_id, p.username, proposal_writer=True)
    try:
        assert reader.conn.getconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE) is True
        assert writer.conn.getconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE) is False
    finally:
        reader.close()
        writer.close()


def test_the_writer_may_insert_proposals_and_nothing_else(folder):
    p = folder["profile"]
    writer = UserDatabase(p.db_path, p.user_id, p.username, proposal_writer=True)
    try:
        batch = writer.create_assistant_batch()
        writer.record_proposal(batch["id"], writer.prepare_proposal(
            "test.create_source", {"name": "UWorld"}))
        for denied in (
            "INSERT INTO user_goals (user_id, goal_type, target_value) VALUES (1, 'weekly_entries', 5)",
            "UPDATE assistant_proposals SET status = 'applied'",
            "DELETE FROM assistant_proposals",
            "DELETE FROM assistant_batches",
            "UPDATE question_sources SET source_name = 'x'",
            "CREATE TABLE sneaky (x)",
        ):
            with pytest.raises(Exception, match="not authorized"):
                writer.execute(denied)
        with pytest.raises(Exception):
            writer.update_device_settings(mcp_write_enabled=True)
    finally:
        writer.close()
    gui = _gui(folder)
    try:
        assert gui.count_pending_proposals() == 1
    finally:
        gui.close()


def test_the_authorizer_widening_is_exactly_two_tables():
    allow = base_db.proposal_writer_authorizer
    OK, DENY = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY
    assert allow(sqlite3.SQLITE_INSERT, "assistant_batches", None, "main", None) == OK
    assert allow(sqlite3.SQLITE_INSERT, "assistant_proposals", None, "main", None) == OK
    assert allow(sqlite3.SQLITE_INSERT, "question_entries", None, "main", None) == DENY
    assert allow(sqlite3.SQLITE_UPDATE, "assistant_proposals", "status", "main", None) == DENY
    assert allow(sqlite3.SQLITE_DELETE, "assistant_proposals", None, "main", None) == DENY
    assert base_db.PROPOSAL_TABLES == {"assistant_batches", "assistant_proposals"}


# -- In-app and stdio ---------------------------------------------------------------

def test_the_in_app_server_files_into_the_open_profile(folder):
    from app.bridge import DatabaseBridge
    master = MasterDatabase(data_dir=folder["data"], error_logger=None)
    gui = _gui(folder)
    bridge = DatabaseBridge(master_db=master, user_db=gui)
    try:
        server = bridge._build_in_app_mcp_server()
        assert call(server, *PROPOSE)["code"] == "writes_off"
        gui.update_device_settings(mcp_write_enabled=True)
        filed = call(server, *PROPOSE)
        assert filed["status"] == "pending", filed
        listed = json.loads(bridge.getAssistantProposals())["data"]
        assert listed["pending"] == 1
        assert listed["batches"][0]["proposals"][0]["id"] == filed["proposal_id"]
    finally:
        gui.close()
        master.close()


def test_stdio_follows_the_switch_with_no_restart(folder):
    """The stdio server is launched as a client launches it, with
    --test-mode so the test operations exist in that process."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(REPO / "run_wimi.py"), "--mcp-server", "--test-mode",
                  "--app-data-dir", str(folder["data"])],
            cwd=str(REPO))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                off = json.loads((await session.call_tool(*PROPOSE)).content[0].text)
                _set_switch(folder, True)
                on = json.loads((await session.call_tool(*PROPOSE)).content[0].text)
                status = json.loads((await session.call_tool(
                    "get_proposal_status", {"batch_id": on["batch_id"]})).content[0].text)
                return off, on, status

    off, on, status = asyncio.run(run())
    assert off["code"] == "writes_off", off
    assert on["status"] == "pending", on
    assert [p["status"] for p in status["proposals"]] == ["pending"]


def test_the_refusal_names_the_control_settings_shows():
    """#174: the sentence points at a control that exists, by its label."""
    html = (REPO / "src/web/html/settings.html").read_text(encoding="utf-8")
    assert f"<span>{mcp_proposals.WRITE_SWITCH_LABEL}</span>" in html
    assert 'data-field="mcp_write_enabled"' in html
