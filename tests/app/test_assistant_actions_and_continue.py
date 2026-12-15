"""#1079 follow-up: the 50-step cap with Continue, and the action rows.

Owner, after testing on machine B (#1079 comment 14585): "change the steps 50
with a continue button", and a more visual representation of the assistant
acting, drawn (by the owner's later choice) like Claude Code's action lines:
a status dot, a bold verb and its target, and one result line under it.

The rows' pieces come from ``app.assistant.actions``; the panel's Continue
is ``AssistantPanelBridge.continueTurn`` over ``AssistantJobs.continue_turn``.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app.assistant.actions import (
    ACTION_TOOLS, describe_call, finished_action, running_action,
)
from app.assistant.anki_actions import ANKI_TOOLS as ANKI_READ_TOOLS
from app.assistant.conversation import Conversation
from app.assistant.loop import DEFAULT_STEP_CAP, STEP_CAP_MESSAGE
from tests.app._assistant_fakes import ChunkStream, openai_text_reply, openai_tool_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


# -- the cap ----------------------------------------------------------------------

def test_the_cap_is_fifty_and_the_message_names_continue():
    assert DEFAULT_STEP_CAP == 50
    message = STEP_CAP_MESSAGE.format(cap=50)
    assert "used my 50 steps" in message and "Continue" in message
    assert "Ask again for less" not in message


@pytest.fixture
def capped(tmp_path):
    """A conversation whose turn has just used its (3) steps."""
    w = World(tmp_path, step_cap=3)
    w.use_local()
    w.script.replies += [
        (lambda _req, i=i: openai_tool_reply(f"c{i}", "get_current_profile", {}))
        for i in range(3)]
    end = w.send("Keep looking.")
    assert end["state"] == "step_cap", end
    _deliver_end(w)
    yield w
    w.close()


def _state(w):
    return json.loads(w.panel.getPanelState())["data"]


def _deliver_end(w):
    """The queued connection delivers turn_end to ``_deliver`` on the GUI
    thread; with no event loop here the test hands it over itself, as
    test_assistant_panel_conversations.py does."""
    w.panel._deliver(json.dumps(w.turn_end()))


def test_continue_carries_the_same_conversation_on_with_no_new_message(capped):
    w = capped
    assert _state(w)["can_continue"] is True
    before = w.panel.jobs.conversation
    wire_before = before.wire()
    w.script.replies += [openai_text_reply("Found it.")]
    reply = json.loads(w.panel.continueTurn())
    assert reply["success"], reply
    assert w.panel.jobs.wait(20)
    assert w.turn_end()["state"] == "done"
    _deliver_end(w)
    assert w.panel.jobs.conversation is before
    assert before.student_messages() == ["Keep looking."], "Continue added student text"
    # The model was sent the whole transcript, tool results included.
    last_request = json.loads(w.script.requests[-1].content)
    roles = [m["role"] for m in last_request["messages"] if m["role"] != "system"]
    assert roles.count("tool") == 3 and roles.count("user") == 1, roles
    assert before.wire()[:len(wire_before)] == wire_before
    assert _state(w)["can_continue"] is False, "Continue is gone once the turn finished"


def test_continue_saves_and_reopens_across_the_cap(capped):
    w = capped
    w.script.replies += [openai_text_reply("All three are fine.")]
    assert json.loads(w.panel.continueTurn())["success"]
    assert w.panel.jobs.wait(20)
    _deliver_end(w)
    stored_id = w.panel.jobs.conversation.stored_id
    assert stored_id is not None
    row = w.user_db.get_assistant_conversation(stored_id)
    assert row["messages"] == w.panel.jobs.conversation.wire()
    before = w.panel.jobs.transcript()
    assert json.loads(w.panel.clearConversation())["success"]
    reopened = json.loads(w.panel.openConversation(stored_id))
    assert reopened["success"], reopened
    assert reopened["data"]["transcript"] == before
    assert _state(w)["can_continue"] is False, "a reopened conversation has no Continue"


@pytest.mark.parametrize("how", ["send", "new", "profile"])
def test_continue_goes_away(capped, how):
    w = capped
    if how == "send":
        w.script.replies += [openai_text_reply("Ok.")]
        w.send("Never mind.")
        _deliver_end(w)
    elif how == "new":
        w.panel.clearConversation()
    else:
        w.bridge.userDatabaseLoaded.emit(w.profile.user_id)
    assert _state(w)["can_continue"] is False
    reply = json.loads(w.panel.continueTurn())
    assert reply["success"] is False and reply["data"]["code"] == "nothing_to_continue"


def test_nothing_to_continue_on_a_fresh_conversation(tmp_path):
    w = World(tmp_path)
    try:
        w.use_local()
        assert json.loads(w.panel.continueTurn())["data"]["code"] == "nothing_to_continue"
        w.script.replies += [openai_text_reply("Hi.")]
        w.send("Hello")
        _deliver_end(w)
        assert _state(w)["can_continue"] is False, "a finished turn offers no Continue"
    finally:
        w.close()


def test_stop_works_during_a_continued_turn(capped):
    w = capped
    hanging = ChunkStream(openai_text_reply(*[f"w{i} " for i in range(20)]), hold_after=3)
    w.script.replies += [hanging]
    assert json.loads(w.panel.continueTurn())["success"]
    deadline = time.monotonic() + 20
    while not [e for e in w.events if e["kind"] == "text"]:
        assert time.monotonic() < deadline, w.events
        time.sleep(0.02)
    assert json.loads(w.panel.cancel())["data"]["stopped"] is True
    assert w.panel.jobs.wait(10)
    assert w.turn_end()["state"] == "cancelled"


def test_each_tool_call_says_its_step(tmp_path):
    w = World(tmp_path, step_cap=5)
    try:
        w.use_local()
        w.script.replies += [openai_tool_reply("c1", "get_current_profile", {}),
                             openai_text_reply("Done.")]
        w.send("Who am I?")
        started = [e for e in w.events if e["kind"] == "tool_started"][0]
        assert started["step"] == 1 and started["step_cap"] == 5
        # #1090: a tool with no pose keeps its name, capitalised to sit
        # after "Step N of 50:" beside WIMI's words.
        assert started["doing"] == "Using get current profile"
        assert "action" not in started, "only the pane's tools are action rows"
    finally:
        w.close()


# -- the rows' pieces ---------------------------------------------------------------

def _reply(**kw):
    return json.dumps({"ok": True, "host": "next.amboss.com", "title": "Question 2", **kw})


def _row(name, args, content, is_error=False):
    return finished_action(name, args, content, is_error)["action"]


def test_every_pane_tool_is_a_row_and_nothing_else_is():
    # #1089: the assistant's memory tools are rows too ("Remembered for AMBOSS").
    assert set(ACTION_TOOLS) == {"bank_navigate", "bank_back", "bank_reload", "bank_scroll",
                                 "bank_find", "bank_click", "bank_type", "bank_press_key",
                                 "bank_snapshot", "read_bank_page",
                                 "read_bank_page_code",  # #1106
                                 # #1153 Wave 5: the list of the page's images.
                                 # (A copy files a change, so it is not a row.)
                                 "bank_list_images",
                                 "remember", "update_memory", "forget_memory",
                                 # #1203 Wave 2: each read of the student's Anki.
                                 *ANKI_READ_TOOLS}
    assert running_action("list_entries", {}) == {}
    assert finished_action("list_entries", {}, "{}", False) == {}


@pytest.mark.parametrize("name, args, content, verb, target, result", [
    ("bank_click", {"label": "next page"},
     _reply(label="Go to next page", navigated=True), "Click",
     "“Go to next page”", "opened “Question 2”"),
    ("read_bank_page", {}, json.dumps({"host": "next.amboss.com", "text": "x" * 1200,
                                       "cut": False}),
     "Read", "next.amboss.com", "1,200 characters read"),
    ("bank_navigate", {"url": "https://next.amboss.com/us/questions?token=SECRET"},
     _reply(loaded=True), "Open", "next.amboss.com", "loaded “Question 2”"),
    ("bank_find", {"text": "next page"}, _reply(total=3, matches=[{}, {}, {}]),
     "Find", "“next page”", "3 matches"),
    ("bank_type", {"text": "beta blockers", "label": "Search"},
     _reply(field="Search", password=False), "Type", "into “Search”",
     "typed “beta blockers”"),
    ("bank_press_key", {"key": "Enter"}, _reply(key="Enter", navigated=False),
     "Press", "Enter", "done"),
    ("bank_scroll", {"where": "down"}, _reply(moved=683, at_bottom=True),
     "Scroll", "down", "moved 683 px, at the bottom"),
])
def test_a_finished_row(name, args, content, verb, target, result):
    row = _row(name, args, content)
    assert (row["verb"], row["target"], row["state"], row["result"]) == (
        verb, target, "done", result)
    assert "SECRET" not in json.dumps(row) and "https://" not in json.dumps(row)


@pytest.mark.parametrize("code, result", [
    ("not_allowed", "declined: you answered Don’t"),
    ("not_answered", "declined: no answer within a minute"),
    ("stopped", "stopped: you pressed Stop"),
    ("pane_blank", "refused: the pane is empty"),
    ("browser_control_off", "refused: controlling the bank page is off"),
])
def test_a_refused_row(code, result):
    row = _row("bank_click", {"label": "Submit answers"},
               json.dumps({"error": "a sentence", "code": code}))
    assert row["state"] == "error" and row["result"] == result
    assert row["target"] == "“Submit answers”"


def test_a_failed_tool_is_an_error_row():
    assert _row("bank_back", {}, "boom", True)["state"] == "error"


def test_typing_is_shown_only_when_short_and_never_from_a_password():
    long_text = "y" * 41
    row = _row("bank_type", {"text": long_text}, _reply(field="Notes", password=False))
    assert row["result"] == "typed 41 characters" and long_text not in json.dumps(row)
    row = _row("bank_type", {"text": "hunter2"}, _reply(field="Password", password=True))
    assert row["result"] == "typed into a password field"
    assert "hunter2" not in json.dumps(row)
    running = running_action("bank_type", {"text": "hunter2", "label": "Password"})
    assert "hunter2" not in json.dumps(running)
    assert "hunter2" not in describe_call("bank_type", {"text": "hunter2"})


def test_the_step_line_says_what_it_is_doing():
    # #1090: the step line reads WIMI's words (test_wimi_the_fox_words.py).
    assert describe_call("bank_click", {"label": "Go to next page"}) == \
        "Pawing at “Go to next page”"
    assert describe_call("bank_navigate", {"url": "https://next.amboss.com/x?t=1"}) == \
        "Following the trail to next.amboss.com"
    assert describe_call("read_bank_page", {}) == "Magnifying glass out on the bank page"
    assert describe_call("bank_type", {"text": "x"}) == "Jotting into the field"


def test_a_reopened_conversation_draws_its_actions_as_rows():
    conv = Conversation()
    conv.add_user("Next question please")
    conv.add_assistant("", [{"id": "c1", "name": "bank_click",
                             "arguments": {"label": "next page"}}])
    conv.add_tool_result("c1", "bank_click", _reply(label="Go to next page", navigated=False))
    conv.add_assistant("Done.")
    reopened = Conversation.from_messages(json.loads(json.dumps(conv.wire())))
    assert reopened.transcript() == conv.transcript()
    action = conv.transcript()[1]
    assert action["role"] == "action"
    assert action["action"] == {"tool": "bank_click", "kind": "click", "verb": "Click",
                                "target": "“Go to next page”",
                                "state": "done", "result": "done"}
    assert action["text"] == "Click “Go to next page” done"


# -- the panel's markup ------------------------------------------------------------

def _js():
    return (ROOT / "src/web/js/assistant.js").read_text(encoding="utf-8")


def test_the_rows_are_text_with_the_state_in_words():
    js = _js()
    assert "innerHTML" not in js
    # #1090: the dot became WIMI (actionFox), still decoration for assistive tech.
    fox = js[js.index("function actionFox"):js.index("function fillAction")]
    assert "slot.setAttribute('aria-hidden', 'true')" in fox
    body = js[js.index("function fillAction"):js.index("function startAction")]
    assert "actionFox(action, row.dataset.state)" in body
    assert "assistant-sr-only" in body and "STATE_TEXT" in body
    assert "elbow.setAttribute('aria-hidden', 'true')" in body
    assert "\\u23bf" in body
    group = js[js.index("function actionGroup"):js.index("function countActions")]
    assert "aria-expanded" in group and "aria-controls" in group
    assert "toggle.type = 'button'" in group


def test_the_fox_respects_reduced_motion_and_uses_tokens():
    # #1090 replaced #1079's dot with WIMI; the reduced-motion rule and the
    # error token moved with it (test_assistant_panel_wimi_the_fox.py drives
    # them rendered).
    css = (ROOT / "src/web/css/assistant.css").read_text(encoding="utf-8")
    block = css[css.index("the assistant's actions, as Claude Code draws them"):]
    assert "@media (prefers-reduced-motion: reduce)" in block
    assert "animation: none" in block
    assert "font-family: var(--font-mono)" in block
    assert ".assistant-action-dot" not in block
    assert "fill: var(--color-error)" in block


def test_the_message_bar_has_continue():
    html = (ROOT / "src/web/html/assistant.html").read_text(encoding="utf-8")
    actions = html[html.index('class="assistant-form-actions"'):]
    actions = actions[:actions.index('id="assistant-send"')]
    assert 'id="assistant-continue"' in actions and ">Continue<" in actions
    assert 'data-testid="assistant-continue" hidden' in actions
