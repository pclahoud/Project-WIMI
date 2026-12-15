"""The assistant panel end to end, with a fake model (#984 Wave 6).

The panel is a client of the REAL server: every test here builds it from
``mcp_server.build_server`` through ``app.assistant.client`` -- no stand-in
server, no assumed tool names (the Waves 3-4 lesson). The model is the real
provider adapter talking to an ``httpx.MockTransport``, so nothing contacts
a provider, and the key is a fake keyring's.

The exit criterion is ``test_a_student_asks_and_the_change_is_made_and_recorded``:
a key entered through Settings' slot, a question sent through the panel's
slot, the model calling ``propose_note``, the change recorded in the store
with ``origin_kind = 'panel'`` and in the review list's payload, and the
key's bytes nowhere in an exported ``.wimi``. Since #1117 Wave 2 the note is
also MADE at once, on the GUI thread, so it is ``applied``; until then it
waited ``pending`` for the student's Accept.

No Qt event loop runs here, so the GUI thread is a queue drained on the main
thread while a turn runs (:meth:`World.pump`), as the queued signal would be
(``AssistantPanelBridge._post_to_gui``).
"""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
import zipfile
from pathlib import Path

import pytest

from app.assistant.keystore import KeyStore
from app.bridge import DatabaseBridge
from app.bridge_domains.assistant_panel import AssistantPanelBridge
from database import UserDatabase
from database.master_db import MasterDatabase
from tests.app._assistant_fakes import (
    TEST_KEY, ChunkStream, ScriptedTransport, anthropic_text_reply,
    anthropic_tool_reply, openai_text_reply, openai_tool_reply,
)
from tests.app._mcp_seed import seed_profile
from tests.app.test_assistant_keystore import fake_keyring

pytestmark = pytest.mark.unit

NOTE = "<p>Preload is the stretch on the ventricle before it contracts.</p>"


class World:
    def __init__(self, tmp_path, *, writes=True, step_cap=None):
        self.data = tmp_path / "data"
        self.master = MasterDatabase(data_dir=self.data, error_logger=None)
        self.profile = seed_profile(self.master, "nora")
        self.user_db = UserDatabase(self.profile.db_path, self.profile.user_id,
                                    "nora", device_id=self.master.get_device_id())
        if writes:
            self.user_db.update_device_settings(mcp_write_enabled=True)
        self.bridge = DatabaseBridge(master_db=self.master, user_db=self.user_db)
        self.keyring = fake_keyring()
        self.bridge._assistant_keystore_instance = KeyStore(self.keyring)
        self.script = ScriptedTransport([])
        self.panel = AssistantPanelBridge(
            self.bridge, transport_factory=lambda: self.script.transport,
            step_cap=step_cap)
        self.events = []
        real = self.panel._from_jobs

        def collect(event):
            self.events.append(event)
            real(event)
        # An instance attribute shadows the method the jobs are built with.
        self.panel._from_jobs = collect
        # The GUI thread (#1117 Wave 2: every change is made there).
        self.gui = queue.Queue()
        self.panel._post_to_gui = self.gui.put

    def pump(self, until, seconds=30.0):
        """Run the GUI thread's queue here until ``until()``."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if until():
                return True
            try:
                self.gui.get(timeout=0.02)()
            except queue.Empty:
                pass
        return until()

    def use_anthropic(self):
        saved = json.loads(self.bridge.saveAssistantSettings(json.dumps(
            {"provider": "anthropic", "model": "test-model"})))
        assert saved["success"], saved
        stored = json.loads(self.bridge.setAssistantKey("anthropic", TEST_KEY))
        assert stored["success"], stored
        assert stored["data"]["key_stored"] is True

    def use_local(self):
        saved = json.loads(self.bridge.saveAssistantSettings(json.dumps(
            {"provider": "local", "model": "test-model",
             "endpoint": "http://127.0.0.1:9/v1"})))
        assert saved["success"], saved

    def send(self, text):
        reply = json.loads(self.panel.send(text))
        assert reply["success"], reply
        assert self.pump(lambda: self.panel.jobs.wait(0)), "the turn never ended"
        return self.turn_end()

    def turn_end(self):
        ends = [e for e in self.events if e["kind"] == "turn_end"]
        return ends[-1] if ends else None

    def batches(self):
        return self.user_db.fetchall("SELECT * FROM assistant_batches ORDER BY id")

    def proposals(self):
        return self.user_db.fetchall("SELECT * FROM assistant_proposals ORDER BY id")

    def close(self):
        self.panel.shutdown()
        self.user_db.close()
        self.master.close()


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()


# -- T6.1: the in-memory client is a client of the real server ---------------

async def _tools_in_memory(world):
    from app.assistant.client import (
        build_panel_server, open_panel_session, panel_context,
    )
    ctx = panel_context(
        app_data_dir=world.data, profile_resolver=world.bridge._mcp_served_profile,
        student_messages=list, gate=world.bridge._mcp_profile_gate(),
        memory=world.panel._memory_hop(world.panel.jobs.conversation))
    async with open_panel_session(build_panel_server(ctx)) as session:
        return (await session.list_tools()).tools


async def _tools_http(url):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return (await session.list_tools()).tools


def _shape(tools):
    return sorted((t.name, json.dumps(t.inputSchema, sort_keys=True),
                   t.description or "") for t in tools)


def test_the_panel_lists_exactly_the_tools_sse_and_http_serve(world):
    from tests.app.test_mcp_server_transports import _free_port, _tool_names_sse
    started = json.loads(world.bridge.startMcpServer(json.dumps({"port": _free_port()})))
    assert started["success"], started
    try:
        in_memory = asyncio.run(_tools_in_memory(world))
        via_http = asyncio.run(_tools_http(started["data"]["http_url"]))
        via_sse = asyncio.run(_tool_names_sse(started["data"]["sse_url"]))
    finally:
        world.bridge.stopMcpServer()
    # #1104 (owner, 2026-11-23: "i'd like for it to be 1-1 experience"):
    # until then read_bank_page, the bank_* tools (#1078/#1079) and the
    # memory writes (#1089) were the panel's alone. Now the panel, SSE and
    # Streamable HTTP list exactly the same tools with the same schemas.
    from mcp_tools.bank_browser import TOOL_NAMES as CONTROL_TOOLS
    from mcp_tools.bank_page import TOOL_NAMES as READ_TOOLS
    from mcp_tools.assistant_memory import TOOL_NAMES as MEMORY_WRITES
    windowed = set(READ_TOOLS + CONTROL_TOOLS + MEMORY_WRITES)
    assert windowed <= {t.name for t in in_memory}
    assert windowed <= set(via_sse)
    # #1193 Wave 8 (owner, Q11 on #1193: "No, panel only"): ask_user is the
    # one tool the panel has and an outside client does not; it asks in its
    # own chat. #1193 Wave 9: so are the two progress tools, which draw a
    # long job's steps in the panel; an outside client lists its steps in its
    # own chat. Everything else stays 1-1.
    from mcp_tools.ask_user import TOOL_NAME as ASK_USER
    from mcp_tools.progress import TOOL_NAMES as PROGRESS_TOOLS
    panel_only = {ASK_USER, *PROGRESS_TOOLS}
    assert panel_only <= {t.name for t in in_memory}
    assert not panel_only & (set(via_sse) | {t.name for t in via_http})
    in_memory = [t for t in in_memory if t.name not in panel_only]
    assert sorted(t.name for t in in_memory) == via_sse
    assert _shape(in_memory) == _shape(via_http)
    names = {t.name for t in in_memory}
    assert len(names) >= 45
    assert {"propose_note", "propose_entry", "open_screen", "list_entries"} <= names
    assert "list_memories" in via_sse


# -- the exit criterion -------------------------------------------------------

def test_a_student_asks_and_the_change_is_made_and_recorded(world, tmp_path):
    from app.profile_archive import build_profile_archive
    world.use_anthropic()
    world.script.replies += [
        anthropic_tool_reply("toolu_1", "propose_note", {"content_html": NOTE},
                             text="I will propose a note."),
        anthropic_text_reply("I added a note; you can undo it."),
    ]
    end = world.send("Please make a note that preload is the stretch before contraction.")
    assert end["state"] == "done", end

    batches = world.batches()
    assert len(batches) == 1
    assert batches[0]["origin_kind"] == "panel"
    assert batches[0]["origin_client"].startswith("WIMI assistant panel")
    proposals = world.proposals()
    # #1117 Wave 2: made at once (this asserted "pending" and no entry_notes
    # row until then), and the row is the record of it and of its undo.
    assert [(p["op"], p["status"]) for p in proposals] == [("note.create", "applied")]
    assert json.loads(proposals[0]["payload_json"])["content_html"] == NOTE
    assert world.user_db.fetchone(
        "SELECT COUNT(*) AS n FROM entry_notes")["n"] == 1

    # The review list's own slot shows it, labelled as the panel's, with
    # nothing waiting and its undo offered.
    review = json.loads(world.bridge.getAssistantProposals())["data"]
    assert review["pending"] == 0
    assert review["batches"][0]["origin_kind"] == "panel"
    assert review["batches"][0]["can_undo"] is True

    # The provider was asked twice: the second time with the tool's result.
    second = world.script.bodies()[1]["messages"]
    result = [b for m in second for b in m["content"] if b.get("type") == "tool_result"]
    assert json.loads(result[0]["content"])["status"] == "applied"
    assert world.script.requests[0].headers["x-api-key"] == TEST_KEY

    tool_events = [e for e in world.events if e["kind"] == "tool_finished"]
    assert tool_events and tool_events[0]["proposal_id"] == proposals[0]["id"]

    # The key never leaves this computer in an export.
    dest = tmp_path / "nora.wimi"
    build_profile_archive(world.master, world.profile.user_id, dest)
    key = TEST_KEY.encode()
    assert key not in dest.read_bytes()
    with zipfile.ZipFile(dest) as zf:
        for name in zf.namelist():
            assert key not in zf.read(name), name


def test_a_local_model_needs_no_key_and_files_the_same_proposal(world):
    world.use_local()
    world.script.replies += [
        openai_tool_reply("call_1", "propose_note", {"content_html": NOTE}),
        openai_text_reply("Proposed."),
    ]
    end = world.send("Note it please.")
    assert end["state"] == "done", end
    assert "authorization" not in world.script.requests[0].headers
    assert str(world.script.requests[0].url) == "http://127.0.0.1:9/v1/chat/completions"
    assert [b["origin_kind"] for b in world.batches()] == ["panel"]


def test_one_conversation_files_into_one_batch(world):
    world.use_local()
    world.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
        openai_text_reply("One."),
        openai_tool_reply("c2", "propose_note", {"content_html": "<p>Afterload.</p>"}),
        openai_text_reply("Two."),
    ]
    world.send("First note.")
    world.send("Second note.")
    assert len(world.batches()) == 1
    assert len(world.proposals()) == 2


# -- the key ------------------------------------------------------------------

def test_after_a_key_is_set_its_bytes_are_nowhere_on_disk_or_in_the_logs(tmp_path, monkeypatch):
    """Both databases (and their -wal/-shm), an exported .wimi, the test-mode
    bridge log and the error log file: the key is in none of them.

    The data folder is searched while the databases are OPEN, with
    auto-checkpointing off: closing checkpoints the WAL and deletes it, so a
    search after close never reads a -wal at all, and a key that passed
    through a row for a moment would survive in a live (or crashed) WIMI's
    WAL unseen. A sentinel written the same way is the positive control. The
    .wimi is deflated, so its members are searched decompressed."""
    from app import test_mode
    from app.bridge_domains.assistant_settings import AssistantSettingsBridgeMixin
    from app.bridge_test_instrumentation import (
        REDACTED, get_test_mode_bridge_calls, instrumented_slot,
    )
    from app.profile_archive import build_profile_archive
    from app_logging import ErrorLogger

    logs = tmp_path / "logs"
    logger = ErrorLogger(app_name="WIMI", log_dir=logs, flush_interval=3600)
    w = World(tmp_path)
    sentinel = "sentinel-written-through-device-settings"
    try:
        for conn in (w.user_db.conn, w.master.conn):
            conn.execute("PRAGMA wal_autocheckpoint = 0")
        w.bridge.error_logger = logger
        w.use_anthropic()
        # A failing turn, so the error paths run with the key in hand.
        import httpx
        w.script.replies += [httpx.Response(401, json={"error": {"message": TEST_KEY}})]
        end = w.send("Hello")
        assert end["state"] == "failed" and TEST_KEY not in (end["message"] or "")
        # And an internal failure whose exception text carries the key: the
        # jobs log the failure (so the error log has a line to check) and
        # only its type.
        w.script.replies += [RuntimeError(f"boom {TEST_KEY}")]
        end = w.send("Hello again")
        assert end["state"] == "failed" and end["code"] == "internal", end

        # The bridge log, as test mode records it: the real slot, wrapped by
        # the real decorator with test mode on.
        monkeypatch.setattr(test_mode, "IS_ACTIVE", True)
        slot = instrumented_slot(AssistantSettingsBridgeMixin.setAssistantKey)
        assert json.loads(slot(w.bridge, "anthropic", TEST_KEY))["success"]
        calls = get_test_mode_bridge_calls(w.bridge, 0.0)
        assert "setAssistantKey" in calls and REDACTED in calls
        assert TEST_KEY not in calls

        # The settings payload a page reads says a key is stored, never which.
        payload = w.bridge.getAssistantSettings()
        assert TEST_KEY not in payload
        assert json.loads(payload)["data"]["key_stored"] is True

        dest = tmp_path / "export.wimi"
        build_profile_archive(w.master, w.profile.user_id, dest)

        # Positive control: a value that went through a device_settings row
        # is findable in a live -wal by the same byte search.
        w.user_db.update_device_settings(pane_last_url=f"https://{sentinel}/")
        live = {p: p.read_bytes() for p in (tmp_path / "data").rglob("*") if p.is_file()}
    finally:
        w.close()
        logger.cleanup()
    key = TEST_KEY.encode()
    wals = [p for p in live if p.name.endswith("-wal")]
    assert wals, sorted(p.name for p in live)
    assert any(sentinel.encode() in live[p] for p in wals), (
        "the -wal search would be vacuous: a written value is not in it")
    for path, data in live.items():
        assert key not in data, path
    for path in [p for p in (tmp_path / "data").rglob("*") if p.is_file()]:
        assert key not in path.read_bytes(), path
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
        assert names
        for name in names:
            assert key not in zf.read(name), name
    log_files = [p for p in logs.rglob("*") if p.is_file()]
    logged = b"".join(p.read_bytes() for p in log_files)
    assert b"assistant turn failed" in logged, "the error log check would be vacuous"
    for path in log_files:
        assert key not in path.read_bytes(), path


def test_the_setup_sentences_name_real_controls(world):
    state = json.loads(world.panel.getPanelState())["data"]
    assert state["ready"] is False and state["problem_code"] == "no_provider"
    assert "Settings" in state["problem"] and "then WIMI" in state["problem"]
    json.loads(world.bridge.saveAssistantSettings(json.dumps(
        {"provider": "anthropic", "model": "m"})))
    state = json.loads(world.panel.getPanelState())["data"]
    assert state["problem_code"] == "no_key"
    refused = json.loads(world.panel.send("hi"))
    assert refused["success"] is False and "key" in refused["error"]


def test_with_no_credential_store_only_a_local_model_is_offered(tmp_path):
    from app.assistant.keystore import NO_STORE_MESSAGE
    w = World(tmp_path)
    try:
        w.bridge._assistant_keystore_instance = KeyStore(fake_keyring("raise"))
        refused = json.loads(w.bridge.setAssistantKey("anthropic", TEST_KEY))
        assert refused["success"] is False and refused["error"] == NO_STORE_MESSAGE
        json.loads(w.bridge.saveAssistantSettings(json.dumps(
            {"provider": "anthropic", "model": "m"})))
        state = json.loads(w.panel.getPanelState())["data"]
        assert state["problem_code"] == "no_credential_store"
        settings = json.loads(w.bridge.getAssistantSettings())["data"]
        assert settings["credential_store"] is False
        w.use_local()
        assert json.loads(w.panel.getPanelState())["data"]["ready"] is True
    finally:
        w.close()


# -- the write switch, and the student's words, reach the panel --------------

def test_with_proposing_off_the_panel_files_nothing_and_says_where_the_switch_is(tmp_path):
    from mcp_tools.proposals import WRITE_SWITCH_LABEL
    w = World(tmp_path, writes=False)
    try:
        w.use_local()
        w.script.replies += [openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
                             openai_text_reply("It is off.")]
        assert w.send("Note it.")["state"] == "done"
        assert w.proposals() == []
        finished = [e for e in w.events if e["kind"] == "tool_finished"][0]
        assert finished["ok"] is False and WRITE_SWITCH_LABEL in finished["message"]
    finally:
        w.close()


def test_an_explanation_the_student_never_typed_is_refused_in_the_panel(world):
    world.use_local()
    world.script.replies += [
        openai_tool_reply("c1", "propose_entry", {
            "review_session_id": world.profile.session_id,
            "user_answer": "A", "correct_answer": "B",
            "explanation": "Words the model made up."}),
        openai_text_reply("Refused."),
    ]
    world.send("Add an entry for question 12, I picked A and it was B.")
    finished = [e for e in world.events if e["kind"] == "tool_finished"][0]
    assert finished["ok"] is False and finished["code"] == "not_the_students_words"
    assert world.proposals() == []


# -- cancel, the step cap, and a profile switch -------------------------------

def test_cancel_mid_stream_reports_cancelled_and_keeps_what_was_filed(world):
    world.use_local()
    hanging = ChunkStream(openai_text_reply(*[f"w{i} " for i in range(20)]),
                          hold_after=3)
    world.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
        hanging,
    ]
    assert json.loads(world.panel.send("Note it, then explain."))["success"]
    assert world.pump(lambda: [e for e in world.events if e["kind"] == "text"], 20), \
        world.events
    assert world.panel.jobs.busy
    assert json.loads(world.panel.cancel())["data"]["stopped"] is True
    assert world.pump(lambda: world.panel.jobs.wait(0), 10)
    end = world.turn_end()
    assert end["state"] == "cancelled", end
    assert "Assistant changes page" in end["message"]  # renamed in #1117 Wave 5
    # #1117 Wave 2: what it did before the Stop stays done ("pending" until).
    assert [p["status"] for p in world.proposals()] == ["applied"]
    assert hanging.sent < len(hanging.chunks)


def test_the_step_cap_holds(tmp_path):
    w = World(tmp_path, step_cap=3)
    try:
        w.use_local()
        w.script.replies += [
            (lambda _req, i=i: openai_tool_reply(f"c{i}", "get_current_profile", {}))
            for i in range(10)]
        end = w.send("Keep looking.")
        assert end["state"] == "step_cap", end
        assert "3 steps" in end["message"]
        assert len(w.script.requests) == 3
        wire = w.panel.jobs.conversation.wire()
        calls = [c["id"] for m in wire if m["role"] == "assistant" for c in m["tool_calls"]]
        results = [m["tool_call_id"] for m in wire if m["role"] == "tool"]
        assert calls == results  # every call answered: the next turn is valid
    finally:
        w.close()


def test_a_profile_switch_clears_the_conversation(world):
    world.use_local()
    world.script.replies += [openai_text_reply("Hi.")]
    world.send("Hello")
    assert world.panel.jobs.transcript()
    world.bridge.userDatabaseLoaded.emit(world.profile.user_id)
    assert world.panel.jobs.transcript() == []
    assert any(e["kind"] == "cleared" for e in world.events)
    assert json.loads(world.panel.getPanelState())["data"]["transcript"] == []


def test_a_conversation_never_files_into_a_profile_it_did_not_begin_in(world):
    """selectProfile assigns the new database before userDatabaseLoaded
    clears the panel. A tool call in that window is refused rather than
    answered from, or filed into, the profile just opened."""
    from app.bridge_domains.assistant_panel import PROFILE_CHANGED_MESSAGE
    world.use_local()
    world.script.replies += [openai_text_reply("Hi.")]
    world.send("Hello")
    other = seed_profile(world.master, "omar")
    omar = UserDatabase(other.db_path, other.user_id, "omar",
                        device_id=world.master.get_device_id())
    try:
        omar.update_device_settings(mcp_write_enabled=True)
        world.bridge.user_db = omar          # the switch, before its signal
        world.use_local()
        world.script.replies += [
            openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
            openai_text_reply("Done."),
        ]
        world.send("Note it.")
        finished = [e for e in world.events if e["kind"] == "tool_finished"][-1]
        assert finished["ok"] is False and finished["code"] == "profile_changed", finished
        assert finished["message"] == PROFILE_CHANGED_MESSAGE
        assert omar.fetchall("SELECT * FROM assistant_proposals") == []
        assert world.proposals() == []
    finally:
        world.bridge.user_db = world.user_db
        omar.close()
