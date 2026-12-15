"""Memories inside a loop run (#1102, owner after Wave 1: "Queue them for
later").

A memory the assistant saves or edits during a run is written WAITING
(m056's ``status='pending'``) and the run carries on: nobody is asked
inside the run, and the student allows or refuses it afterwards in the
existing waiting-memory list. A forget is refused, as a removal is.

No Qt event loop runs here: the panel's GUI hop is a queue drained on the
main thread, as in ``tests/app/test_assistant_memory_confirm.py``.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from app.assistant.conversation import Conversation
from app.browser_control import BrowserConfirmations
from tests.app.test_assistant_memory import GuiQueue
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit


@pytest.fixture
def panel(tmp_path):
    w = World(tmp_path)
    w.use_local()
    w.gui = GuiQueue(w.panel)
    w.confirmations = BrowserConfirmations(timeout_s=5)
    w.bridge._screen_driver = SimpleNamespace(confirmations=w.confirmations)
    yield w
    w.close()


def _run_conversation(world):
    """A loop run's question, as the driver builds it: the run's scope,
    pinned to the profile the run started in, and the page already read."""
    db = world.user_db
    conv = Conversation()
    conv.loop_scope = {"run_id": 1, "batch_id": 1, "session_id": world.profile.session_id,
                       "collect_mode": "metadata",
                       "profile": [db.user_id, str(db.db_path)]}
    conv.add_user("This is a run over a block of questions.")
    conv.add_assistant("", [{"id": "c1", "name": "read_bank_page", "arguments": {}}])
    conv.add_tool_result("c1", "read_bank_page", "{}")
    assert conv.touched_bank_page()
    return conv


def _call_hop(world, conv, op, args):
    """Call the memory tool's hop on a worker, as the server does, while
    the GUI queue is drained here. Asserts nobody was asked meanwhile."""
    hop = world.panel._memory_hop(conv)
    box = {}
    worker = threading.Thread(target=lambda: box.update(out=hop(op, args)), daemon=True)
    worker.start()
    deadline = time.monotonic() + 10
    while worker.is_alive() and time.monotonic() < deadline:
        assert world.confirmations.pending() == [], "the run asked the student"
        while not world.gui.q.empty():
            world.gui.q.get()()
        time.sleep(0.01)
    assert not worker.is_alive(), "the memory tool blocked the run"
    return box["out"]


def test_a_memory_saved_in_a_run_is_queued_and_does_not_block(panel):
    conv = _run_conversation(panel)
    started = time.monotonic()
    out = _call_hop(panel, conv, "remember",
                    {"scope": "general", "text": "The bank hides the timer behind a menu."})
    assert time.monotonic() - started < 5, "it must not wait for an answer"
    assert out["code"] == "queued_for_student" and out["saved"] is False, out
    assert panel.user_db.list_assistant_memories() == [], "not in use yet"
    pending = panel.user_db.list_pending_assistant_memories()
    assert [m["text"] for m in pending] == ["The bank hides the timer behind a menu."]
    assert any(e.get("kind") == "pending_memories_changed" for e in panel.events)
    assert not any(e.get("kind") == "browser_confirm" for e in panel.events)


def test_an_edit_in_a_run_is_queued_too(panel):
    db = panel.user_db
    kept = db.add_assistant_memory("general", "The bank shows the timer.")
    conv = _run_conversation(panel)
    out = _call_hop(panel, conv, "update",
                    {"memory_id": kept["id"], "text": "The bank hides the timer."})
    assert out["code"] == "queued_for_student", out
    row = db.get_assistant_memory(kept["id"])
    assert row["text"] == "The bank shows the timer."
    assert row["pending_text"] == "The bank hides the timer."


def _queue_a_forget(panel):
    db = panel.user_db
    kept = db.add_assistant_memory("general", "The bank shows the timer.")
    out = _call_hop(panel, _run_conversation(panel), "forget", {"memory_id": kept["id"]})
    return kept["id"], out


def test_a_forget_in_a_run_is_queued_and_not_applied(panel):
    """Owner: "Queue it too" (m060). Not refused, not applied: the memory
    stays in use, and in front of the model, until the student answers."""
    started = time.monotonic()
    memory_id, out = _queue_a_forget(panel)
    assert time.monotonic() - started < 5, "it must not wait for an answer"
    assert out["code"] == "queued_for_student" and out["forgotten"] is False, out
    db = panel.user_db
    assert [m["text"] for m in db.list_assistant_memories()] == ["The bank shows the timer."]
    assert [m["text"] for m in db.assistant_memories_for()["general"]] == [
        "The bank shows the timer."]
    [waiting] = db.list_pending_assistant_memories()
    assert waiting["id"] == memory_id and waiting["pending_forget"] == 1
    assert any(e.get("kind") == "pending_memories_changed" for e in panel.events)
    assert not any(e.get("kind") == "browser_confirm" for e in panel.events)


def test_the_waiting_list_shows_it_as_a_forget(panel):
    import json
    memory_id, _ = _queue_a_forget(panel)
    reply = json.loads(panel.panel.getPendingMemories())
    [item] = reply["data"]["pending_memories"]
    assert item == {"memory_id": memory_id, "kind": "forget",
                    "text": "The bank shows the timer.", "where": "in general"}


def test_allow_forgets_it_afterwards(panel):
    import json
    memory_id, _ = _queue_a_forget(panel)
    reply = json.loads(panel.panel.answerPendingMemory(memory_id, True))
    assert reply["success"], reply
    db = panel.user_db
    assert db.get_assistant_memory(memory_id) is None
    assert db.list_pending_assistant_memories() == []


def test_dont_keeps_it_in_use(panel):
    import json
    memory_id, _ = _queue_a_forget(panel)
    reply = json.loads(panel.bridge.answerAssistantMemory(memory_id, False))
    assert reply["success"], reply
    db = panel.user_db
    row = db.get_assistant_memory(memory_id)
    assert row["text"] == "The bank shows the timer." and row["pending_forget"] == 0
    assert row["status"] == "active"
    assert db.list_pending_assistant_memories() == []


def test_one_change_waits_at_a_time(panel):
    """A queued forget drops a waiting edit, and an edit drops a forget."""
    db = panel.user_db
    kept = db.add_assistant_memory("general", "Old text.")
    db.stage_assistant_memory_update(kept["id"], "New text.")
    row = db.stage_assistant_memory_forget(kept["id"])
    assert (row["pending_forget"], row["pending_text"]) == (1, None)
    row = db.stage_assistant_memory_update(kept["id"], "Newer text.")
    assert (row["pending_forget"], row["pending_text"]) == (0, "Newer text.")


def test_outside_a_run_the_same_save_still_asks(panel):
    """Control: the ordinary panel conversation asks first (#1089). Here the
    student's Allow comes from a watcher thread."""
    db = panel.user_db
    conv = _run_conversation(panel)
    conv.loop_scope = None
    panel.panel._pin(conv)
    asked = threading.Event()

    def student():
        for _ in range(500):
            pending = panel.confirmations.pending()
            if pending:
                asked.set()
                panel.panel.answerBrowserConfirmation(pending[0]["id"], True)
                return
            time.sleep(0.01)
    threading.Thread(target=student, daemon=True).start()
    hop = panel.panel._memory_hop(conv)
    box = {}
    worker = threading.Thread(target=lambda: box.update(out=hop(
        "remember", {"scope": "general", "text": "Asked first."})), daemon=True)
    worker.start()
    deadline = time.monotonic() + 10
    while worker.is_alive() and time.monotonic() < deadline:
        while not panel.gui.q.empty():
            panel.gui.q.get()()
        time.sleep(0.01)
    assert asked.is_set()
    assert box["out"]["saved"] is True
    assert [m["text"] for m in db.list_assistant_memories()] == ["Asked first."]
