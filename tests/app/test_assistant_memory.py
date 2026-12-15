"""The assistant's memory through the panel and the server (#1089).

Owner, 2026-11-21: memories per question bank, per exam and general, in the
profile, saved by the assistant; outside apps may READ them ("yes" to
"outside apps can read memories"). These pin:

* the system prompt's block: what it holds, its order, its cap;
* the tools: ``list_memories`` on every transport through the read-only
  reader and never writing, the three writes on the panel and, since
  #1104, the in-app HTTP server, never stdio;
* the write path: the jobs thread hands the write to the GUI thread, which
  writes into the conversation's own profile, and refuses another one;
* the action rows ("Remembered for AMBOSS").

These tests run no Qt event loop, so the GUI thread's queue is a plain
queue drained on the main thread, exactly as the queued signal would be
(``AssistantPanelBridge._post_to_gui``).
"""
from __future__ import annotations

import asyncio
import json
import queue

import pytest

from app.assistant.actions import finished_action, running_action
from app.assistant.memory import MEMORY_HEADER, memory_note
from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app._mcp_seed import call, file_state, seed_profile, surface_in_memory
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit


# -- the system prompt's block -------------------------------------------------

def _rows(scope, n, size=60, start=1):
    return [{"id": start + i, "scope": scope, "text": f"{scope} {i} " + "x" * size}
            for i in range(n)]


def test_the_block_names_the_exam_and_bank_and_lists_general_exam_bank():
    note, shown = memory_note(
        {"general": _rows("general", 1), "exam": _rows("exam", 1, start=10),
         "bank": _rows("bank", 1, start=20)},
        exam=(4, "Step 1"), bank=(2, "AMBOSS"))
    assert note.startswith(MEMORY_HEADER)
    assert "The open exam is Step 1 (exam_id 4)." in note
    assert "The question bank in the pane is AMBOSS (bank_id 2)." in note
    order = [note.index(h) for h in ("General:", "For the exam Step 1:",
                                     "For the question bank AMBOSS:")]
    assert order == sorted(order)
    assert "- [memory 20] bank 0" in note
    assert shown == [1, 10, 20]


def test_the_block_is_capped_and_fills_the_bank_first():
    note, shown = memory_note(
        {"general": _rows("general", 20, 400), "exam": _rows("exam", 20, 400, 100),
         "bank": _rows("bank", 20, 400, 200)},
        exam=(4, "Step 1"), bank=(2, "AMBOSS"), budget=4000)
    lines = [l for l in note.splitlines() if l.startswith("- [memory")]
    assert sum(len(l) + 1 for l in lines) <= 4000
    assert all(i >= 200 for i in shown)  # the bank's notes won the budget
    assert len(shown) == 9  # nine 420-character lines fit in 4,000
    assert f"{60 - len(shown)} more memories did not fit" in note
    assert len(note) < 4000 + 1200


def test_nothing_open_and_nothing_remembered_adds_nothing():
    assert memory_note({"general": [], "exam": [], "bank": []}) == ("", [])
    note, shown = memory_note({"general": [], "exam": [], "bank": []}, bank=(2, "AMBOSS"))
    assert "Nothing is remembered here yet." in note and shown == []


# -- the action rows -------------------------------------------------------------

def test_a_memory_tool_is_an_action_row():
    reply = json.dumps({"ok": True, "memory": {"id": 3, "scope": "bank", "for": "AMBOSS",
                                               "text": "Correct is the third column."}})
    row = finished_action("remember", {"scope": "bank"}, reply, False)["action"]
    assert (row["verb"], row["target"], row["state"], row["result"]) == (
        "Remembered", "for AMBOSS", "done", "“Correct is the third column.”")
    assert running_action("forget_memory", {})["action"]["state"] == "running"
    refused = finished_action("remember", {}, json.dumps(
        {"error": "WIMI did not save that memory: it looks like it holds a key.",
         "code": "refused"}), False)["action"]
    assert refused["state"] == "error" and refused["result"].startswith("refused: WIMI did not")
    gone = finished_action("forget_memory", {}, json.dumps(
        {"ok": True, "forgotten": True, "memory": {"id": 1, "scope": "general",
                                                   "text": "old"}}), False)["action"]
    assert (gone["verb"], gone["target"]) == ("Forgot", "in general")


# -- the tools on each transport -------------------------------------------------

@pytest.fixture
def stdio(tmp_path):
    from database import UserDatabase
    from database.master_db import MasterDatabase
    from mcp_server import build_server
    from mcp_tools.context import stdio_context
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "nora")
    db = UserDatabase(profile.db_path, profile.user_id, "nora",
                      device_id=master.get_device_id())
    db.add_assistant_memory("general", "Answer in short bullets.")
    db.add_assistant_memory("exam", "Blocks are 40 questions.", exam_id=profile.exam_id)
    db.close()
    master.close()
    yield {"server": build_server(stdio_context(data, "nora")), "profile": profile}


WRITES = {"remember", "update_memory", "forget_memory"}


def test_a_stdio_client_reads_memories_and_cannot_write_one(stdio):
    """stdio has no window to hop to, so no writes (#1104 kept that; the
    in-app server's outside clients write, test_outside_client_parity.py)."""
    tools = set(asyncio.run(surface_in_memory(stdio["server"]))["tools"])
    assert "list_memories" in tools
    assert not (WRITES & tools)


def test_list_memories_pages_filters_and_never_writes(stdio):
    path = stdio["profile"].db_path
    before = file_state(path)
    every = call(stdio["server"], "list_memories")
    assert set(every) >= {"items", "total", "offset", "limit", "truncated", "next_offset"}
    assert [m["scope"] for m in every["items"]] == ["general", "exam"]
    assert every["items"][1]["exam_name"] == "nora exam"
    exam_only = call(stdio["server"], "list_memories", {"scope": "exam"})
    assert [m["text"] for m in exam_only["items"]] == ["Blocks are 40 questions."]
    one = call(stdio["server"], "list_memories", {"limit": 1})
    assert one["truncated"] is False and one["next_offset"] == 1
    bad = call(stdio["server"], "list_memories", {"scope": "subject"})
    assert bad["code"] == "bad_argument"
    assert file_state(path) == before


def _panel_tools(world, *, memory):
    from app.assistant.client import build_panel_server, panel_context
    ctx = panel_context(app_data_dir=world.data,
                        profile_resolver=world.bridge._mcp_served_profile,
                        student_messages=list, memory=memory)
    return set(asyncio.run(surface_in_memory(build_panel_server(ctx)))["tools"])


def test_the_writes_are_the_panels_and_need_its_hop(panel):
    assert WRITES <= _panel_tools(panel, memory=lambda op, args: {})
    without = _panel_tools(panel, memory=None)
    assert not (WRITES & without) and "list_memories" in without


def test_the_in_app_server_has_the_writes_with_its_hop_and_stdio_never(panel):
    """#1104: the in-app SSE / Streamable HTTP server builds its context
    with the outside hop, so its clients list the writes; a stdio context
    with a hop forced onto it still does not."""
    from mcp_server import build_server
    from mcp_tools.context import stdio_context
    server = panel.bridge._build_in_app_mcp_server()
    assert WRITES <= set(asyncio.run(surface_in_memory(server))["tools"])
    ctx = stdio_context(panel.data)
    ctx.memory = lambda op, args: {}
    assert not (WRITES & set(asyncio.run(surface_in_memory(build_server(ctx)))["tools"]))


# -- the write path, end to end --------------------------------------------------

class GuiQueue:
    """The GUI thread's queue, drained on the main thread while a turn runs."""

    def __init__(self, panel):
        self.q = queue.Queue()
        panel._post_to_gui = self.q.put

    def run_turn(self, world, text):
        reply = json.loads(world.panel.send(text))
        assert reply["success"], reply
        for _ in range(600):
            if world.panel.jobs.wait(0.05):
                break
            while not self.q.empty():
                self.q.get()()
        assert world.panel.jobs.wait(1), "the turn never ended"
        return world.turn_end()


class FakePane:
    def __init__(self, url):
        self.url, self.session_id = url, None

    def get_status(self):
        return {"url": self.url}


@pytest.fixture
def panel(tmp_path):
    w = World(tmp_path)
    w.use_local()
    w.gui = GuiQueue(w.panel)
    yield w
    w.close()


def _system(world, request_index=-1):
    messages = world.script.bodies()[request_index]["messages"]
    return messages[0]["content"] if messages[0]["role"] == "system" else ""


def test_remember_writes_on_the_gui_thread_and_the_next_send_reads_it(panel):
    import threading
    seen = []
    real = panel.panel._memory_op

    def spy(conversation, op, args):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(conversation, op, args)
    panel.panel._memory_op = spy
    panel.script.replies += [
        openai_tool_reply("c1", "remember", {"scope": "general",
                                             "text": "The student wants short answers."}),
        openai_text_reply("I will keep it short."),
    ]
    end = panel.gui.run_turn(panel, "Keep your answers short from now on.")
    assert end["state"] == "done", end
    assert seen == [True]  # written on the GUI (main) thread, never the jobs thread
    rows = panel.user_db.list_assistant_memories()
    assert [(r["scope"], r["text"]) for r in rows] == [
        ("general", "The student wants short answers.")]
    rows_drawn = [e["action"] for e in panel.events
                  if e.get("kind") == "tool_finished" and e.get("action")]
    assert [(a["verb"], a["target"]) for a in rows_drawn] == [("Remembered", "in general")]
    assert "short answers" not in _system(panel, 0)
    panel.script.replies += [openai_text_reply("Sure.")]
    panel.gui.run_turn(panel, "What is preload?")
    assert f"[memory {rows[0]['id']}] The student wants short answers." in _system(panel)
    assert panel.user_db.get_assistant_memory(rows[0]["id"])["last_used_at"]


def test_a_bank_memory_without_an_id_is_for_the_bank_in_the_pane(panel):
    bank = panel.user_db.create_question_source(source_name="AMBOSS",
                                                url="https://www.amboss.com")
    panel.bridge._browser_pane_controller = FakePane("https://next.amboss.com/us/q/1")
    panel.script.replies += [
        openai_tool_reply("c1", "remember", {"scope": "bank",
                                             "text": "Correct is the third column."}),
        openai_text_reply("Noted."),
    ]
    panel.gui.run_turn(panel, "Log this block.")
    assert "The question bank in the pane is AMBOSS" in _system(panel, 0)
    row = panel.user_db.list_assistant_memories("bank")[0]
    assert row["question_source_id"] == bank.id
    action = [e["action"] for e in panel.events if e.get("action")
              and e["action"].get("state") == "done"][-1]
    assert action["target"] == "for AMBOSS"


def test_a_secret_is_refused_through_the_tool_with_a_sentence(panel):
    panel.script.replies += [
        openai_tool_reply("c1", "remember", {"scope": "general",
                                             "text": "AMBOSS password: Tr0ub4dor&3"}),
        openai_text_reply("I will not keep that."),
    ]
    panel.gui.run_turn(panel, "Remember my password.")
    assert panel.user_db.list_assistant_memories() == []
    tool_reply = [m for m in panel.panel.jobs.conversation.wire() if m["role"] == "tool"][0]
    assert "key, password or token" in json.loads(tool_reply["content"])["error"]


def test_a_bank_memory_with_no_bank_open_asks_for_its_id(panel):
    panel.script.replies += [
        openai_tool_reply("c1", "remember", {"scope": "bank", "text": "x"}),
        openai_text_reply("ok"),
    ]
    panel.gui.run_turn(panel, "hi")
    tool_reply = [m for m in panel.panel.jobs.conversation.wire() if m["role"] == "tool"][0]
    assert json.loads(tool_reply["content"])["code"] == "no_bank"


def test_a_write_never_lands_in_a_profile_the_conversation_did_not_begin_in(panel):
    conversation = panel.panel.jobs.conversation
    panel.panel._pins[conversation] = (panel.user_db.user_id + 99, panel.user_db.db_path)
    result = panel.panel._memory_op(conversation, "remember",
                                    {"scope": "general", "text": "x"})
    assert result["code"] == "profile_changed"
    assert panel.user_db.list_assistant_memories() == []


def test_a_write_the_gui_thread_never_runs_times_out_and_stays_unwritten(panel):
    import threading
    panel.panel.MEMORY_TIMEOUT_S = 0.2
    held = []
    panel.panel._post_to_gui = held.append
    conversation = panel.panel.jobs.conversation
    panel.panel._pin(conversation)
    box = {}
    t = threading.Thread(target=lambda: box.update(r=panel.panel._memory_hop(conversation)(
        "remember", {"scope": "general", "text": "late"})))
    t.start()
    t.join(5)
    assert box["r"]["code"] == "not_ready"
    held[0]()  # the GUI thread gets to it late: it must not write
    assert panel.user_db.list_assistant_memories() == []


def test_the_hop_refuses_to_run_on_the_gui_thread(panel):
    hop = panel.panel._memory_hop(panel.panel.jobs.conversation)
    assert hop("remember", {"scope": "general", "text": "x"})["code"] == "wrong_thread"


def test_update_and_forget_through_the_panel(panel):
    m = panel.user_db.add_assistant_memory("general", "Long answers.")
    panel.script.replies += [
        openai_tool_reply("c1", "update_memory", {"memory_id": m["id"], "text": "Short answers."}),
        openai_tool_reply("c2", "forget_memory", {"memory_id": m["id"]}),
        openai_text_reply("Done."),
    ]
    panel.gui.run_turn(panel, "Change and then drop that note.")
    assert f"[memory {m['id']}] Long answers." in _system(panel, 0)
    assert panel.user_db.list_assistant_memories() == []
    verbs = [e["action"]["verb"] for e in panel.events
             if e.get("kind") == "tool_finished" and e.get("action")]
    assert verbs == ["Updated memory", "Forgot"]


# -- Settings' slots -------------------------------------------------------------

def test_settings_slots_list_edit_and_delete(panel):
    db, bridge = panel.user_db, panel.bridge
    bank = db.create_question_source(source_name="AMBOSS", url="amboss.com")
    g = db.add_assistant_memory("general", "Short answers.")
    b = db.add_assistant_memory("bank", "Column three.", bank_id=bank.id)
    listed = json.loads(bridge.getAssistantMemories("{}"))["data"]
    assert [m["id"] for m in listed["memories"]] == [g["id"], b["id"]]
    assert listed["max_text_chars"] == 500
    only_bank = json.loads(bridge.getAssistantMemories(json.dumps({"scope": "bank",
                                                                   "bank_id": bank.id})))
    assert [m["id"] for m in only_bank["data"]["memories"]] == [b["id"]]
    edited = json.loads(bridge.updateAssistantMemory(g["id"], "Very short answers."))
    assert edited["data"]["memory"]["text"] == "Very short answers."
    refused = json.loads(bridge.updateAssistantMemory(g["id"], "token: abcdef123"))
    assert refused["success"] is False and "key, password or token" in refused["error"]
    assert json.loads(bridge.deleteAssistantMemory(b["id"]))["data"]["deleted"] == b["id"]
    assert json.loads(bridge.deleteAssistantMemory(b["id"]))["success"] is False
