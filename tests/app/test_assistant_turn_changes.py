"""#1193 Wave 10: this turn's changes, in the assistant panel.

The store's half (field by field, ``undo_assistant_turn`` all or nothing) is
``tests/database/test_turn_changes.py``. This is the panel's half, on the
REAL server through ``app.assistant.client`` and the real provider adapter
on an ``httpx.MockTransport`` (``test_assistant_panel.World``):

* the turn's set is the ``proposal_id``s its tool replies carried, one list
  per student message, read off the Conversation, so a reopened conversation
  offers the same list (no migration);
* the transcript ends each turn that changed something with a ``changes``
  row the page fills;
* each row's Undo and *Undo all of this turn* run through the panel's own
  slots, which take the ids from the open conversation, never from the page;
* after either, the image files are swept (``_release_assistant_media``) and
  the open pages are told through the main bridge's ``applied`` event;
* a refusal names the change and undoes nothing.

The markup is ``tests/test_assistant_turn_changes_markup.py`` and the drawing
the scenario ``test_assistant_lists_a_turns_changes.py``.
"""
from __future__ import annotations

import json

import pytest

from app.assistant.conversation import Conversation
from tests.app._assistant_fakes import openai_text_reply, openai_tool_reply
from tests.app.test_assistant_panel import World

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.use_local()
    db = w.user_db
    w.subjects = [db.create_subject_node(exam_context=w.profile.exam_name, name=n,
                                         level_type="System")
                  for n in ("Renal", "Pulmonary", "Neuro")]
    w.page_events = []
    w.bridge.assistantEvent.connect(lambda text: w.page_events.append(json.loads(text)))
    yield w
    w.close()


def _renames(world, *pairs, start=1):
    replies = [openai_tool_reply(f"r{start + i}", "propose_subject_rename",
                                 {"subject_id": sid, "name": name})
               for i, (sid, name) in enumerate(pairs)]
    return replies


def _names(world):
    return [world.user_db.fetchone("SELECT name FROM subject_nodes WHERE id = ?",
                                   (s.id,))["name"] for s in world.subjects]


def _slot(raw):
    reply = json.loads(raw)
    assert reply["success"], reply
    return reply["data"]


def _two_turns(world):
    a, b, c = world.subjects
    world.script.replies = [
        *_renames(world, (a.id, "Kidney"), (b.id, "Lungs")),
        openai_text_reply("Renamed two."),
    ]
    world.send("Rename Renal and Pulmonary.")
    world.script.replies = [
        *_renames(world, (c.id, "Brain"), start=3),
        openai_text_reply("Renamed one."),
    ]
    world.send("And Neuro.")
    return world.panel.jobs.conversation.turn_proposal_ids()


def test_the_turns_set_is_the_ids_its_tool_replies_carried(world):
    turns = _two_turns(world)
    assert [len(t) for t in turns] == [2, 1]
    ids = [r["id"] for r in world.proposals()]
    assert turns == [ids[:2], ids[2:]]
    finished = [e["proposal_id"] for e in world.events
                if e["kind"] == "tool_finished" and e.get("proposal_id") is not None]
    assert finished == ids, "the same ids the tool_finished events carried"


def test_get_turn_changes_lists_the_latest_turn_field_by_field(world):
    _two_turns(world)
    latest = _slot(world.panel.getTurnChanges(-1))
    assert latest["turn"] == 1 and [c["status"] for c in latest["changes"]] == ["applied"]
    [change] = latest["changes"]
    assert [(f["label"], f["before"], f["after"]) for f in change["fields"]] == [
        ("Name", "Neuro", "Brain")]
    first = _slot(world.panel.getTurnChanges(0))
    assert len(first["changes"]) == 2 and first["undoable"] == [c["id"] for c in first["changes"]]
    assert _slot(world.panel.getTurnChanges(7))["changes"] == []


def test_the_transcript_ends_each_changing_turn_with_a_changes_row(world):
    _two_turns(world)
    rows = world.panel.jobs.transcript()
    roles = [r["role"] for r in rows]
    assert roles == ["student", "assistant", "changes", "student", "assistant", "changes"]
    assert [r["turn"] for r in rows if r["role"] == "changes"] == [0, 1]


def test_a_turn_with_no_changes_has_no_row_and_no_list(world):
    world.script.replies = [openai_text_reply("Nothing to change.")]
    world.send("Hello.")
    assert [r["role"] for r in world.panel.jobs.transcript()] == ["student", "assistant"]
    assert _slot(world.panel.getTurnChanges(-1)) == {"turn": 0, "changes": [], "undoable": []}


def test_a_rows_undo_undoes_that_change_sweeps_and_redraws(world, monkeypatch):
    from app.assistant import media_release
    swept = []
    monkeypatch.setattr(media_release, "release_assistant_media_files",
                        lambda db, manager, ids: swept.append(list(ids)))
    turns = _two_turns(world)
    first, second = turns[0]
    data = _slot(world.panel.undoTurnChange(0, first))
    assert data["outcome"] == "undone" and data["message"] == "Undid 1 change."
    assert _names(world) == ["Renal", "Lungs", "Brain"]
    statuses = {c["id"]: c["status"] for c in data["changes"]}
    assert statuses == {first: "undone", second: "applied"}
    assert data["undoable"] == [second]
    assert swept == [[first]], "the image sweep runs after every undo"
    applied = [e for e in world.page_events if e["kind"] == "applied" and e.get("undone")]
    assert applied == [{"kind": "applied", "proposal_id": first, "undone": True,
                        "marks": applied[0]["marks"]}]
    assert applied[0]["marks"] and applied[0]["marks"][0]["target_kind"] == "subject"
    assert world.page_events[-1]["kind"] == "proposals_changed"


def test_undo_all_of_this_turn_undoes_its_changes_and_no_other_turns(world):
    turns = _two_turns(world)
    data = _slot(world.panel.undoWholeTurn(0))
    assert data["outcome"] == "undone" and data["message"] == "Undid 2 changes."
    assert sorted(data["undone_ids"]) == sorted(turns[0])
    assert _names(world) == ["Renal", "Pulmonary", "Brain"]
    assert data["undoable"] == []
    assert len([e for e in world.page_events if e["kind"] == "applied" and e.get("undone")]) == 2
    again = json.loads(world.panel.undoWholeTurn(0))
    assert again["success"] and again["data"]["outcome"] == "refused"
    assert "Nothing from this turn is left to undo" in again["data"]["message"]


def test_a_refusal_names_the_change_and_undoes_nothing(world):
    turns = _two_turns(world)
    world.user_db.rename_subject(world.subjects[1].id, "Respiratory")
    events_before = len(world.page_events)
    data = _slot(world.panel.undoWholeTurn(0))
    assert data["outcome"] == "refused"
    assert data["message"].startswith("Nothing from this turn was undone: ")
    assert f"proposal {turns[0][1]}" in data["message"]
    assert _names(world) == ["Kidney", "Respiratory", "Brain"]
    assert len(world.page_events) == events_before, "nothing changed, so nothing redraws"
    row = json.loads(world.panel.undoTurnChange(0, turns[0][1]))["data"]
    assert row["outcome"] == "refused" and "changed after it was made" in row["message"]


def test_the_page_cannot_undo_a_change_this_turn_did_not_make(world):
    turns = _two_turns(world)
    refused = json.loads(world.panel.undoTurnChange(0, turns[1][0]))
    assert not refused["success"] and refused["error"] == "That change is not in this turn."
    assert not json.loads(world.panel.undoWholeTurn(5))["success"]
    assert _names(world) == ["Kidney", "Lungs", "Brain"]


def test_the_turns_set_survives_a_save_and_reopen(world):
    turns = _two_turns(world)
    world.panel._deliver(json.dumps(world.turn_end()))
    saved = world.panel.jobs.conversation.stored_id
    assert saved is not None
    _slot(world.panel.clearConversation())
    assert _slot(world.panel.getTurnChanges(-1))["changes"] == []
    reopened = _slot(world.panel.openConversation(saved))
    assert [r["turn"] for r in reopened["transcript"] if r["role"] == "changes"] == [0, 1]
    assert world.panel.jobs.conversation.turn_proposal_ids() == turns
    data = _slot(world.panel.undoWholeTurn(0))
    assert data["outcome"] == "undone"
    assert _names(world) == ["Renal", "Pulmonary", "Brain"]


def test_a_continue_carries_the_same_turn_on():
    conv = Conversation()
    conv.add_user("Rename them.")
    conv.add_tool_result("a", "propose_subject_rename", json.dumps({"proposal_id": 4}))
    # A Continue adds no student message: its changes join the same turn.
    conv.add_tool_result("b", "propose_subject_rename", json.dumps({"proposal_id": 5}))
    conv.add_tool_result("c", "propose_subject_rename",
                         json.dumps({"error": "No.", "code": "x"}), is_error=True)
    conv.add_user("Thanks.")
    assert conv.turn_proposal_ids() == [[4, 5], []]
    assert Conversation.from_messages(conv.wire()).turn_proposal_ids() == [[4, 5], []]


def test_another_profile_open_refuses_and_changes_nothing(world):
    _two_turns(world)
    from pathlib import Path
    conversation = world.panel.jobs.conversation
    world.panel._pins[conversation] = (world.user_db.user_id + 99, Path("/elsewhere.db"))
    refused = json.loads(world.panel.undoWholeTurn(0))
    assert not refused["success"]
    assert _names(world) == ["Kidney", "Lungs", "Brain"]
