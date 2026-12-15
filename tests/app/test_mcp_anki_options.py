"""The assistant's Anki tools for deck options, scheduling and note types
(#1203 Wave 5).

``mcp_tools.propose_anki_options`` through the MCP SDK's in-memory client,
against ``tests/_fake_ankiconnect.py`` only (never a real Anki). Pinned:

* every tool on every transport (owner's Q9);
* the change switch refuses before Anki is asked (Q8);
* read first: a deck's options read whole with anki_get_deck_options (a deck
  list does not count), a note type with anki_get_note_type, cards with a
  card read;
* rescheduling every card files the operation that cannot be undone (Q3),
  through API v1, refused on an add-on without it or with FSRS off
  (#1203 comment 16652);
* a note type is created undoably with API v1 and asking first without it,
  and deleting one without API v1 says AnkiConnect is too old (*Design, 10*);
* a loop run refuses every scheduling change and a shared preset, and allows
  an option change on a deck's own preset (Q11, "All but removals");
* an outside client's change is a line on the activity bar (Q10).
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.outside_activity import OutsideActivity
from database import proposal_ops
from database.proposal_ops_anki_options import note_type_search
from database.user_db import UserDatabase
from mcp_tools.propose_anki_options import ANKI_OPTION_TOOLS, DELETE_TYPE_TOO_OLD_MESSAGE
from tests._fake_ankiconnect import FakeAnkiConnect

pytestmark = pytest.mark.unit

TRANSPORTS = ("stdio", "panel", "in-app")
CLIENT = "Claude Desktop"


class Window:
    def __init__(self):
        self.outside = OutsideActivity(timeout_s=2.0)
        self.confirmations = None


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        shared = fake.add_preset('Shared')
        fake.add_deck('Cardiology', preset_id=shared)
        fake.add_deck('Renal', preset_id=shared)
        fake.add_deck('Solo', preset_id=fake.add_preset('Own'))
        nid = fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                            note_id=1001, queue=2, type=2)
        card = fake.notes[nid]['cards'][0]
        fake.cards[2001] = dict(fake.cards.pop(card), cardId=2001)
        fake.notes[nid]['cards'] = [2001]
        fake.searches['deck:Cardiology'] = [2001]
        fake.note_searches[note_type_search('Basic')] = [1001]
        yield fake


@pytest.fixture
def world(tmp_path, anki):
    proposal_ops.register_builtin_ops()
    db = UserDatabase(tmp_path / 'anki.db', user_id=1, username='anki_user')
    db.update_device_settings(ankiconnect_port=anki.port, assistant_anki_read_enabled=1,
                              assistant_anki_change_enabled=1)
    yield {"db": db, "tmp": tmp_path, "anki": anki}
    db.close()


def _hop(work, port, timeout=None):
    from app.anki.client import AnkiConnectClient
    return work(AnkiConnectClient(port))


def _ctx(world, transport, window=None, loop_run=None):
    from mcp_tools.context import ServedProfile, ServerContext
    db = world["db"]
    served = ServedProfile(db.user_id, db.username, db.db_path, None, 'test')
    windowed = transport != "stdio"
    return ServerContext(app_data_dir=world["tmp"], profile_resolver=lambda: served,
                         transport=transport, dev_tools=False,
                         anki=_hop if windowed else None, loop_run=loop_run,
                         screen=(lambda: window) if windowed and window is not None else None)


def _server(world, transport="stdio", window=None):
    from mcp_server import build_server
    return build_server(_ctx(world, transport, window))


async def _session(server, steps, client=CLIENT):
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session
    out = []
    async with create_connected_server_and_client_session(
            server, client_info=types.Implementation(name=client, version="1")) as c:
        for name, args in steps:
            out.append((await c.call_tool(name, args)).content)
    return out


def _calls(server, *steps, client=CLIENT):
    replies = asyncio.run(_session(server, list(steps), client))
    return [json.loads([b for b in r if getattr(b, "text", None)][-1].text) for r in replies]


def _ops(world):
    return [r["op"] for r in world["db"].fetchall(
        "SELECT op FROM assistant_proposals ORDER BY id")]


READ_OPTIONS = ("anki_get_deck_options", {"deck": "Solo"})
READ_CARD = ("anki_get_cards", {"card_ids": [2001]})
READ_TYPE = ("anki_get_note_type", {"name": "Basic"})

CALLS = [
    ("anki_set_deck_options", {"deck": "Solo", "options": {"new.perDay": 30}}),
    ("anki_forget_cards", {"card_ids": [2001]}),
    ("anki_set_due", {"card_ids": [2001], "days": "3"}),
    ("anki_relearn_cards", {"card_ids": [2001]}),
    ("anki_set_ease", {"card_ids": [2001], "ease": 2100}),
    ("anki_edit_note_type", {"note_type": "Basic", "edit": "set_styling", "css": "x"}),
    ("anki_create_note_type", {"note_type": "Vocab", "fields": ["Word"],
                               "templates": [{"name": "R", "front": "{{Word}}",
                                              "back": "{{Word}}"}]}),
    ("anki_remove_note_type_part", {"note_type": "Basic", "part": "field", "name": "Back"}),
    ("anki_delete_note_type", {"note_type": "Basic"}),
]


# -- registration ---------------------------------------------------------------------

@pytest.mark.parametrize("transport", TRANSPORTS)
def test_the_tools_are_on_every_transport(world, transport):
    from tests.app._mcp_seed import surface_in_memory
    tools = set(asyncio.run(surface_in_memory(_server(world, transport, Window())))["tools"])
    assert set(ANKI_OPTION_TOOLS) <= tools


def test_the_tools_are_the_waves_list():
    assert set(ANKI_OPTION_TOOLS) == {name for name, _ in CALLS}


# -- the switch (Q8) --------------------------------------------------------------------

@pytest.mark.parametrize("tool,args", CALLS, ids=[c[0] for c in CALLS])
def test_the_change_switch_off_refuses_before_anki_is_asked(world, tool, args):
    world["db"].update_device_settings(assistant_anki_change_enabled=0, mcp_write_enabled=1)
    world["anki"].requests.clear()
    body = _calls(_server(world), (tool, args))[0]
    assert body["code"] == "anki_changes_off", body
    assert world["anki"].requests == []
    assert world["db"].count_pending_proposals() == 0


# -- read first ----------------------------------------------------------------------------

def test_a_deck_list_is_not_a_read_of_the_decks_options(world):
    server = _server(world)
    body = _calls(server, ("anki_list_decks", {}), CALLS[0])[1]
    assert body["code"] == "read_first" and "anki_get_deck_options" in body["error"]
    assert world["db"].count_pending_proposals() == 0
    body = _calls(server, READ_OPTIONS, CALLS[0])[1]
    assert body["status"] == "pending", body
    assert _ops(world) == ["anki.set_deck_options"]


def test_reading_a_shared_preset_counts_for_every_deck_using_it(world):
    body = _calls(_server(world), ("anki_get_deck_options", {"deck": "Cardiology"}),
                  ("anki_set_deck_options", {"deck": "Renal",
                                             "options": {"new": {"perDay": 5}}}))[1]
    assert body["status"] == "pending", body


def test_a_note_type_must_be_read_whole_first(world):
    server = _server(world)
    edit = CALLS[5]
    body = _calls(server, ("anki_list_note_types", {}), edit)[1]
    assert body["code"] == "read_first" and "anki_get_note_type" in body["error"]
    body = _calls(server, READ_TYPE, edit)[1]
    assert body["status"] == "pending", body


@pytest.mark.parametrize("tool,args", CALLS[1:5], ids=[c[0] for c in CALLS[1:5]])
def test_a_scheduling_change_needs_its_cards_read(world, tool, args):
    server = _server(world)
    assert _calls(server, (tool, args))[0]["code"] == "read_first"
    body = _calls(server, READ_CARD, (tool, args))[1]
    assert body["status"] == "pending", body


def test_a_search_is_resolved_to_its_cards(world):
    body = _calls(_server(world), ("anki_find_cards", {"query": "deck:Cardiology"}),
                  ("anki_forget_cards", {"query": "deck:Cardiology"}))[1]
    assert body["status"] == "pending", body
    row = world["db"].fetchone("SELECT payload_json FROM assistant_proposals")
    assert json.loads(row["payload_json"])["card_ids"] == [2001]


# -- which operation a tool files -------------------------------------------------------------

def test_reschedule_files_the_change_that_cannot_be_undone(world):
    body = _calls(_server(world), READ_OPTIONS,
                  ("anki_set_deck_options", {"deck": "Solo", "reschedule": True,
                                             "options": {"desiredRetention": 0.85}}))[1]
    assert body["status"] == "pending", body
    assert _ops(world) == ["anki.set_deck_options_rescheduling"]


def test_rescheduling_on_a_legacy_add_on_says_it_is_too_old(world):
    from database.proposal_ops_anki_options import RESCHEDULE_TOO_OLD_MESSAGE
    world["anki"].v1 = False
    body = _calls(_server(world), READ_OPTIONS,
                  ("anki_set_deck_options", {"deck": "Solo", "reschedule": True,
                                             "options": {"desiredRetention": 0.85}}))[1]
    assert body["code"] == "anki_too_old"
    assert RESCHEDULE_TOO_OLD_MESSAGE in body["error"]
    assert world["db"].count_pending_proposals() == 0


def test_rescheduling_with_fsrs_off_is_refused(world):
    from database.proposal_ops_anki_options import FSRS_OFF_MESSAGE
    world["anki"].fsrs = False
    body = _calls(_server(world), READ_OPTIONS,
                  ("anki_set_deck_options", {"deck": "Solo", "reschedule": True,
                                             "options": {"desiredRetention": 0.85}}))[1]
    assert body["code"] == "proposal_refused"
    assert FSRS_OFF_MESSAGE in body["error"]
    assert world["db"].count_pending_proposals() == 0


def test_the_old_reschedule_key_is_refused_before_anki_is_changed(world):
    body = _calls(_server(world), READ_OPTIONS,
                  ("anki_set_deck_options", {"deck": "Solo",
                                             "options": {"reschedule": True}}))[1]
    assert body["code"] == "bad_argument"
    assert "reschedule=true" in body["error"]
    assert world["db"].count_pending_proposals() == 0


def test_the_deck_options_read_shows_the_api_v1_settings(world):
    body = _calls(_server(world), READ_OPTIONS)[0]
    assert body["fsrs"] is True
    assert body["settings_v1"]["desiredRetention"] == 0.9
    world["anki"].v1 = False
    body = _calls(_server(world), READ_OPTIONS)[0]
    assert "settings_v1" not in body and "26.10.11" in body["rescheduling"]


@pytest.mark.parametrize("v1,op", [(True, "anki.create_note_type"),
                                   (False, "anki.create_note_type_without_undo")])
def test_a_note_type_is_created_undoably_only_with_api_v1(world, v1, op):
    world["anki"].v1 = v1
    body = _calls(_server(world), CALLS[6])[0]
    assert body["status"] == "pending", body
    assert _ops(world) == [op]


def test_deleting_a_note_type_without_api_v1_says_anki_connect_is_too_old(world):
    world["anki"].v1 = False
    body = _calls(_server(world), READ_TYPE, CALLS[8])[1]
    assert body["code"] == "anki_too_old" and body["error"] == DELETE_TYPE_TOO_OLD_MESSAGE
    assert world["db"].count_pending_proposals() == 0


def test_an_unknown_edit_is_refused_before_anki_is_asked(world):
    world["anki"].requests.clear()
    body = _calls(_server(world), ("anki_edit_note_type",
                                   {"note_type": "Basic", "edit": "delete_everything"}))[0]
    assert body["code"] == "bad_argument"
    assert world["anki"].requests == []


# -- loop runs (Q11, "All but removals") ---------------------------------------------------------

def _run_ctx(world):
    from mcp_tools.context import LoopRunScope
    from mcp_tools.proposals import note_page_read
    db = world["db"]
    exam = db.create_exam_context(exam_name='Step X')
    session = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                       total_incorrect=1)
    batch = db.create_assistant_batch('panel')
    ctx = _ctx(world, "stdio", loop_run=LoopRunScope(run_id=1, batch_id=batch['id'],
                                                      session_id=session.id))
    note_page_read(ctx, None)
    return ctx


@pytest.mark.parametrize("op,extra", [
    ("anki.forget_cards", {}), ("anki.set_due_date", {"days": "2"}),
    ("anki.relearn_cards", {}), ("anki.set_ease_factors", {"ease": 2100})])
def test_a_loop_run_refuses_every_scheduling_change(world, op, extra):
    from mcp_tools.anki_access import propose_remote
    reply = json.loads(propose_remote(_run_ctx(world), op, {"card_ids": [2001], **extra}))
    assert reply["code"] == "removal_refused", reply


def test_a_loop_run_refuses_a_shared_preset_and_allows_a_decks_own(world):
    from mcp_tools.anki_access import propose_remote
    ctx = _run_ctx(world)
    shared = json.loads(propose_remote(ctx, "anki.set_deck_options", {
        "deck": "Cardiology", "changes": {"new.perDay": 30}}))
    assert shared["code"] == "removal_refused"
    own = json.loads(propose_remote(ctx, "anki.set_deck_options", {
        "deck": "Solo", "changes": {"new.perDay": 30}}))
    assert own["status"] == "pending", own


# -- outside clients (Q10) ----------------------------------------------------------------------

def test_an_outside_change_is_a_line_on_the_bar(world):
    window = Window()
    _calls(_server(world, "in-app", window), READ_OPTIONS, CALLS[0])
    lines = [line["text"] for line in window.outside.lines()]
    assert lines[-1].startswith("Anki: Change deck options “Solo”: ")


def test_stop_on_the_bar_refuses_an_option_change(world):
    window = Window()
    window.outside.stop(CLIENT)
    world["anki"].requests.clear()
    body = _calls(_server(world, "in-app", window), CALLS[1])[0]
    assert body["code"] == "stopped"
    assert world["anki"].requests == []


# -- the add-on's version (#1203 comments 16704 and 16706) ----------------------------------

def test_with_fsrs_off_the_options_read_does_not_blame_the_add_on(world):
    """Machine B, check 2: FSRS off on AnkiConnect 26.12.7.0, and the model
    told the student their add-on was too old. The read says the add-on can
    reschedule, and that only FSRS is missing."""
    world["anki"].fsrs = False
    body = _calls(_server(world), READ_OPTIONS)[0]
    assert body["can_reschedule_cards"] is True
    assert "FSRS is off" in body["rescheduling"]
    assert "do not tell the student to update AnkiConnect" in body["rescheduling"]
    assert "26.10.11" not in body["rescheduling"]


@pytest.mark.parametrize("missing", ["deckPresets.update", "operations.get"])
def test_an_add_on_lacking_a_rescheduling_method_is_read_as_unable(world, missing):
    world["anki"].missing_actions = {missing}
    body = _calls(_server(world), READ_OPTIONS)[0]
    assert body["can_reschedule_cards"] is False
    assert "26.10.11" in body["rescheduling"] and "Check for Updates" in body["rescheduling"]


def test_the_too_old_refusal_says_how_to_update():
    from database.proposal_ops_anki_options import (
        ANKICONNECT_MINIMUM, ANKICONNECT_UPDATE_HOW, RESCHEDULE_TOO_OLD_MESSAGE)
    assert ANKICONNECT_MINIMUM in RESCHEDULE_TOO_OLD_MESSAGE
    assert ANKICONNECT_UPDATE_HOW in RESCHEDULE_TOO_OLD_MESSAGE
    assert "Tools, Add-ons" in ANKICONNECT_UPDATE_HOW
    assert "Check for Updates" in ANKICONNECT_UPDATE_HOW


def test_the_tool_says_to_blame_the_add_on_only_when_the_refusal_does(world):
    tools = {t.name: t for t in asyncio.run(_server(world).list_tools())}
    text = tools["anki_set_deck_options"].description
    assert "too old only when the refusal says so" in text
    assert "API version, not its release" in text


def test_the_card_row_shows_a_float_rounded():
    """Machine B, check 1: Anki stores retention as a 32-bit float, and the
    row read ``0.8999999761581421 → 0.8``."""
    proposal_ops.register_builtin_ops()
    op = proposal_ops.get("anki.set_deck_options_rescheduling")
    payload = {"deck": "Solo", "changes": {"desiredRetention": 0.8,
                                           "fsrsParameters6": [0.21200001239776611, 1.5]},
               "observed": {"preset_name": "Own", "decks_using_it": ["Solo"],
                            "values": {"desiredRetention": 0.8999999761581421,
                                       "fsrsParameters6": [0.4072, 1.1829]}}}
    rows = {f["label"]: f["value"] for f in op.describe(None, payload)["fields"]
            if f["key"].startswith("option:")}
    assert rows["desiredRetention"] == "0.9 → 0.8"
    assert rows["fsrsParameters6"] == "[0.4072, 1.1829] → [0.212, 1.5]"
