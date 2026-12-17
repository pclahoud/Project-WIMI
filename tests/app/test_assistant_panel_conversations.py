"""#1077: the panel's past conversations and the notice's write switch.

Changes 2 and 1 of #1077 (owner, 2026-11-21). A finished turn's
``turn_end`` reaches ``AssistantPanelBridge._deliver`` on the GUI thread
through a queued signal; these tests have no event loop, so they hand that
event to ``_deliver`` themselves, exactly as the queued connection would.
"""
from __future__ import annotations

import json

import pytest

from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app.test_assistant_panel import NOTE, World

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.use_local()
    yield w
    w.close()


def _turn(world, text):
    end = world.send(text)
    world.panel._deliver(json.dumps(end))
    return end


def _listed(world):
    return json.loads(world.panel.listConversations())["data"]["conversations"]


def test_a_finished_turn_is_saved_with_its_model_and_no_key(world):
    world.script.replies += [openai_text_reply("Preload is the stretch.")]
    _turn(world, "What is preload?")
    listed = _listed(world)
    assert [(c["title"], c["provider"], c["model"]) for c in listed] == [
        ("What is preload?", "local", "test-model")]
    row = world.user_db.fetchone("SELECT * FROM assistant_conversations")
    stored = json.loads(row["messages_json"])
    assert stored == world.panel.jobs.conversation.wire()
    assert json.loads(world.panel.getPanelState())["data"]["conversation_id"] == row["id"]
    # The second turn updates the same row.
    world.script.replies += [openai_text_reply("Afterload is the load against it.")]
    _turn(world, "And afterload?")
    assert len(_listed(world)) == 1
    assert len(json.loads(world.user_db.fetchone(
        "SELECT messages_json FROM assistant_conversations")["messages_json"])) == 4


def test_new_conversation_keeps_the_old_one_and_reopen_continues_it(world):
    world.script.replies += [openai_text_reply("Preload is the stretch.")]
    _turn(world, "What is preload?")
    first_id = _listed(world)[0]["id"]
    world.panel.clearConversation()
    world.script.replies += [openai_text_reply("Here is a plan.")]
    _turn(world, "Plan my week")
    assert [c["title"] for c in _listed(world)] == ["Plan my week", "What is preload?"]

    opened = json.loads(world.panel.openConversation(first_id))
    assert opened["success"], opened
    assert opened["data"]["transcript"] == [
        {"role": "student", "text": "What is preload?"},
        {"role": "assistant", "text": "Preload is the stretch."}]
    assert world.panel.jobs.conversation.stored_id == first_id
    assert world.panel.jobs.student_messages() == ["What is preload?"]

    # The model is sent the earlier messages, and the save lands on the
    # reopened row rather than a new one.
    world.script.replies += [openai_text_reply("Afterload is the load.")]
    _turn(world, "And afterload?")
    sent = world.script.bodies()[-1]["messages"]
    assert [m.get("content") for m in sent if m["role"] == "user"] == [
        "What is preload?", "And afterload?"]
    assert len(_listed(world)) == 2
    assert _listed(world)[0]["id"] == first_id


def test_decision_14_reads_a_reopened_conversations_messages(world):
    """An explanation must be the student's own words: on a reopened
    conversation, words they typed before it was saved still count."""
    words = "Preload is the stretch on the ventricle before it contracts."
    world.script.replies += [openai_text_reply("Noted.")]
    _turn(world, words)
    cid = _listed(world)[0]["id"]
    world.panel.clearConversation()
    assert json.loads(world.panel.openConversation(cid))["success"]
    world.script.replies += [
        openai_tool_reply("c1", "propose_entry", {
            "review_session_id": world.profile.session_id,
            "user_answer": "A", "correct_answer": "B", "explanation": words}),
        openai_text_reply("Proposed."),
    ]
    world.send("Add an entry for question 3, I picked A and it was B, with what I said.")
    finished = [e for e in world.events if e["kind"] == "tool_finished"][-1]
    assert finished["ok"] is True, finished
    assert [p["op"] for p in world.proposals()] == ["entry.create"]


def test_opening_is_refused_while_the_assistant_answers(world):
    from app.bridge_domains.assistant_panel import BUSY_OPEN_MESSAGE
    world.script.replies += [openai_text_reply("Hi.")]
    _turn(world, "Hello")
    cid = _listed(world)[0]["id"]

    class Busy:
        busy = True
        conversation = world.panel.jobs.conversation
    real, world.panel._jobs = world.panel._jobs, Busy()
    try:
        reply = json.loads(world.panel.openConversation(cid))
    finally:
        world.panel._jobs = real
    assert reply["success"] is False and reply["error"] == BUSY_OPEN_MESSAGE


def test_deleting_the_open_conversation_starts_a_new_one_and_it_is_not_saved_back(world):
    world.script.replies += [openai_text_reply("Hi.")]
    end = _turn(world, "Hello")
    cid = _listed(world)[0]["id"]
    deleted = world.panel.jobs.conversation
    reply = json.loads(world.panel.deleteConversation(cid))["data"]
    assert reply == {"deleted": True, "was_open": True}
    assert world.panel.jobs.transcript() == []
    # A late turn_end for the deleted conversation saves nothing.
    world.panel._job_conversations[end["job_id"]] = deleted
    world.panel._deliver(json.dumps(end))
    assert _listed(world) == []


def test_a_turn_ending_after_a_profile_switch_is_not_saved_anywhere(world, tmp_path):
    """The conversation belongs to the profile it began in. When the
    profile open is another one by the time its turn ends, nothing is
    written: never into the profile just opened."""
    world.script.replies += [openai_text_reply("Hi.")]
    end = world.send("Hello")
    conversation = world.panel._job_conversations[end["job_id"]]
    world.panel._pins[conversation] = (999, tmp_path / "elsewhere.db")
    world.panel._deliver(json.dumps(end))
    assert _listed(world) == []


def test_the_notice_switch_writes_the_window_device_row(tmp_path):
    w = World(tmp_path, writes=False)
    try:
        assert w.user_db.is_mcp_write_enabled() is False
        reply = json.loads(w.panel.setWriteEnabled(True))
        # #1258: the reply also says whether an assistant can change Anki,
        # which this switch does not gate, so the notice can name it.
        assert reply == {"success": True,
                         "data": {"write_enabled": True, "anki_changes_on": False}}
        assert w.user_db.is_mcp_write_enabled() is True
        assert w.user_db.get_all_settings()["mcp_write_enabled"] is True
        assert json.loads(w.panel.setWriteEnabled(False))["data"]["write_enabled"] is False
    finally:
        w.close()


def test_no_tool_and_no_screen_command_can_reach_the_switch():
    """The switch is a slot on the panel's own channel object. The MCP
    server's tools and the screen driver's allowlist name nothing that
    writes it."""
    from pathlib import Path
    import re
    root = Path(__file__).resolve().parents[2] / "src"
    from app.screen_driver import ACTIONS
    assert set(ACTIONS) == {"status", "navigate", "highlight"}
    for path in (root / "mcp_tools").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"update_(device_)?settings\([^)]*mcp_write_enabled", text), path
        assert "setWriteEnabled" not in text, path
    main_bridge = (root / "app" / "bridge.py").read_text(encoding="utf-8")
    assert "AssistantPanelBridge" not in main_bridge
