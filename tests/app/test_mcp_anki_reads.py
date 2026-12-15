"""The assistant reads the student's Anki (#1203 Wave 2).

Every read tool of ``mcp_tools.anki``, through the MCP SDK's in-memory
client, on each transport (owner's Q9: "Every transport, stdio included"),
against ``tests/_fake_ankiconnect.py`` only (never a real Anki). Pinned:

* the read switch (m062) refuses every read, and the switches the owner
  said are NOT the gate (``anki_integration_enabled``, ``mcp_write_enabled``)
  refuse none (Q8, "No existing switch");
* the change gate moved from ``mcp_write_enabled`` to the two Anki switches
  (owner, #1203 comment 16215: "OK until Wave 2");
* the envelope and the 40 KB cap; Anki closed; an action the add-on lacks,
  through the capability probe kept per conversation;
* an outside client's reads are lines on the activity bar, and the bar's
  Stop refuses its next read until Resume (Q10);
* the panel's rows for each read.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.outside_activity import OutsideActivity
from database.user_db import UserDatabase
from mcp_tools.anki import ANKI_READ_TOOLS, ANKI_STOPPED_MESSAGE
from mcp_tools.anki_access import (
    ANKI_CHANGES_OFF_CODE, ANKI_READ_OFF_CODE, ANKI_READ_OFF_MESSAGE,
)
from tests._fake_ankiconnect import FakeAnkiConnect

pytestmark = pytest.mark.unit

TRANSPORTS = ("stdio", "panel", "in-app")
CLIENT = "Claude Desktop"
TPL = 'tag:Bank::{{qid}}'
PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06'
       b'\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01'
       b'\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')

#: One call of each read tool, with arguments the fixture's collection answers.
CALLS = {
    "anki_status": {},
    "anki_list_decks": {},
    "anki_find_notes": {"query": "deck:Cardiology"},
    "anki_get_notes": {"note_ids": [1001]},
    "anki_find_cards": {"query": "deck:Cardiology"},
    "anki_get_cards": {"card_ids": [2001]},
    "anki_get_deck_options": {"deck": "Cardiology"},
    "anki_list_note_types": {},
    "anki_get_note_type": {"name": "Basic"},
    "anki_list_tags": {},
    "anki_card_reviews": {"card_ids": [2001]},
    "anki_review_stats": {},
    "anki_list_media": {},
    "anki_view_image": {"filename": "heart.png"},
    "anki_entry_cards": {"entry_id": 0},  # filled in by the fixture
}


class Window:
    """The window's screen driver, as far as the Anki tools use it: the
    activity bar's state for outside clients."""

    def __init__(self):
        self.outside = OutsideActivity(timeout_s=2.0)
        self.confirmations = None


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        fake.add_model('Basic', ['Front', 'Back'],
                       [['Card 1', {'Front': '{{Front}}', 'Back': '{{Back}}'}]])
        fake.add_deck('Cardiology')
        nid = fake.add_note({'Front': 'Preload <b>rises</b>', 'Back': '<img src="heart.png">'},
                            deck='Cardiology', tags=['heart'], note_id=1001,
                            queue=2, type=2, interval=12, reps=4, factor=2500)
        card = fake.notes[nid]['cards'][0]
        fake.cards[2001] = dict(fake.cards.pop(card), cardId=2001)
        fake.notes[nid]['cards'] = [2001]
        fake.note_searches['deck:Cardiology'] = [1001]
        fake.searches['deck:Cardiology'] = [2001]
        fake.reviews[2001] = [{'id': 1_700_000_000_000, 'ivl': 12, 'factor': 2500,
                               'time': 4000, 'ease': 3, 'lastIvl': 4, 'type': 1}]
        fake.media['heart.png'] = PNG
        fake.reviewed_today = 7
        yield fake


@pytest.fixture
def world(tmp_path, anki):
    db = UserDatabase(tmp_path / 'anki.db', user_id=1, username='anki_user')
    db.update_device_settings(ankiconnect_port=anki.port, assistant_anki_read_enabled=1)
    exam = db.create_exam_context(exam_name='Step X')
    bank = db.create_question_source(source_name='Bank', exam_context='Step X')
    db.anki_add_template(exam.id, bank.id, TPL)
    session = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                       total_incorrect=1, question_source_id=bank.id)
    entry = db.create_question_entry(session.id, 'A', 'B', question_id='7')
    anki.searches['tag:Bank::7'] = [2001]
    yield {"db": db, "tmp": tmp_path, "entry": entry.id, "anki": anki}
    db.close()


def _hop(work, port, timeout=None):
    """A window's Anki hop, run on the calling thread (the real one, on
    the ``wimi-anki`` worker, is Wave 1's ``test_the_window_hop_...``)."""
    from app.anki.client import AnkiConnectClient
    return work(AnkiConnectClient(port))


def _ctx(world, transport, window=None):
    from mcp_tools.context import ServedProfile, ServerContext
    db = world["db"]
    served = ServedProfile(db.user_id, db.username, db.db_path, None, 'test')
    windowed = transport != "stdio"
    return ServerContext(app_data_dir=world["tmp"], profile_resolver=lambda: served,
                         transport=transport, dev_tools=False,
                         anki=_hop if windowed else None,
                         screen=(lambda: window) if windowed and window is not None else None)


def _server(world, transport="stdio", window=None):
    from mcp_server import build_server
    return build_server(_ctx(world, transport, window))


def _args(world, name):
    args = dict(CALLS[name])
    if name == "anki_entry_cards":
        args["entry_id"] = world["entry"]
    return args


async def _session(server, steps, client=CLIENT):
    """Several calls on ONE MCP connection; each reply's content blocks."""
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session
    out = []
    async with create_connected_server_and_client_session(
            server, client_info=types.Implementation(name=client, version="1")) as c:
        for name, args in steps:
            out.append((await c.call_tool(name, args)).content)
    return out


def _calls(server, *steps, client=CLIENT):
    """The JSON of each reply's last text block, one connection."""
    replies = asyncio.run(_session(server, list(steps), client))
    return [json.loads([b for b in r if getattr(b, "text", None)][-1].text) for r in replies]


def _call(server, name, args=None, client=CLIENT):
    return _calls(server, (name, args or {}), client=client)[0]


# -- registration ----------------------------------------------------------------

@pytest.mark.parametrize("transport", TRANSPORTS)
def test_every_read_tool_is_on_every_transport(world, transport):
    from tests.app._mcp_seed import surface_in_memory
    tools = set(asyncio.run(surface_in_memory(_server(world, transport)))["tools"])
    assert set(ANKI_READ_TOOLS) <= tools
    assert len(ANKI_READ_TOOLS) == 15


def test_the_read_tools_are_the_plans_list():
    """*Design, 7*'s reads, by name; a tool added or dropped is a decision."""
    assert set(ANKI_READ_TOOLS) == {
        "anki_status", "anki_list_decks", "anki_find_notes", "anki_get_notes",
        "anki_find_cards", "anki_get_cards", "anki_get_deck_options",
        "anki_list_note_types", "anki_get_note_type", "anki_list_tags",
        "anki_card_reviews", "anki_review_stats", "anki_list_media",
        "anki_view_image", "anki_entry_cards"}


# -- the switches --------------------------------------------------------------------

@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("name", [n for n in CALLS if n != "anki_status"])
def test_the_read_switch_off_refuses_every_read_and_asks_anki_nothing(world, transport, name):
    world["db"].update_device_settings(assistant_anki_read_enabled=0,
                                       anki_integration_enabled=1, mcp_write_enabled=1,
                                       assistant_anki_change_enabled=1)
    world["anki"].requests.clear()
    body = _call(_server(world, transport, Window()), name, _args(world, name))
    assert body["code"] == ANKI_READ_OFF_CODE, body
    assert body["error"] == ANKI_READ_OFF_MESSAGE
    assert "Settings, WIMI" in body["error"]
    assert world["anki"].requests == []


def test_status_says_the_switches_without_asking_anki_when_reading_is_off(world):
    world["db"].update_device_settings(assistant_anki_read_enabled=0)
    world["anki"].requests.clear()
    body = _call(_server(world), "anki_status")
    assert body["read_enabled"] is False and body["change_enabled"] is False
    assert body["message"] == ANKI_READ_OFF_MESSAGE
    assert world["anki"].requests == []


@pytest.mark.parametrize("transport", TRANSPORTS)
def test_the_anki_panel_switch_and_the_write_switch_off_do_not_refuse_a_read(world, transport):
    """Owner's Q8, "No existing switch": neither gates an Anki read."""
    world["db"].update_device_settings(anki_integration_enabled=0, mcp_write_enabled=0)
    db = world["db"]
    assert not db.get_device_settings().anki_integration_enabled
    assert not db.is_mcp_write_enabled()
    body = _call(_server(world, transport, Window()), "anki_find_notes",
                 {"query": "deck:Cardiology"})
    assert body["total"] == 1 and body["items"][0]["note_id"] == 1001, body


# -- each read -------------------------------------------------------------------------

@pytest.mark.parametrize("transport", ("stdio", "in-app"))
def test_every_read_answers_from_anki(world, transport):
    server = _server(world, transport, Window())
    got = {name: r for name, r in zip(CALLS, _calls(
        server, *[(n, _args(world, n)) for n in CALLS]))}
    assert got["anki_status"]["anki_profile"] == "User 1"
    assert got["anki_status"]["missing_actions"] == []
    deck = [d for d in got["anki_list_decks"]["items"] if d["deck"] == "Cardiology"][0]
    assert deck["cards"] == 1 and deck["preset"] == "Default"
    note = got["anki_get_notes"]["notes"][0]
    assert [f["name"] for f in note["fields"]] == ["Front", "Back"]
    assert note["fields"][0]["html"] == "Preload <b>rises</b>"  # raw HTML, as stored
    assert got["anki_find_notes"]["items"][0]["first_field"] == "Preload rises"
    assert got["anki_find_cards"]["items"][0]["card_id"] == 2001
    assert got["anki_get_cards"]["cards"][0]["interval_days"] == 12
    assert got["anki_get_deck_options"]["options"]["new"]["delays"] == [1.0, 10.0]
    assert "Cardiology" in got["anki_get_deck_options"]["decks_using_it"]
    assert got["anki_list_note_types"]["items"][0]["fields"] == ["Front", "Back"]
    assert got["anki_get_note_type"]["templates"][0]["front"] == "{{Front}}"
    assert got["anki_list_tags"]["items"] == ["heart"]
    assert got["anki_card_reviews"]["cards"][0]["reviews"][0]["ivl"] == 12
    assert got["anki_review_stats"]["reviewed_today"] == 7
    assert got["anki_list_media"]["items"] == ["heart.png"]
    assert got["anki_view_image"]["type"] == "image/png"
    assert got["anki_entry_cards"]["source"] == "anki"  # never synced: read live
    assert got["anki_entry_cards"]["cards"][0]["card_id"] == 2001
    for name in ("anki_list_decks", "anki_find_notes", "anki_find_cards",
                 "anki_list_note_types", "anki_list_tags", "anki_list_media"):
        assert {"items", "total", "offset", "limit", "truncated", "next_offset"} <= set(
            got[name]), name


@pytest.mark.parametrize("name", [n for n in CALLS if n != "anki_view_image"])
def test_every_read_reply_is_under_the_cap(world, name):
    from tests.app._mcp_seed import call_text
    text = call_text(_server(world), name, _args(world, name))
    assert "error" not in json.loads(text), text
    assert len(text.encode("utf-8")) <= 40_000


def test_the_image_is_an_image_block(world):
    content = asyncio.run(_session(_server(world), [
        ("anki_view_image", {"filename": "heart.png"})]))[0]
    image = [b for b in content if getattr(b, "type", None) == "image"]
    assert len(image) == 1 and image[0].mimeType == "image/png"
    import base64
    assert base64.b64decode(image[0].data) == PNG


def test_a_file_that_is_not_an_image_is_not_sent_as_one(world):
    world["anki"].media["notes.txt"] = b"hello"
    assert _call(_server(world), "anki_view_image",
                 {"filename": "notes.txt"})["code"] == "not_an_image"
    assert _call(_server(world), "anki_view_image",
                 {"filename": "../etc/passwd"})["code"] == "bad_argument"


def test_the_entry_cards_come_from_wimis_copy_while_it_is_fresh(world):
    db, anki = world["db"], world["anki"]
    key = db.anki_question_key_for_entry(world["entry"])
    from app.anki.client import AnkiConnectClient
    client = AnkiConnectClient(anki.port)
    db.anki_record_refresh(key, cards=client.cards_info([2001]),
                           reviews=client.reviews_of_cards([2001]))
    db.update_preferences(anki_auto_refresh=False)
    anki.requests.clear()
    body = _call(_server(world), "anki_entry_cards", {"entry_id": world["entry"]})
    assert body["source"] == "cache" and body["cards"][0]["card_id"] == 2001
    assert body["cards"][0]["fields"][0]["text"] == "Preload rises"
    assert "findCards" not in anki.actions()


def test_a_stale_entry_with_anki_closed_answers_wimis_copy_and_says_so(world):
    world["anki"].stop()
    body = _call(_server(world), "anki_entry_cards", {"entry_id": world["entry"]})
    assert body["source"] == "cache" and "not open" in body["message"]


def test_a_live_entry_read_writes_nothing_to_wimis_copy(world):
    _call(_server(world), "anki_entry_cards", {"entry_id": world["entry"]})
    assert world["db"].anki_get_entry_cache(world["entry"])["match"] is None


# -- the 40 KB cap ---------------------------------------------------------------------

def test_long_notes_are_cut_and_the_reply_stays_under_the_cap(world):
    from tests.app._mcp_seed import call_text
    anki = world["anki"]
    ids = []
    for i in range(60):
        ids.append(anki.add_note({'Front': 'x' * 9_000, 'Back': 'y' * 9_000},
                                 deck='Cardiology', note_id=5000 + i))
    anki.note_searches['tag:big'] = ids
    server = _server(world)
    text = call_text(server, "anki_get_notes", {"note_ids": ids})
    assert len(text.encode("utf-8")) <= 40_000
    body = json.loads(text)
    assert body["notes"] and body["omitted"]["notes"] > 0
    assert body["notes"][0]["fields"][0]["full_length"] == {"html": 9_000}
    assert len(body["notes"][0]["fields"][0]["html"]) == 2_000
    listed = call_text(server, "anki_find_notes", {"query": "tag:big", "limit": 100})
    assert len(listed.encode("utf-8")) <= 40_000


def test_one_long_field_is_read_whole_in_parts(world):
    anki = world["anki"]
    long = "".join(f"<p>{i:05d}</p>" for i in range(9_000))  # 108,000 characters
    anki.add_note({'Front': long, 'Back': ''}, deck='Cardiology', note_id=7000)
    server = _server(world)
    parts, offset = [], 0
    while True:
        body = _call(server, "anki_get_notes",
                     {"note_ids": [7000], "field": "Front", "offset": offset})
        parts.append(body["html"])
        if not body["cut"]:
            break
        offset = body["next_offset"]
    assert "".join(parts) == long and len(parts) >= 3


# -- Anki closed, an old add-on, the probe ----------------------------------------------

@pytest.mark.parametrize("name", list(CALLS))
def test_anki_closed_answers_anki_closed(world, name):
    if name == "anki_entry_cards":
        pytest.skip("answers WIMI's copy instead; tested above")
    world["anki"].stop()
    body = _call(_server(world), name, _args(world, name))
    assert body["code"] == "anki_closed", body


def test_an_action_the_add_on_lacks_is_named(world):
    world["anki"].missing_actions = {"getDeckStats"}
    body = _call(_server(world), "anki_list_decks")
    assert body["code"] == "anki_action_missing" and "getDeckStats" in body["error"]
    status = _call(_server(world), "anki_status")
    assert "getDeckStats" in status["missing_actions"]


def test_the_probe_is_asked_once_per_conversation_and_again_after_anki_closes(world):
    anki = world["anki"]
    server = _server(world)
    anki.requests.clear()
    _calls(server, ("anki_list_tags", {}), ("anki_list_media", {}))
    assert anki.actions().count("version") == 1
    anki.requests.clear()
    _calls(server, ("anki_list_tags", {}))  # a new connection is a new conversation
    assert anki.actions().count("version") == 1
    # Anki closing drops the kept answer, so the next call asks again.
    anki.stop()
    first, = _calls(server, ("anki_list_tags", {}))
    assert first["code"] == "anki_closed"
    from tests._fake_ankiconnect import FakeAnkiConnect
    with FakeAnkiConnect() as again:
        world["db"].update_device_settings(ankiconnect_port=again.port)
        _calls(server, ("anki_list_tags", {}))
        assert again.actions().count("version") == 1


def test_an_add_on_that_cannot_list_its_actions_refuses_nothing_as_missing(world):
    anki = world["anki"]
    anki.missing_actions = {"apiReflect"}
    body = _call(_server(world), "anki_list_tags")
    assert body["items"] == ["heart"]


# -- outside clients: the activity bar (Q10) --------------------------------------------

def test_each_outside_read_is_a_line_on_the_bar_and_the_pane_is_shown(world):
    window = Window()
    events = []
    window.outside.listener = events.append
    _calls(_server(world, "in-app", window), ("anki_find_notes", {"query": "deck:Cardiology"}),
           ("anki_get_cards", {"card_ids": [2001]}))
    assert window.outside.lines() == [
        {"client": CLIENT, "text": "Anki: Find notes “deck:Cardiology”: 1 note"},
        {"client": CLIENT, "text": "Anki: Read cards 1 card: 1 card read"},
    ]
    assert {"kind": "outside_acting", "client": CLIENT} in events
    # An Anki read is not the question bank page: a later memory save on this
    # connection does not ask because of it.
    assert window.outside._touched == set()


def test_the_panel_records_nothing_on_the_bar(world):
    window = Window()
    _call(_server(world, "panel", window), "anki_list_tags")
    assert window.outside.lines() == []


def test_stop_on_the_bar_refuses_the_clients_next_anki_read_until_resume(world):
    window = Window()
    server = _server(world, "in-app", window)
    window.outside.stop(CLIENT)
    world["anki"].requests.clear()
    body = _call(server, "anki_list_tags")
    assert body["code"] == "stopped" and body["error"] == ANKI_STOPPED_MESSAGE
    assert world["anki"].requests == []
    assert _call(server, "anki_list_tags", client="Other app")["items"] == ["heart"]
    window.outside.resume(CLIENT)
    assert _call(server, "anki_list_tags")["items"] == ["heart"]


# -- the change gate moved to the Anki switches (#1203 comment 16215) -------------------

@pytest.fixture
def remote_ops():
    from tests._anki_remote_test_ops import (
        register_remote_test_ops, unregister_remote_test_ops,
    )
    register_remote_test_ops()
    yield
    unregister_remote_test_ops()


def _propose(world):
    from mcp_tools.anki_access import propose_remote
    return json.loads(propose_remote(_ctx(world, "stdio"), "test.anki_suspend",
                                     {"card_ids": [2001]}))


def test_the_write_switch_off_no_longer_refuses_an_anki_change(world, remote_ops):
    world["db"].update_device_settings(mcp_write_enabled=0, assistant_anki_read_enabled=1,
                                       assistant_anki_change_enabled=1)
    reply = _propose(world)
    assert reply["status"] == "pending", reply  # stdio: filed, waiting in WIMI


def test_the_write_switch_on_does_not_allow_an_anki_change(world, remote_ops):
    world["db"].update_device_settings(mcp_write_enabled=1, assistant_anki_change_enabled=0)
    world["anki"].requests.clear()
    reply = _propose(world)
    assert reply["code"] == ANKI_CHANGES_OFF_CODE
    assert "does not cover Anki" in reply["error"]
    assert world["anki"].requests == [], "refused before Anki is asked"
    assert world["db"].count_pending_proposals() == 0


def test_an_anki_change_needs_the_read_switch_too(world, remote_ops):
    world["db"].update_device_settings(assistant_anki_read_enabled=0,
                                       assistant_anki_change_enabled=1, mcp_write_enabled=1)
    assert _propose(world)["code"] == ANKI_CHANGES_OFF_CODE
    assert world["db"].count_pending_proposals() == 0


def test_propose_itself_gates_a_remote_op_on_the_anki_switches(world, remote_ops):
    """The gate is in ``propose()`` as well, so no tool can file an Anki
    change around ``propose_remote``'s own check."""
    from mcp_tools.proposals import propose
    db = world["db"]
    db.update_device_settings(mcp_write_enabled=1, assistant_anki_change_enabled=0)
    payload = {"card_ids": [2001], "observed": {"2001": False}, "anki_profile": "User 1"}
    assert json.loads(propose(_ctx(world, "stdio"), "test.anki_suspend", payload))[
        "code"] == ANKI_CHANGES_OFF_CODE
    db.update_device_settings(mcp_write_enabled=0, assistant_anki_change_enabled=1)
    assert json.loads(propose(_ctx(world, "stdio"), "test.anki_suspend", payload))[
        "status"] == "pending"
    # A WIMI change is still the write switch's, and only its.
    from mcp_tools.proposals import WRITES_OFF_MESSAGE
    reply = json.loads(propose(_ctx(world, "stdio"), "settings.update_preferences",
                               {"changes": {"theme_name": "nord"}}))
    assert reply["error"] == WRITES_OFF_MESSAGE


# -- the panel's rows ---------------------------------------------------------------------

def test_each_read_is_a_row_in_the_panel(world):
    from app.assistant.actions import ACTION_TOOLS, finished_action, running_action
    assert set(ANKI_READ_TOOLS) <= set(ACTION_TOOLS)
    reply = json.dumps(_call(_server(world), "anki_find_cards",
                             {"query": "deck:Cardiology"}))
    row = finished_action("anki_find_cards", {"query": "deck:Cardiology"}, reply,
                          False)["action"]
    assert (row["verb"], row["target"], row["result"], row["state"], row["kind"]) == (
        "Find cards", "“deck:Cardiology”", "1 card", "done", "read")
    running = running_action("anki_find_cards", {"query": "deck:Cardiology"})["action"]
    assert running["state"] == "running" and "Anki" in running["playful"]
    off = finished_action("anki_list_tags", {}, json.dumps(
        {"error": "x", "code": "anki_read_off"}), False)["action"]
    assert off["state"] == "error" and off["result"] == "refused: reading Anki is off"


def test_a_saved_conversation_draws_the_read_as_its_row(world):
    from app.assistant.conversation import Conversation
    conv = Conversation()
    conv.add_user("Which notes are in Cardiology?")
    args = {"query": "deck:Cardiology"}
    conv.add_assistant("", [{"id": "c1", "name": "anki_find_notes", "arguments": args}])
    conv.add_tool_result("c1", "anki_find_notes",
                         json.dumps(_call(_server(world), "anki_find_notes", args)), False)
    rows = [m for m in conv.transcript() if m["role"] == "action"]
    assert rows and rows[0]["text"] == "Find notes “deck:Cardiology” 1 note"


def test_the_instructions_and_the_panel_say_how_anki_works():
    """INSTRUCTIONS (every transport, and the panel's prompt): the anki_
    tools, their own switch, and that over stdio a change waits in WIMI."""
    from app.assistant.client import PANEL_SYSTEM_NOTE
    from mcp_server import INSTRUCTIONS
    assert "anki_ tools" in INSTRUCTIONS and "anki_status" in INSTRUCTIONS
    assert "not the one for changing WIMI" in INSTRUCTIONS
    assert "with --mcp-server an Anki change waits for the student in WIMI" in INSTRUCTIONS
    assert "reading or changing Anki" in PANEL_SYSTEM_NOTE


# -- the add-on's version (#1203 comments 16704 and 16706) ------------------------------

def test_status_never_presents_the_api_version_as_the_add_ons_release(world):
    """Machine B: the reply's ``ankiconnect_version: 6`` was read by the
    model as AnkiConnect's release, and a student on 26.12.7.0 was told it
    was too old. The add-on reports no release; 6 is its API version."""
    body = _call(_server(world), "anki_status")
    assert "ankiconnect_version" not in body
    assert not [k for k in body if "version" in k and "api" not in k], body
    assert body["ankiconnect_api_version"] == 6
    assert "not its release number" in body["note"]
    assert "Never tell the student their AnkiConnect is too old" in body["note"]


def test_status_says_whether_the_add_on_can_reschedule(world):
    body = _call(_server(world), "anki_status")
    assert body["api_v1"] is True and body["can_reschedule_cards"] is True
    assert "rescheduling" not in body
    world["anki"].v1 = False
    body = _call(_server(world), "anki_status")
    assert body["api_v1"] is False and body["can_reschedule_cards"] is False
    assert "26.10.11" in body["rescheduling"]
    assert "Check for Updates" in body["rescheduling"]
    assert "Everything else works" in body["rescheduling"]


def test_status_with_api_v1_but_no_preset_update_cannot_reschedule(world):
    world["anki"].missing_actions = {"deckPresets.update"}
    body = _call(_server(world), "anki_status")
    assert body["api_v1"] is True and body["can_reschedule_cards"] is False


def test_an_older_add_on_still_reads(world):
    """The minimum is for rescheduling only: nothing else is refused."""
    world["anki"].v1 = False
    body = _call(_server(world), "anki_find_notes", {"query": "deck:Cardiology"})
    assert body["total"] == 1, body


def test_the_needs_update_sentence_matches_the_database_constants():
    from database.proposal_ops_anki_options import (
        ANKICONNECT_MINIMUM, ANKICONNECT_UPDATE_HOW)
    from mcp_tools.anki import RESCHEDULE_NEEDS_UPDATE
    assert ANKICONNECT_MINIMUM in RESCHEDULE_NEEDS_UPDATE
    assert ANKICONNECT_UPDATE_HOW in RESCHEDULE_NEEDS_UPDATE
