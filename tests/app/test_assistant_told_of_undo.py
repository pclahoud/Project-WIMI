"""The assistant is told which of its changes the student has undone (#1128).

In the #1117 live test the student undid a block of results and the
assistant went on describing "those 20 entries". The tool's reply had said
``applied`` and nothing in the conversation said otherwise. Now each Send
and each Continue read this conversation's proposals on the GUI thread, and
the system prompt names the undone ones.

These go through the real panel, the real server and a provider adapter on a
mock transport (``test_assistant_panel.World``). The undo goes through the
review list's own slot, as a student's press would.
"""
from __future__ import annotations

import json

import pytest

from app.assistant.conversation import Conversation
from app.assistant.undone import UNDONE_HEADER, UNDONE_LIMIT, undone_note
from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app.test_assistant_panel import NOTE, World

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.use_local()
    yield w
    w.close()


def _system(body):
    return "\n".join(m["content"] for m in body["messages"] if m["role"] == "system")


def test_the_next_send_names_the_change_the_student_undid(world):
    world.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
        openai_text_reply("I added a note."),
        openai_text_reply("Noted."),
    ]
    world.send("Make a note about preload.")
    (proposal,) = world.proposals()
    assert proposal["status"] == "applied"
    # Nothing was undone yet, so the first Send carried no block.
    assert UNDONE_HEADER not in _system(world.script.bodies()[0])

    undone = json.loads(world.bridge.undoAssistantProposal(proposal["id"]))
    assert undone["success"], undone

    world.send("What did you change?")
    system = _system(world.script.bodies()[-1])
    assert UNDONE_HEADER in system
    assert f"proposal {proposal['id']} (" in system.split(UNDONE_HEADER, 1)[1]


def test_a_change_still_in_place_is_not_named(world):
    world.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
        openai_text_reply("One."),
        openai_tool_reply("c2", "propose_note", {"content_html": "<p>Afterload.</p>"}),
        openai_text_reply("Two."),
        openai_text_reply("Three."),
    ]
    world.send("First note.")
    world.send("Second note.")
    first, second = world.proposals()
    assert json.loads(world.bridge.undoAssistantProposal(second["id"]))["success"]
    world.send("Anything else?")
    block = _system(world.script.bodies()[-1]).split(UNDONE_HEADER, 1)[1]
    assert f"proposal {second['id']} (" in block
    assert f"proposal {first['id']} (" not in block


def test_a_reopened_conversation_is_told_too(world):
    """The block is read from the statuses at each Send, so a conversation
    rebuilt from what was saved (#1077) gets it with nothing extra stored."""
    world.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
        openai_text_reply("Done."),
    ]
    world.send("Note it.")
    (proposal,) = world.proposals()
    assert json.loads(world.bridge.undoAssistantProposal(proposal["id"]))["success"]
    rebuilt = Conversation.from_messages(world.panel.jobs.conversation.wire())
    assert rebuilt.proposal_ids() == [proposal["id"]]
    world.panel._snapshot_undone(rebuilt)
    assert f"proposal {proposal['id']} (" in rebuilt.undone_note()


def test_proposal_ids_skips_refusals_and_repeats():
    conv = Conversation()
    conv.add_tool_result("a", "propose_note", json.dumps({"proposal_id": 4, "status": "applied"}))
    conv.add_tool_result("b", "propose_note", json.dumps({"error": "no"}), is_error=True)
    conv.add_tool_result("c", "propose_note_change", json.dumps({"proposal_id": 4}))
    conv.add_tool_result("d", "list_exams", "not json")
    conv.add_tool_result("e", "propose_note", json.dumps({"proposal_id": True}))
    conv.add_tool_result("f", "propose_entry", json.dumps({"proposal_id": 9}))
    assert conv.proposal_ids() == [4, 9]


def test_the_block_names_a_few_and_counts_the_rest():
    assert undone_note([]) == ""
    names = [f"proposal {i} (Add a note)" for i in range(UNDONE_LIMIT + 3)]
    note = undone_note(names)
    assert note.startswith(UNDONE_HEADER)
    assert note.count("\n- proposal ") == UNDONE_LIMIT
    assert note.endswith("- and 3 more")


def test_a_failed_read_never_stops_a_send(world):
    world.script.replies += [
        openai_tool_reply("c1", "propose_note", {"content_html": NOTE}),
        openai_text_reply("Done."),
        openai_text_reply("Still here."),
    ]
    world.send("Note it.")

    def boom(_ids):
        raise RuntimeError("database gone")
    world.user_db.undone_proposal_names = boom
    end = world.send("And now?")
    assert end["state"] == "done", end
    assert world.panel.jobs.conversation.undone_note() == ""
