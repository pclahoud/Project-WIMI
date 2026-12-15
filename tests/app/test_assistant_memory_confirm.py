"""#1089, owner 2026-11-21: "Ask me for those", and "yes" to adding by hand.

* A memory saved (or edited) after the assistant read or controlled the
  question bank page since the student's last message waits for the
  student's Allow in the panel, through #1079's ``BrowserConfirmations``:
  since #1117 with no time limit (the memory is written first, waiting); Stop,
  New, reopening, a profile switch
  and closing end the wait and leave the memory waiting, asked again in the
  panel and Settings. Other memories, and forgetting, are not asked about.
  The tool's reply says ``saved`` true or false.
* Settings' ``addAssistantMemory`` adds one by hand under the same rules.

No Qt event loop runs here: the GUI queue is drained on the main thread
(see ``tests/app/test_assistant_memory.py``), and the student's answer is a
thread that watches the confirmations, as the panel's page would.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.assistant.conversation import Conversation
from app.browser_control import BrowserConfirmations
from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app.test_assistant_memory import GuiQueue
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit

WEB = Path(__file__).resolve().parents[2] / "src" / "web"


# -- what counts as having touched the page ------------------------------------

def _conv(*steps):
    c = Conversation()
    for kind, value in steps:
        if kind == "user":
            c.add_user(value)
        elif kind == "call":
            c.add_assistant("", [{"id": value, "name": value, "arguments": {}}])
        elif kind == "result":
            c.add_tool_result(value, value, "{}")
    return c


@pytest.mark.parametrize("steps, touched", [
    ([("user", "hi")], False),
    ([("user", "hi"), ("call", "list_entries"), ("result", "list_entries")], False),
    ([("user", "hi"), ("call", "read_bank_page")], True),
    ([("user", "hi"), ("call", "bank_snapshot"), ("result", "bank_snapshot")], True),
    ([("user", "hi"), ("call", "bank_click")], True),
    # A read before the student's last message does not count.
    ([("user", "a"), ("call", "read_bank_page"), ("result", "read_bank_page"),
      ("user", "b"), ("call", "list_entries")], False),
])
def test_what_counts_as_reading_or_controlling_the_page(steps, touched):
    assert _conv(*steps).touched_bank_page() is touched


# -- the panel, end to end -------------------------------------------------------

@pytest.fixture
def panel(tmp_path):
    w = World(tmp_path)
    w.use_local()
    w.gui = GuiQueue(w.panel)
    w.confirmations = BrowserConfirmations(timeout_s=5)
    w.bridge._screen_driver = SimpleNamespace(confirmations=w.confirmations)
    yield w
    w.close()


def _answer_when_asked(world, action):
    """The student: wait for a confirmation, then do ``action(id)``."""
    seen = {}

    def watch():
        for _ in range(400):
            pending = world.confirmations.pending()
            if pending:
                seen.update(pending[0])
                action(pending[0]["id"])
                return
            time.sleep(0.02)
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    return seen


def _read_then_remember(world, text="AMBOSS hides the explanation behind a tab."):
    world.script.replies += [
        openai_tool_reply("c1", "read_bank_page", {}),
        openai_tool_reply("c2", "remember", {"scope": "general", "text": text}),
        openai_text_reply("Done."),
    ]


def _memory_reply(world):
    replies = [m for m in world.panel.jobs.conversation.wire()
               if m["role"] == "tool" and m["name"] == "remember"]
    return json.loads(replies[-1]["content"])


def test_after_reading_the_page_a_memory_waits_for_allow(panel):
    _read_then_remember(panel)
    asked = _answer_when_asked(panel, lambda cid: panel.panel.answerBrowserConfirmation(cid, True))
    panel.gui.run_turn(panel, "Log this block.")
    assert asked["action"] == "remember"
    assert asked["text"] == "AMBOSS hides the explanation behind a tab."
    assert asked["host"] == "in general"
    assert any(e.get("kind") == "browser_confirm" and e.get("action") == "remember"
               for e in panel.events)
    assert _memory_reply(panel)["saved"] is True
    assert [m["text"] for m in panel.user_db.list_assistant_memories()] == [
        "AMBOSS hides the explanation behind a tab."]


def test_dont_saves_nothing_and_the_reply_says_so(panel):
    _read_then_remember(panel)
    _answer_when_asked(panel, lambda cid: panel.panel.answerBrowserConfirmation(cid, False))
    panel.gui.run_turn(panel, "Log this block.")
    reply = _memory_reply(panel)
    assert (reply["saved"], reply["code"]) == (False, "not_allowed")
    assert panel.user_db.list_assistant_memories() == []
    assert panel.user_db.list_pending_assistant_memories() == [], "Don't deletes it"
    row = [e["action"] for e in panel.events if e.get("kind") == "tool_finished"
           and (e.get("action") or {}).get("tool") == "remember"][0]
    assert row["result"] == "not saved: you answered Don’t"


def test_a_memory_prompt_has_no_time_limit(panel):
    """#1117, owner decision 7: "A memory prompt waits until answered". The
    confirmations' own limit is far shorter than the answer here, and the
    memory is still saved."""
    panel.confirmations.timeout_s = 0.2
    _read_then_remember(panel)
    asked = {}

    def late(cid):
        time.sleep(0.8)  # four times the click limit
        asked["ok"] = panel.panel.answerBrowserConfirmation(cid, True)
    _answer_when_asked(panel, late)
    panel.gui.run_turn(panel, "Log this block.")
    assert json.loads(asked["ok"])["success"]
    assert _memory_reply(panel)["saved"] is True
    prompt = [e for e in panel.events if e.get("kind") == "browser_confirm"][0]
    assert prompt["timeout_s"] is None and prompt["memory_id"]


def test_while_it_waits_the_memory_is_in_the_profile_and_never_in_use(panel):
    _read_then_remember(panel)
    seen = {}

    def look(cid):
        seen["pending"] = [m["text"] for m in panel.user_db.list_pending_assistant_memories()]
        seen["active"] = panel.user_db.list_assistant_memories()
        seen["note"] = panel.user_db.assistant_memories_for()
        panel.panel.answerBrowserConfirmation(cid, True)
    _answer_when_asked(panel, look)
    panel.gui.run_turn(panel, "Log this block.")
    assert seen["pending"] == ["AMBOSS hides the explanation behind a tab."]
    assert seen["active"] == [] and seen["note"]["general"] == []


def test_the_owner_chose_sixty_seconds_for_a_click():
    assert BrowserConfirmations().timeout_s == 60.0


def _drain(panel):
    for _ in range(600):
        if panel.panel.jobs.wait(0.05):
            break
        while not panel.gui.q.empty():
            panel.gui.q.get()()


@pytest.mark.parametrize("how", ["cancel", "clearConversation"])
def test_stop_or_new_ends_the_wait_and_keeps_the_memory_waiting(panel, how):
    _read_then_remember(panel)
    _answer_when_asked(panel, lambda _cid: getattr(panel.panel, how)())
    reply = json.loads(panel.panel.send("Log this block."))
    assert reply["success"]
    _drain(panel)
    assert panel.user_db.list_assistant_memories() == []
    assert [m["text"] for m in panel.user_db.list_pending_assistant_memories()] == [
        "AMBOSS hides the explanation behind a tab."]
    if how == "cancel":  # the conversation is still the one on screen
        reply = _memory_reply(panel)
        assert (reply["code"], reply["saved"], reply["asked_again"]) == (
            "waiting_for_student", False, True)
    # New cancels the old conversation's turn, which may end before its tool
    # result is recorded, so the confirmation's own close is the evidence.
    closed = [e for e in panel.events if e.get("kind") == "browser_confirm_closed"]
    assert [e["outcome"] for e in closed] == ["stopped"]
    # ... and the panel lists it again, with Allow and Don't.
    state = json.loads(panel.panel.getPanelState())["data"]
    assert [p["text"] for p in state["pending_memories"]] == [
        "AMBOSS hides the explanation behind a tab."]


def test_a_profile_switch_keeps_the_memory_waiting_and_the_panel_asks_again(panel):
    _read_then_remember(panel)
    _answer_when_asked(panel, lambda _cid: panel.panel._on_profile_loaded(panel.user_db.user_id))
    assert json.loads(panel.panel.send("Log this block."))["success"]
    _drain(panel)
    assert panel.user_db.list_assistant_memories() == []
    closed = [e for e in panel.events if e.get("kind") == "browser_confirm_closed"]
    assert [e["outcome"] for e in closed] == ["stopped"]  # ended, not timed out
    assert any(e.get("kind") == "pending_memories_changed" for e in panel.events)
    pending = json.loads(panel.panel.getPendingMemories())["data"]["pending_memories"]
    assert [(p["kind"], p["where"]) for p in pending] == [("remember", "in general")]
    # The student answers it later, in the panel.
    answered = json.loads(panel.panel.answerPendingMemory(pending[0]["memory_id"], True))
    assert answered["success"]
    assert [m["text"] for m in panel.user_db.list_assistant_memories()] == [
        "AMBOSS hides the explanation behind a tab."]
    assert json.loads(panel.panel.getPendingMemories())["data"]["pending_memories"] == []


def test_settings_answers_a_waiting_memory_and_ends_the_live_prompt(panel):
    """Settings' Allow on a memory the panel is still asking about saves
    it, and the panel's prompt ends with the same answer, so the tool's
    reply says saved."""
    _read_then_remember(panel)

    def from_settings(_cid):
        mid = panel.user_db.list_pending_assistant_memories()[0]["id"]
        done = {}

        def on_gui():
            done["r"] = panel.bridge.answerAssistantMemory(mid, True)
        panel.gui.q.put(on_gui)  # Settings runs on the GUI thread
    _answer_when_asked(panel, from_settings)
    panel.gui.run_turn(panel, "Log this block.")
    assert _memory_reply(panel)["saved"] is True
    closed = [e for e in panel.events if e.get("kind") == "browser_confirm_closed"]
    assert [e["outcome"] for e in closed] == ["allow"]


def test_without_a_page_read_nothing_is_asked(panel):
    panel.script.replies += [
        openai_tool_reply("c1", "list_entries", {}),
        openai_tool_reply("c2", "remember", {"scope": "general", "text": "Short answers."}),
        openai_text_reply("Done."),
    ]
    panel.gui.run_turn(panel, "Keep it short.")
    assert not any(e.get("kind") == "browser_confirm" for e in panel.events)
    assert _memory_reply(panel)["saved"] is True


def test_a_memory_that_would_be_refused_is_never_asked_about(panel):
    _read_then_remember(panel, text="AMBOSS password: Tr0ub4dor&3")
    panel.gui.run_turn(panel, "Remember my login.")
    assert not any(e.get("kind") == "browser_confirm" for e in panel.events)
    assert "key, password or token" in _memory_reply(panel)["error"]


def test_forgetting_after_a_page_read_is_not_asked_about(panel):
    m = panel.user_db.add_assistant_memory("general", "Old note.")
    panel.script.replies += [
        openai_tool_reply("c1", "read_bank_page", {}),
        openai_tool_reply("c2", "forget_memory", {"memory_id": m["id"]}),
        openai_text_reply("Done."),
    ]
    panel.gui.run_turn(panel, "Drop that.")
    assert not any(e.get("kind") == "browser_confirm" for e in panel.events)
    assert panel.user_db.list_assistant_memories() == []


def test_an_edit_after_a_page_read_is_asked_about(panel):
    m = panel.user_db.add_assistant_memory("general", "Old note.")
    panel.script.replies += [
        openai_tool_reply("c1", "bank_snapshot", {}),
        openai_tool_reply("c2", "update_memory", {"memory_id": m["id"], "text": "New note."}),
        openai_text_reply("Done."),
    ]
    seen = {}

    def deny(cid):
        row = panel.user_db.get_assistant_memory(m["id"])
        seen["while"] = (row["text"], row["pending_text"], row["status"])
        panel.panel.answerBrowserConfirmation(cid, False)
    _answer_when_asked(panel, deny)
    panel.gui.run_turn(panel, "Fix that note.")
    # While it waited the memory kept its text, in use, with the edit beside it.
    assert seen["while"] == ("Old note.", "New note.", "active")
    row = panel.user_db.get_assistant_memory(m["id"])
    assert (row["text"], row["pending_text"]) == ("Old note.", None)


def test_an_edit_left_unanswered_waits_and_allow_applies_it(panel):
    m = panel.user_db.add_assistant_memory("general", "Old note.")
    panel.script.replies += [
        openai_tool_reply("c1", "bank_snapshot", {}),
        openai_tool_reply("c2", "update_memory", {"memory_id": m["id"], "text": "New note."}),
        openai_text_reply("Done."),
    ]
    _answer_when_asked(panel, lambda _cid: panel.panel.cancel())
    assert json.loads(panel.panel.send("Fix that note."))["success"]
    _drain(panel)
    assert [x["text"] for x in panel.user_db.list_assistant_memories()] == ["Old note."]
    pending = json.loads(panel.panel.getPendingMemories())["data"]["pending_memories"]
    assert [(p["kind"], p["old_text"], p["text"]) for p in pending] == [
        ("update", "Old note.", "New note.")]
    assert json.loads(panel.bridge.answerAssistantMemory(m["id"], True))["success"]
    assert [x["text"] for x in panel.user_db.list_assistant_memories()] == ["New note."]


def test_the_panel_draws_a_remember_row_and_answers_only_a_trusted_press():
    js = (WEB / "js/assistant.js").read_text(encoding="utf-8")
    branch = js[js.index("if (ev.action === 'remember')"):]
    branch = branch[:branch.index("} else {")]
    assert "ev.text" in branch and "textContent" in branch and "innerHTML" not in branch
    answer = js[js.index("async function answerConfirm"):]
    assert answer.index("if (!event.isTrusted) return;") < answer.index("answerBrowserConfirmation")


# -- adding by hand in Settings --------------------------------------------------

def test_settings_adds_a_memory_for_each_scope_under_the_same_rules(panel):
    db, bridge = panel.user_db, panel.bridge
    exam = db.fetchone("SELECT id FROM exam_contexts")["id"]
    bank = db.create_question_source(source_name="AMBOSS", url="amboss.com")

    def add(**memory):
        return json.loads(bridge.addAssistantMemory(json.dumps(memory)))
    assert add(scope="general", text="Short answers.")["success"]
    assert add(scope="exam", exam_id=exam, text="Blocks are 40.")["data"]["memory"][
        "exam_context_id"] == exam
    assert add(scope="bank", bank_id=bank.id, text="Column three.")["data"]["memory"][
        "question_source_id"] == bank.id
    refused = add(scope="general", text="api key = sk-proj-abcdefghijklmnopqrstuvwx")
    assert refused["success"] is False and "key, password or token" in refused["error"]
    assert add(scope="general", text="x" * 501)["success"] is False
    assert add(scope="exam", text="no exam named")["success"] is False
    listed = json.loads(bridge.getAssistantMemories("{}"))["data"]
    assert [m["scope"] for m in listed["memories"]] == ["general", "exam", "bank"]
    assert [b["name"] for b in listed["banks"]] == ["AMBOSS"]
    assert [e["id"] for e in listed["exams"]] == [exam]
