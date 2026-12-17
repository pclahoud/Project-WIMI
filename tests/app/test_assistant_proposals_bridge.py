"""#984 Wave 1: the proposal bridge slots and the change notifier.

The notifier polls ``PRAGMA data_version`` on the GUI's connection. SQLite
moves that number only when ANOTHER connection commits, so an MCP client's
proposal (filed on the server's own connection) produces exactly one
``assistantEvent`` and the GUI's own writes produce none. ``poll()`` is
called directly: the 2-second QTimer is only what calls it in the app.
"""
from __future__ import annotations

import json

import pytest

from app.assistant_notifier import AssistantNotifier
from app.bridge import DatabaseBridge
from database import UserDatabase
from database.proposal_test_ops import register_test_ops, unregister_test_ops

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def test_ops():
    register_test_ops()
    yield
    unregister_test_ops()


@pytest.fixture
def gui(tmp_path):
    db = UserDatabase(tmp_path / "g.db", 1, "gus")
    yield db
    db.close()


@pytest.fixture
def outside(gui):
    """A second connection to the same file, as the MCP server holds."""
    db = UserDatabase(gui.db_path, 1, "gus", proposal_writer=True)
    yield db
    db.close()


@pytest.fixture
def bridge(gui):
    return DatabaseBridge(master_db=None, user_db=gui)


def _events(bridge):
    seen = []
    bridge.assistantEvent.connect(lambda payload: seen.append(json.loads(payload)))
    return seen


def _file(db, name="UWorld", batch=None):
    if batch is None:
        batch = db.create_assistant_batch()["id"]
    return db.record_proposal(batch, db.prepare_proposal(
        "test.create_source", {"name": name})), batch


def test_an_outside_insert_produces_exactly_one_event(bridge, gui, outside):
    seen = _events(bridge)
    notifier = AssistantNotifier(bridge)
    assert notifier.poll() is False, "the first poll takes the baseline"
    _file(outside)
    assert notifier.poll() is True
    assert notifier.poll() is False
    assert seen == [{"kind": "proposals_changed", "pending": 1}]


def test_the_guis_own_insert_produces_none(bridge, gui):
    seen = _events(bridge)
    notifier = AssistantNotifier(bridge)
    notifier.poll()
    _file(gui)
    assert notifier.poll() is False
    assert seen == []


def test_an_outside_commit_to_another_table_produces_none(bridge, gui, tmp_path):
    seen = _events(bridge)
    notifier = AssistantNotifier(bridge)
    notifier.poll()
    other = UserDatabase(gui.db_path, 1, "gus")
    try:
        other.create_question_source("Amboss")
    finally:
        other.close()
    assert notifier.poll() is False
    assert seen == []


def test_a_profile_switch_takes_a_new_baseline(bridge, gui, outside, tmp_path):
    seen = _events(bridge)
    notifier = AssistantNotifier(bridge)
    notifier.poll()
    other = UserDatabase(tmp_path / "h.db", 2, "hal")
    try:
        _file(other)
        bridge.set_user_database(other)
        assert notifier.poll() is False
        bridge.set_user_database(None)
        assert notifier.poll() is False
    finally:
        other.close()
    assert seen == []


def test_the_notifier_polls_every_two_seconds_on_the_main_thread():
    assert AssistantNotifier.INTERVAL_MS == 2000


def test_the_main_window_starts_the_notifier():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "src/app/main_window.py").read_text(encoding="utf-8")
    assert "AssistantNotifier(self.db_bridge" in source
    assert "self.assistant_notifier.start()" in source


# -- Slots ----------------------------------------------------------------------

def _data(reply):
    reply = json.loads(reply)
    assert reply["success"], reply
    return reply.get("data")


def test_the_slots_accept_reject_and_undo(bridge, gui, outside):
    first, batch = _file(outside, "UWorld")
    second, _ = _file(outside, "Amboss", batch)
    listed = _data(bridge.getAssistantProposals())
    assert listed["pending"] == 2
    card = listed["batches"][0]["proposals"][0]
    assert card["sentence"] == "Add a question bank called UWorld."
    assert [f["key"] for f in card["fields"] if f["editable"]] == ["name", "url"]
    assert _data(bridge.getPendingProposalCount()) == {"pending": 2, "batches": 1}

    _data(bridge.acceptProposals(json.dumps(
        {"ids": [first], "edits": {str(first): {"name": "UWorld Step 1"}}})))
    assert gui.fetchone("SELECT COUNT(*) AS n FROM question_sources"
                        " WHERE source_name = 'UWorld Step 1'")["n"] == 1
    _data(bridge.rejectProposal(json.dumps({"id": second, "note": "have it"})))
    undone = _data(bridge.undoAssistantBatch(batch))
    assert undone["message"] == "Undid 1 change."


def test_a_refusal_is_success_false_with_the_sentence(bridge, outside):
    first, batch = _file(outside)
    _data(bridge.rejectProposal(json.dumps({"id": first})))
    reply = json.loads(bridge.acceptProposals(json.dumps({"ids": [first]})))
    assert reply["success"] is False
    assert "already rejected" in reply["error"]
    reply = json.loads(bridge.undoAssistantBatch(batch))
    assert reply["success"] is False and "nothing to undo" in reply["error"]


def test_the_slots_answer_without_a_profile():
    bridge = DatabaseBridge(master_db=None, user_db=None)
    for reply in (bridge.getAssistantProposals(), bridge.getPendingProposalCount(),
                  bridge.acceptRestOfBatch(1), bridge.undoAssistantBatch(1)):
        assert json.loads(reply) == {"success": False, "error": "No profile is open."}


def test_accept_the_rest_through_the_bridge(bridge, outside):
    first, batch = _file(outside, "UWorld")
    _file(outside, "Amboss", batch)
    result = _data(bridge.acceptRestOfBatch(batch))
    assert len(result["applied"]) == 2 and result["stale"] == []


def test_a_newly_loaded_profile_takes_its_baseline_at_once(bridge, gui, outside):
    """The baseline is taken on userDatabaseLoaded, not at the next tick, so
    a proposal filed straight after the profile opens is still announced."""
    seen = _events(bridge)
    notifier = AssistantNotifier(bridge)
    bridge.userDatabaseLoaded.emit(1)
    _file(outside)
    assert notifier.poll() is True
    assert seen == [{"kind": "proposals_changed", "pending": 1}]


@pytest.mark.parametrize("slot", ["undoAssistantProposal", "undoAssistantBatch"])
def test_an_undo_from_the_review_list_tells_the_pages(bridge, gui, outside, slot):
    """#1275: an Undo on the Assistant changes page, or in its dialog over
    another page, sends the event an applied change sends, with the marks
    the change had, so the page under the dialog redraws (#1193 Wave 11).
    Before, only the panel's turn card told the pages."""
    first, batch = _file(outside, "UWorld")
    _data(bridge.acceptProposals(json.dumps({"ids": [first]})))
    source_id = gui.fetchone("SELECT id FROM question_sources"
                             " WHERE source_name = 'UWorld'")["id"]
    seen = _events(bridge)
    target = first if slot == "undoAssistantProposal" else batch
    _data(getattr(bridge, slot)(target))
    assert seen == [
        {"kind": "applied", "proposal_id": first, "undone": True,
         "marks": [{"target_kind": "question_source", "target_id": source_id,
                    "field": None}]},
        {"kind": "proposals_changed", "pending": 0},
    ]


def test_a_refused_undo_tells_no_page(bridge, outside):
    first, batch = _file(outside)
    seen = _events(bridge)
    reply = json.loads(bridge.undoAssistantProposal(first))
    assert reply["success"] is False
    assert seen == []


def _source_id(gui, name):
    return gui.fetchone("SELECT id FROM question_sources WHERE source_name = ?",
                        (name,))["id"]


def test_an_accept_from_the_review_list_tells_the_pages(bridge, gui, outside):
    """#1290: an Accept on the Assistant changes page, or in its dialog over
    another page, sends the event a change made at once sends, with the
    marks it left, so the page under the dialog redraws (#1193 Wave 11).
    What waits there (a stdio leftover, a removal nobody waits on any more)
    has no tool left to announce it."""
    first, _ = _file(outside, "UWorld")
    seen = _events(bridge)
    _data(bridge.acceptProposals(json.dumps({"ids": [first]})))
    assert seen == [
        {"kind": "applied", "proposal_id": first,
         "marks": [{"target_kind": "question_source",
                    "target_id": _source_id(gui, "UWorld"), "field": None}]},
        {"kind": "proposals_changed", "pending": 0},
    ]


def test_accepting_the_rest_of_a_batch_tells_the_pages(bridge, gui, outside):
    first, batch = _file(outside, "UWorld")
    second, _ = _file(outside, "Amboss", batch)
    seen = _events(bridge)
    _data(bridge.acceptRestOfBatch(batch))
    assert [e["kind"] for e in seen] == ["applied", "applied", "proposals_changed"]
    assert {e["proposal_id"] for e in seen[:2]} == {first, second}
    assert seen[-1] == {"kind": "proposals_changed", "pending": 0}


def test_a_refused_accept_tells_no_page(bridge, outside):
    first, _ = _file(outside)
    _data(bridge.rejectProposal(json.dumps({"id": first})))
    seen = _events(bridge)
    reply = json.loads(bridge.acceptProposals(json.dumps({"ids": [first]})))
    assert reply["success"] is False
    assert seen == []
