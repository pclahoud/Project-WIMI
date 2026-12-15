"""The assistant's Anki change tools (#1203 Wave 3).

``mcp_tools.propose_anki`` through the MCP SDK's in-memory client, against
``tests/_fake_ankiconnect.py`` only (never a real Anki). Pinned:

* every change tool on every transport (owner's Q9), ``anki_show_in_anki``
  only where there is a window (Q15), and nothing sends ``sync``;
* the change switch refuses before Anki is asked, and the write switch is
  not the gate (Q8), for the verdict op too;
* read first: a card, note or deck the conversation has not read, or a
  search it has not run, is refused;
* a change named by a search is resolved to ids first;
* the activity bar's Stop refuses an outside client's next Anki CHANGE until
  Resume (#1203 comment 16258), and each change is a line on the bar (Q10);
* a rename on an AnkiConnect without API v1 says it is too old (*Design, 10*);
* a loop run refuses a deck delete and a change over 50 cards, and allows a
  suspend (Q11, "All but removals");
* over stdio a change is filed pending (Q9; the ops file accepts it).
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.outside_activity import OutsideActivity
from database import proposal_ops
from database.user_db import UserDatabase
from mcp_tools.anki_access import ANKI_STOPPED_MESSAGE
from mcp_tools.propose_anki import ANKI_CHANGE_TOOLS, RENAME_TOO_OLD_MESSAGE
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
        fake.add_deck('Cardiology')
        nid = fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                            note_id=1001, queue=2, type=2)
        card = fake.notes[nid]['cards'][0]
        fake.cards[2001] = dict(fake.cards.pop(card), cardId=2001)
        fake.notes[nid]['cards'] = [2001]
        fake.searches['deck:Cardiology'] = [2001]
        fake.note_searches['deck:Cardiology'] = [1001]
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


READ_CARD = ("anki_get_cards", {"card_ids": [2001]})


# -- registration ---------------------------------------------------------------------

@pytest.mark.parametrize("transport", TRANSPORTS)
def test_the_change_tools_are_on_every_transport_and_show_only_with_a_window(world, transport):
    from tests.app._mcp_seed import surface_in_memory
    tools = set(asyncio.run(surface_in_memory(_server(world, transport, Window())))["tools"])
    changes = set(ANKI_CHANGE_TOOLS) - {"anki_show_in_anki"}
    assert changes <= tools
    assert ("anki_show_in_anki" in tools) is (transport != "stdio")


def test_the_change_tools_are_the_waves_list():
    assert set(ANKI_CHANGE_TOOLS) == {
        "anki_suspend_cards", "anki_unsuspend_cards", "anki_move_cards", "anki_tag_notes",
        "anki_create_deck", "anki_rename_deck", "anki_delete_deck", "anki_set_card_verdict",
        "anki_show_in_anki"}


# -- the switches -----------------------------------------------------------------------

@pytest.mark.parametrize("tool,args", [
    ("anki_suspend_cards", {"card_ids": [2001]}),
    ("anki_unsuspend_cards", {"card_ids": [2001]}),
    ("anki_move_cards", {"card_ids": [2001], "deck": "X"}),
    ("anki_tag_notes", {"note_ids": [1001], "add": ["x"]}),
    ("anki_create_deck", {"deck": "X"}),
    ("anki_rename_deck", {"deck": "Cardiology", "new_name": "X"}),
    ("anki_delete_deck", {"deck": "Cardiology"}),
    ("anki_set_card_verdict", {"entry_id": 1, "card_id": 2001, "verdict": "confirmed"}),
])
def test_the_change_switch_off_refuses_before_anki_is_asked(world, tool, args):
    world["db"].update_device_settings(assistant_anki_change_enabled=0, mcp_write_enabled=1)
    world["anki"].requests.clear()
    body = _calls(_server(world), (tool, args))[0]
    assert body["code"] == "anki_changes_off", body
    assert world["anki"].requests == []
    assert world["db"].count_pending_proposals() == 0


def test_the_write_switch_off_does_not_refuse_an_anki_change(world):
    world["db"].update_device_settings(mcp_write_enabled=0)
    body = _calls(_server(world), READ_CARD, ("anki_suspend_cards", {"card_ids": [2001]}))[1]
    assert body["status"] == "pending", body


def test_the_verdict_is_gated_by_the_anki_switch_not_the_write_switch(world):
    """Owner's Q14 makes the verdict a WIMI change, filed by an Anki tool,
    and Q8 says the write switch gates no Anki tool."""
    from mcp_tools.proposals import propose
    db = world["db"]
    db.update_device_settings(mcp_write_enabled=1, assistant_anki_change_enabled=0)
    body = json.loads(propose(_ctx(world, "stdio"), "anki.set_card_verdict",
                              {"entry_id": 1, "card_id": 2001, "verdict": "confirmed"}))
    assert body["code"] == "anki_changes_off"


# -- read first --------------------------------------------------------------------------

def test_a_card_not_read_in_this_conversation_is_refused(world):
    world["anki"].requests.clear()
    body = _calls(_server(world), ("anki_suspend_cards", {"card_ids": [2001]}))[0]
    assert body["code"] == "read_first" and "2001" in body["error"]
    assert world["db"].count_pending_proposals() == 0
    assert not [r for r in world["anki"].requests if r.get("action") == "cardsInfo"]


def test_a_card_read_first_is_filed(world):
    body = _calls(_server(world), READ_CARD, ("anki_suspend_cards", {"card_ids": [2001]}))[1]
    assert body["status"] == "pending", body
    assert "WIMI is not open" in body["next"]   # stdio: it waits in WIMI


def test_a_read_in_another_conversation_does_not_count(world):
    server = _server(world)
    _calls(server, READ_CARD)
    body = _calls(server, ("anki_suspend_cards", {"card_ids": [2001]}))[0]
    assert body["code"] == "read_first"


def test_a_note_and_a_deck_must_be_read_first_too(world):
    server = _server(world)
    tag, rename = _calls(server, ("anki_tag_notes", {"note_ids": [1001], "add": ["x"]}),
                         ("anki_rename_deck", {"deck": "Cardiology", "new_name": "Heart"}))
    assert tag["code"] == "read_first" and rename["code"] == "read_first"
    tag, rename = _calls(server, ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_list_decks", {}),
                         ("anki_tag_notes", {"note_ids": [1001], "add": ["x"]}),
                         ("anki_rename_deck", {"deck": "Cardiology", "new_name": "Heart"}))[2:]
    assert tag["status"] == "pending", tag
    assert rename["status"] == "pending", rename


def test_a_search_must_have_been_run_and_is_resolved_to_its_cards(world):
    server = _server(world)
    body = _calls(server, ("anki_suspend_cards", {"query": "deck:Cardiology"}))[0]
    assert body["code"] == "read_first" and "anki_find_cards" in body["error"]
    body = _calls(server, ("anki_find_cards", {"query": "deck:Cardiology"}),
                  ("anki_suspend_cards", {"query": "deck:Cardiology"}))[1]
    assert body["status"] == "pending", body
    row = world["db"].fetchone("SELECT payload_json FROM assistant_proposals")
    assert json.loads(row["payload_json"])["card_ids"] == [2001]


def test_a_search_that_finds_nothing_files_nothing(world):
    world["anki"].searches["deck:Empty"] = []
    body = _calls(_server(world), ("anki_find_cards", {"query": "deck:Empty"}),
                  ("anki_suspend_cards", {"query": "deck:Empty"}))[1]
    assert body["code"] == "nothing_found"
    assert world["db"].count_pending_proposals() == 0


def test_a_new_deck_needs_nothing_read(world):
    body = _calls(_server(world), ("anki_create_deck", {"deck": "Renal"}))[0]
    assert body["status"] == "pending", body


# -- API v1 ------------------------------------------------------------------------------------

def test_a_rename_without_api_v1_says_anki_connect_is_too_old(world):
    world["anki"].v1 = False
    body = _calls(_server(world), ("anki_list_decks", {}),
                  ("anki_rename_deck", {"deck": "Cardiology", "new_name": "Heart"}))[1]
    assert body["code"] == "anki_too_old" and body["error"] == RENAME_TOO_OLD_MESSAGE
    assert world["db"].count_pending_proposals() == 0


# -- outside clients: the activity bar (Q10, #1203 comment 16258) ---------------------------

def test_stop_on_the_bar_refuses_the_clients_next_anki_change_until_resume(world):
    """After Stop on the bar the outside client's Anki CHANGE is refused,
    nothing is read or filed, and another client is not stopped; after
    Resume the same change is filed. Mutation check: drop the
    ``stopped_refusal`` call in ``_change`` and the second call files it."""
    window = Window()
    server = _server(world, "in-app", window)
    change = ("anki_suspend_cards", {"card_ids": [2001]})
    asked_before = len(world["anki"].requests)

    async def run():
        from mcp import types
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(
                server, client_info=types.Implementation(name=CLIENT, version="1")) as c:
            await c.call_tool(*READ_CARD)
            window.outside.stop(CLIENT)
            count = len(world["anki"].requests)
            stopped = json.loads((await c.call_tool(*change)).content[-1].text)
            asked = len(world["anki"].requests) - count
            window.outside.resume(CLIENT)
            resumed = json.loads((await c.call_tool(*change)).content[-1].text)
            return stopped, asked, resumed
    stopped, asked, resumed = asyncio.run(run())
    assert len(world["anki"].requests) > asked_before
    assert stopped["code"] == "stopped" and stopped["error"] == ANKI_STOPPED_MESSAGE
    assert asked == 0, "Anki was asked after Stop"
    assert resumed.get("proposal_id") is not None, resumed
    assert world["db"].count_pending_proposals() == 1


def test_stop_on_the_bar_refuses_the_verdict_too(world):
    window = Window()
    window.outside.stop(CLIENT)
    body = _calls(_server(world, "in-app", window),
                  ("anki_set_card_verdict", {"entry_id": 1, "card_id": 2001,
                                             "verdict": "confirmed"}))[0]
    assert body["code"] == "stopped"


def test_an_outside_change_is_a_line_on_the_bar(world):
    window = Window()
    _calls(_server(world, "in-app", window), READ_CARD,
           ("anki_suspend_cards", {"card_ids": [2001]}))
    lines = [line["text"] for line in window.outside.lines()]
    assert lines[-1] == ("Anki: Suspend cards 1 card: waits in WIMI's Assistant "
                         "changes page")


def test_the_panel_records_no_change_on_the_bar(world):
    window = Window()
    _calls(_server(world, "panel", window), READ_CARD,
           ("anki_suspend_cards", {"card_ids": [2001]}))
    assert window.outside.lines() == []


# -- loop runs (Q11, "All but removals") -------------------------------------------------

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


def test_a_loop_run_refuses_a_deck_delete_and_allows_a_suspend(world):
    from mcp_tools.anki_access import propose_remote
    ctx = _run_ctx(world)
    refused = json.loads(propose_remote(ctx, "anki.delete_deck", {"deck": "Cardiology"}))
    assert refused["code"] == "removal_refused"
    assert "no Anki change that asks the student first" in refused["error"]
    allowed = json.loads(propose_remote(ctx, "anki.suspend_cards", {"card_ids": [2001]}))
    assert allowed["status"] == "pending", allowed


def test_a_loop_run_refuses_a_change_over_fifty_cards(world):
    from mcp_tools.anki_access import propose_remote
    anki = world["anki"]
    ids = [900_000 + i for i in range(51)]
    for cid in ids:
        anki.add_card(cid, note_id=1001, queue=2)
    reply = json.loads(propose_remote(_run_ctx(world), "anki.suspend_cards",
                                      {"card_ids": ids}))
    assert reply["code"] == "removal_refused"


# -- showing a note in Anki (Q15) -----------------------------------------------------------

def test_show_in_anki_opens_the_editor_or_the_browser(world):
    window = Window()
    editor, browser = _calls(_server(world, "panel", window),
                             ("anki_show_in_anki", {"note_id": 1001}),
                             ("anki_show_in_anki", {"query": "deck:Cardiology"}))
    assert editor == {"shown": "editor", "note_id": 1001}
    assert browser["shown"] == "browser" and browser["cards_shown"] == 1
    actions = [r.get("action") for r in world["anki"].requests]
    assert "guiEditNote" in actions and "guiBrowse" in actions and "sync" not in actions


def test_show_in_anki_needs_the_read_switch(world):
    world["db"].update_device_settings(assistant_anki_read_enabled=0)
    body = _calls(_server(world, "panel", Window()), ("anki_show_in_anki", {"card_id": 2001}))[0]
    assert body["code"] == "anki_read_off"


def test_show_in_anki_is_a_row_in_the_panel():
    from app.assistant.actions import ACTION_TOOLS, finished_action
    assert "anki_show_in_anki" in ACTION_TOOLS
    row = finished_action("anki_show_in_anki", {"note_id": 1001},
                          json.dumps({"shown": "editor", "note_id": 1001}), False)["action"]
    assert (row["verb"], row["target"], row["result"]) == (
        "Show in Anki", "note 1001", "opened in Anki's editor")


def test_the_change_tools_are_not_rows_so_the_change_line_draws():
    """A change is drawn by the panel's change line ("Made a change ...
    you can undo it"), which a row would replace."""
    from app.assistant.actions import ACTION_TOOLS
    assert not (set(ANKI_CHANGE_TOOLS) - {"anki_show_in_anki"}) & set(ACTION_TOOLS)
