"""The steps of a long job in the assistant panel (#1193 Wave 9,
``set_progress_steps`` and ``mark_progress_step``).

The plan's Wave 9: a tool sets a list of steps, a tool marks one started or
done, the panel shows the list with each step's state, kept on the
Conversation (so a reopened conversation shows it) and cleared by New. These
tests cover set, mark started, mark done, bad input refused with a sentence,
the list surviving a save and reopen, New clearing it, the transport scoping
(the panel only, as ``ask_user``) and a run over a session (the tools are not
there at all). The list's markup is checked in
``tests/test_assistant_progress_markup.py`` and its drawing in the scenario
``test_assistant_shows_a_jobs_steps.py``.

The panel tests use the REAL server through ``app.assistant.client`` and the
real provider adapter on an ``httpx.MockTransport`` (``test_assistant_panel.World``).
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.assistant import progress as core
from app.assistant.conversation import Conversation
from app.assistant.progress import (
    MARK_TOOL, MAX_STEP_CHARS, MAX_STEPS, MAX_TITLE_CHARS, SET_TOOL,
    mark_step, normalise_steps, progress_from_messages,
)
from mcp_tools import progress as tools
from mcp_tools.pane_access import PANE_TRANSPORTS
from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

STEPS = ["Read the question on the page", "Find its subject", "Log the entry"]


def test_the_two_modules_name_the_same_tools():
    assert (core.SET_TOOL, core.MARK_TOOL) == tools.TOOL_NAMES


# -- the list itself ---------------------------------------------------------------

def test_a_new_list_is_cleaned_and_every_step_is_to_do():
    plan = normalise_steps("  Log   three ", ["  Read  it ", "Log it"])
    assert plan == {"title": "Log three", "steps": [
        {"text": "Read it", "state": "to_do"}, {"text": "Log it", "state": "to_do"}]}
    assert normalise_steps(None, ["a"])["title"] == ""
    assert normalise_steps("   ", ["a"])["title"] == ""


@pytest.mark.parametrize("title, steps, words", [
    (None, [], "1 to 20"),
    (None, "one step", "1 to 20"),
    (None, ["x"] * (MAX_STEPS + 1), "at most 20"),
    (None, ["ok", ""], "Step 2 is empty"),
    (None, ["ok", 7], "Step 2 must be text"),
    (None, ["x" * (MAX_STEP_CHARS + 1)], "longer than 200"),
    ("t" * (MAX_TITLE_CHARS + 1), ["ok"], "title is longer than 120"),
    (5, ["ok"], "title must be text"),
])
def test_a_bad_list_is_refused_with_a_sentence(title, steps, words):
    with pytest.raises(ValueError) as exc:
        normalise_steps(title, steps)
    assert words in str(exc.value)


def test_marking_started_then_done_changes_one_step_and_not_the_old_list():
    plan = normalise_steps(None, STEPS)
    started = mark_step(plan, 2, "Started")
    assert [s["state"] for s in started["steps"]] == ["to_do", "started", "to_do"]
    assert plan["steps"][1]["state"] == "to_do", "the old list is not changed"
    done = mark_step(started, 2, "done")
    assert [s["state"] for s in done["steps"]] == ["to_do", "done", "to_do"]


@pytest.mark.parametrize("plan, step, state, words", [
    (None, 1, "done", "no list of steps yet"),
    (normalise_steps(None, STEPS), 0, "done", "from 1 to 3"),
    (normalise_steps(None, STEPS), 4, "done", "from 1 to 3"),
    (normalise_steps(None, STEPS), True, "done", "from 1 to 3"),
    (normalise_steps(None, STEPS), "2", "done", "from 1 to 3"),
    (normalise_steps(None, STEPS), 1, "to_do", "started"),
    (normalise_steps(None, STEPS), 1, "finished", "started"),
])
def test_a_bad_mark_is_refused_with_a_sentence(plan, step, state, words):
    with pytest.raises(ValueError) as exc:
        mark_step(plan, step, state)
    assert words in str(exc.value)


# -- on the Conversation, saved and reopened ------------------------------------------

def _result(conv, call_id, name, reply):
    conv.add_tool_result(call_id, name, json.dumps(reply))


def test_the_conversation_keeps_the_list_and_a_reopen_shows_it():
    conv = Conversation()
    conv.add_user("Log the three questions I missed.")
    _result(conv, "p1", SET_TOOL, conv.set_progress("Three questions", STEPS))
    _result(conv, "p2", MARK_TOOL, conv.mark_progress_step(1, "done"))
    _result(conv, "p3", MARK_TOOL, conv.mark_progress_step(2, "started"))
    # A refused call changes nothing, live or reopened.
    with pytest.raises(ValueError):
        conv.mark_progress_step(9, "done")
    conv.add_tool_result("p4", MARK_TOOL, json.dumps(
        {"error": "Nothing was changed.", "code": "bad_steps"}), is_error=True)
    live = conv.progress()
    assert [s["state"] for s in live["steps"]] == ["done", "started", "to_do"]
    again = Conversation.from_messages(conv.wire())
    assert again.progress() == live
    # And the reopened one carries on from it.
    again.mark_progress_step(2, "done")
    assert [s["state"] for s in again.progress()["steps"]] == ["done", "done", "to_do"]


def test_a_second_list_replaces_the_first():
    conv = Conversation()
    conv.set_progress(None, STEPS)
    conv.mark_progress_step(1, "done")
    conv.set_progress("Again", ["Only one step"])
    assert conv.progress() == {"title": "Again", "steps": [{"text": "Only one step", "state": "to_do"}]}


def test_a_conversation_without_a_list_has_none_and_a_bad_saved_one_is_dropped():
    assert Conversation().progress() is None
    assert progress_from_messages([{"role": "tool", "name": SET_TOOL, "content": json.dumps(
        {"ok": True, "plan": {"title": "x", "steps": [{"text": "a", "state": "nope"}]}})}]) is None
    assert progress_from_messages([{"role": "tool", "name": SET_TOOL, "content": "not json"}]) is None


def test_the_copy_handed_out_is_not_the_live_list():
    conv = Conversation()
    conv.set_progress(None, STEPS)
    copy = conv.progress()
    copy["steps"][0]["state"] = "done"
    assert conv.progress()["steps"][0]["state"] == "to_do"


# -- the tools, on the real server ------------------------------------------------------

def _server(world, transport, **extra):
    from mcp_server import build_server
    from mcp_tools.context import ServerContext
    return build_server(ServerContext(
        app_data_dir=world.data, profile_resolver=world.bridge._mcp_served_profile,
        transport=transport, dev_tools=False, **extra))


def _tools(server):
    from tests.app._mcp_seed import surface_in_memory
    return set(asyncio.run(surface_in_memory(server))["tools"])


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.use_local()
    yield w
    w.close()


def test_they_are_the_panels_alone(world):
    """The list is drawn in WIMI's panel; an outside client over in-app has
    its own chat (the scope ask_user has, owner's Q11). Not on stdio."""
    for name in tools.TOOL_NAMES:
        assert name in _tools(_server(world, "panel"))
        assert name not in _tools(_server(world, "in-app"))
        assert name not in _tools(_server(world, "stdio"))
    assert PANE_TRANSPORTS == ("panel", "in-app")


def test_a_runs_question_does_not_list_them(world):
    """Nobody watches a run's questions, and showing them this way is a
    later choice: the tools are not registered there at all."""
    from mcp_tools.context import LoopRunScope
    listed = _tools(_server(world, "panel", loop_run=LoopRunScope(run_id=1, batch_id=1, session_id=1)))
    assert not set(tools.TOOL_NAMES) & listed
    assert "ask_user" in listed, "the same panel server, built for a run"


def test_with_no_panel_they_are_refused(world):
    from tests.app._mcp_seed import call
    reply = call(_server(world, "panel"), tools.SET_TOOL, {"steps": STEPS})
    assert reply == {"error": tools.NO_PANEL_MESSAGE, "code": "no_panel"}


def test_the_tools_hand_their_arguments_to_the_hop(world):
    from tests.app._mcp_seed import call
    seen = []

    def hop(action, args):
        seen.append((action, args))
        return {"ok": True}
    server = _server(world, "panel", progress=hop)
    assert call(server, tools.SET_TOOL, {"steps": STEPS, "title": "Three"}) == {"ok": True}
    assert call(server, tools.MARK_TOOL, {"step": 2, "state": "done"}) == {"ok": True}
    assert seen == [("set", {"title": "Three", "steps": STEPS}),
                    ("mark", {"step": 2, "state": "done"})]


# -- the panel, end to end ----------------------------------------------------------------

def _tool_replies(world, name):
    return [json.loads(m["content"]) for m in world.panel.jobs.conversation.wire()
            if m["role"] == "tool" and m["name"] == name]


def _state(world):
    return json.loads(world.panel.getPanelState())["data"]


def test_set_mark_started_and_done_reach_the_page_and_the_state(world):
    world.script.replies = [
        openai_tool_reply("p1", tools.SET_TOOL, {"title": "Three questions", "steps": STEPS}),
        openai_tool_reply("p2", tools.MARK_TOOL, {"step": 1, "state": "started"}),
        openai_tool_reply("p3", tools.MARK_TOOL, {"step": 1, "state": "done"}),
        openai_tool_reply("p4", tools.MARK_TOOL, {"step": 2, "state": "started"}),
        openai_text_reply("Working on the second one."),
    ]
    end = world.send("Log the three questions I missed.")
    assert end["state"] == "done", end
    events = [e for e in world.events if e["kind"] == "progress"]
    assert [e["changed"] for e in events] == [None, 1, 1, 2]
    assert [s["state"] for s in events[1]["plan"]["steps"]] == ["started", "to_do", "to_do"]
    assert [s["state"] for s in events[-1]["plan"]["steps"]] == ["done", "started", "to_do"]
    replies = _tool_replies(world, tools.MARK_TOOL)
    assert replies[-1]["ok"] is True and replies[-1]["changed"] == 2
    assert "1 of 3 done" in replies[-1]["message"]
    progress = _state(world)["progress"]
    assert progress["title"] == "Three questions"
    assert [s["state"] for s in progress["steps"]] == ["done", "started", "to_do"]


def test_a_bad_list_is_refused_in_the_error_shape_and_changes_nothing(world):
    world.script.replies = [
        openai_tool_reply("p1", tools.SET_TOOL, {"steps": ["x"] * 21}),
        openai_tool_reply("p2", tools.MARK_TOOL, {"step": 1, "state": "done"}),
        openai_text_reply("I will keep it short."),
    ]
    world.send("Do a lot.")
    [bad] = _tool_replies(world, tools.SET_TOOL)
    assert bad["code"] == "bad_steps"
    assert bad["error"].startswith("Nothing was changed.") and "at most 20" in bad["error"]
    [mark] = _tool_replies(world, tools.MARK_TOOL)
    assert mark["code"] == "bad_steps" and "set_progress_steps first" in mark["error"]
    assert not [e for e in world.events if e["kind"] == "progress"]
    assert _state(world)["progress"] is None
    finished = [e for e in world.events if e.get("kind") == "tool_finished"
                and e.get("name") == tools.SET_TOOL]
    assert finished and finished[0]["code"] == "bad_steps", "the panel draws the sentence"


def test_the_list_survives_a_reopen_and_new_clears_it(world):
    world.script.replies = [
        openai_tool_reply("p1", tools.SET_TOOL, {"steps": STEPS}),
        openai_tool_reply("p2", tools.MARK_TOOL, {"step": 1, "state": "done"}),
        openai_text_reply("One done."),
    ]
    world.send("Log them.")
    # The queued connection hands turn_end to _deliver on the GUI thread,
    # which saves the conversation; with no event loop here, hand it over.
    world.panel._deliver(json.dumps(world.turn_end()))
    saved_id = world.panel.jobs.conversation.stored_id
    assert saved_id is not None, "the conversation was saved at turn end"
    cleared = json.loads(world.panel.clearConversation())
    assert cleared["success"]
    assert _state(world)["progress"] is None, "New clears the list"
    reopened = json.loads(world.panel.openConversation(saved_id))
    assert reopened["success"], reopened
    assert [s["state"] for s in reopened["data"]["progress"]["steps"]] == ["done", "to_do", "to_do"]
    assert _state(world)["progress"] == reopened["data"]["progress"]


def test_the_panel_prompt_tells_the_model_about_the_tools():
    from app.assistant.client import PANEL_SYSTEM_NOTE
    assert tools.SET_TOOL in PANEL_SYSTEM_NOTE and tools.MARK_TOOL in PANEL_SYSTEM_NOTE


# -- in a run over a session ----------------------------------------------------------------

class _Pane:
    def __init__(self, session_id):
        self.session_id = session_id
        self.touch_watcher = None

    def get_status(self):
        return {"open": True, "url": ""}


def test_in_a_run_the_tools_are_not_there_and_the_run_carries_on(world):
    world.bridge._browser_pane_controller = _Pane(world.profile.session_id)
    world.user_db.update_device_settings(browser_control_enabled=1)
    world.script.replies = [
        openai_tool_reply("p1", tools.SET_TOOL, {"steps": STEPS}),
        openai_text_reply("Carried on without a list.\nLOOP: last"),
    ]
    started = json.loads(world.panel.startLoopRun(json.dumps({
        "instruction": "Log whether I got it right.", "question_cap": 3,
        "pause_seconds": 1, "collect_mode": "metadata"})))
    assert started["success"], started
    assert world.pump(lambda: world.panel.jobs.wait(0)), "the run never ended"
    [run] = world.user_db.list_loop_runs()
    assert run["status"] == "finished" and run["items_done"] == 1, run
    assert not [e for e in world.events if e["kind"] == "progress"], "nothing was drawn"
    finished = [e for e in world.events if e.get("kind") == "tool_finished"
                and e.get("name") == tools.SET_TOOL]
    assert finished and not finished[0].get("ok"), finished
    assert _state(world)["progress"] is None


def test_the_hop_refuses_a_runs_conversation_should_one_reach_it(world):
    conv = Conversation()
    conv.loop_scope = {"run_id": 1, "batch_id": 1, "session_id": 1}
    reply = world.panel._progress_hop(conv)("set", {"steps": STEPS})
    assert reply == {"error": tools.IN_RUN_MESSAGE, "code": "unattended_run"}
    assert conv.progress() is None
