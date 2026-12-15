"""The assistant's Anki note, image and media tools (#1203 Wave 4).

``mcp_tools.propose_anki_notes`` through the MCP SDK's in-memory client,
against ``tests/_fake_ankiconnect.py`` only (never a real Anki). Pinned, per
the plan's *Wave 4* tests:

* every tool on every transport (owner's Q9), and the change switch refusing
  before Anki is asked (Q8);
* the words check (Q17, "Option B + C"): a field in a student message passes,
  a front and back split from one passes, a cloze over their sentence
  passes, an invented sentence is refused, an ``ask_user`` pick passes;
* an outside client's card text asks first and its suspend does not (R2-Q1);
* a run that copies text files ``words: copied`` with no check (R2-Q2), and
  a metadata-only run refuses card text before anything else (Design 6) but
  allows an image (owner, #1203 comment 16444);
* the sanitiser's removals are reported in the reply;
* intake refusals reach the tool as sentences; a file on this computer is
  refused over stdio when its folder is not trusted, and read when it is;
* read first for a note change.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json

import pytest

from database import proposal_ops
from database.user_db import UserDatabase
from mcp_tools.propose_anki_notes import NOTE_TOOLS, WORDS_REFUSAL
from tests._fake_ankiconnect import FakeAnkiConnect

pytestmark = pytest.mark.unit

TRANSPORTS = ("stdio", "panel", "in-app")
SAID = "Preload rises because more blood comes back to the heart"


@pytest.fixture
def anki():
    with FakeAnkiConnect() as fake:
        fake.add_deck('Cardiology')
        nid = fake.add_note({'Front': 'Preload', 'Back': 'rises'}, deck='Cardiology',
                            note_id=1001)
        card = fake.notes[nid]['cards'][0]
        fake.cards[2001] = dict(fake.cards.pop(card), cardId=2001)
        fake.notes[nid]['cards'] = [2001]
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


def _ctx(world, transport, *, messages=None, loop_run=None):
    from mcp_tools.context import ServedProfile, ServerContext
    db = world["db"]
    served = ServedProfile(db.user_id, db.username, db.db_path, None, 'test')
    windowed = transport != "stdio"
    return ServerContext(app_data_dir=world["tmp"], profile_resolver=lambda: served,
                         transport=transport, dev_tools=False,
                         anki=_hop if windowed else None, loop_run=loop_run,
                         student_messages=messages)


def _server(world, transport="stdio", **kw):
    from mcp_server import build_server
    return build_server(_ctx(world, transport, **kw))


async def _session(server, steps):
    from mcp import types
    from mcp.shared.memory import create_connected_server_and_client_session
    out = []
    async with create_connected_server_and_client_session(
            server, client_info=types.Implementation(name="Claude Desktop", version="1")) as c:
        for name, args in steps:
            out.append((await c.call_tool(name, args)).content)
    return out


def _calls(server, *steps):
    replies = asyncio.run(_session(server, list(steps)))
    return [json.loads([b for b in r if getattr(b, "text", None)][-1].text) for r in replies]


def _add(fields):
    return ("anki_add_notes", {"notes": [{"deck": "Cardiology", "model": "Basic",
                                          "fields": fields}]})


def _last(world):
    row = world["db"].fetchone("SELECT * FROM assistant_proposals ORDER BY id DESC LIMIT 1")
    return dict(row) if row else None


def _payload(world):
    return json.loads(_last(world)["payload_json"])


def _png() -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', (8, 6), (1, 2, 3)).save(out, format='PNG')
    return out.getvalue()


# -- registration and switches -------------------------------------------------------------

@pytest.mark.parametrize("transport", TRANSPORTS)
def test_the_note_tools_are_on_every_transport(world, transport):
    from tests.app._mcp_seed import surface_in_memory
    tools = set(asyncio.run(surface_in_memory(_server(world, transport)))["tools"])
    assert set(NOTE_TOOLS) <= tools


def test_the_note_tools_are_the_waves_list():
    assert set(NOTE_TOOLS) == {"anki_add_notes", "anki_update_note", "anki_delete_notes",
                               "anki_add_image_to_note", "anki_delete_media_file"}


@pytest.mark.parametrize("tool,args", [
    _add({"Front": "x"}),
    ("anki_update_note", {"note_id": 1001, "fields": {"Back": "x"}}),
    ("anki_delete_notes", {"note_ids": [1001]}),
    ("anki_add_image_to_note", {"note_id": 1001, "field": "Back", "svg": "<svg/>"}),
    ("anki_delete_media_file", {"filename": "a.png"}),
])
def test_the_change_switch_off_refuses_before_anki_is_asked(world, tool, args):
    world["db"].update_device_settings(assistant_anki_change_enabled=0, mcp_write_enabled=1)
    world["anki"].requests.clear()
    body = _calls(_server(world), (tool, args))[0]
    assert body["code"] == "anki_changes_off", body
    assert world["anki"].requests == []


# -- whose words (Q17, R2-Q1, R2-Q2) -------------------------------------------------------

def test_a_field_in_a_student_message_passes(world):
    body = _calls(_server(world, "panel", messages=[SAID]),
                  _add({"Front": "Preload rises",
                        "Back": "because more blood comes back to the heart"}))[0]
    assert body["status"] == "pending" and body["words"] == "checked", body
    assert not world["db"].proposal_asks_first(body["proposal_id"])


def test_a_cloze_over_the_students_sentence_passes(world):
    body = _calls(_server(world, "panel", messages=[SAID]),
                  _add({"Front": "{{c1::Preload}} rises because more blood comes back"
                                 " to the {{c2::heart}}"}))[0]
    assert body.get("words") == "checked", body


def test_an_invented_sentence_is_refused_and_nothing_is_filed(world):
    body = _calls(_server(world, "panel", messages=[SAID]),
                  _add({"Front": "Preload rises", "Back": "Frank-Starling law"}))[0]
    assert body["code"] == "not_their_words"
    assert body["error"] == WORDS_REFUSAL.format(name="Back")
    assert _last(world) is None


def test_an_ask_user_pick_counts_as_their_words(world):
    """PR #1201: an option the student picked is their words."""
    from app.assistant.conversation import Conversation
    from app.assistant.questions import check_answers, normalise_questions
    from mcp_tools.ask_user import TOOL_NAME
    questions = normalise_questions([{"question": "Which wording?", "kind": "single",
                                      "options": ["Afterload falls with vasodilation",
                                                  "Afterload rises with vasodilation"]}])
    conv = Conversation()
    conv.add_user("Make a card about afterload.")
    conv.add_assistant("", [{"id": "a1", "name": TOOL_NAME, "arguments": {}}])
    conv.add_tool_result("a1", TOOL_NAME, json.dumps({
        "answered": True, "answers": check_answers(questions, [{"choices": [0]}])}))
    body = _calls(_server(world, "panel", messages=conv.student_messages),
                  _add({"Front": "Afterload falls with vasodilation"}))[0]
    assert body.get("words") == "checked", body
    refused = _calls(_server(world, "panel", messages=conv.student_messages),
                     _add({"Front": "Afterload rises with vasodilation"}))[0]
    assert refused["code"] == "not_their_words"


def test_an_outside_clients_card_text_asks_first_and_its_suspend_does_not(world):
    server = _server(world, "in-app")
    text, _read, suspend = _calls(
        server, _add({"Front": "Anything at all"}),
        ("anki_get_cards", {"card_ids": [2001]}),
        ("anki_suspend_cards", {"card_ids": [2001]}))
    assert text["words"] == "unverified"
    assert world["db"].proposal_asks_first(text["proposal_id"])
    assert not world["db"].proposal_asks_first(suspend["proposal_id"])


def test_a_run_that_copies_text_files_it_with_no_check(world, monkeypatch):
    from mcp_tools import proposals
    monkeypatch.setattr(proposals, "page_read_refusal", lambda ctx, session: None)
    from mcp_tools.context import LoopRunScope
    db = world["db"]
    batch = db.create_assistant_batch("panel")["id"]
    scope = LoopRunScope(run_id=1, batch_id=batch, session_id=1, collect_mode="with_text")
    body = _calls(_server(world, "panel", messages=["Run it"], loop_run=scope),
                  _add({"Front": "The bank's own words"}))[0]
    assert body["words"] == "copied", body
    assert _payload(world)["words"] == "copied"


def test_a_metadata_only_run_refuses_card_text_first_and_allows_an_image(world,
                                                                        monkeypatch):
    """Design 6: card text in a metadata-only run is refused before Anki is
    asked anything. An image into an Anki note is allowed there (owner, #1203
    comment 16444: "No, allow images"); mutation check: put the image op back
    in ANKI_TEXT_OPS, or refuse it in the tool, and the image half fails."""
    from mcp_tools import proposals
    from mcp_tools.context import LoopRunScope
    monkeypatch.setattr(proposals, "page_read_refusal", lambda ctx, session: None)
    batch = world["db"].create_assistant_batch("panel")["id"]
    scope = LoopRunScope(run_id=1, batch_id=batch, session_id=1, collect_mode="metadata")
    server = _server(world, "panel", messages=["Run it"], loop_run=scope)
    world["anki"].requests.clear()
    text = _calls(server, _add({"Front": "x"}))[0]
    assert text["code"] == "metadata_only", text
    assert world["anki"].requests == []
    _read, image = _calls(server, ("anki_get_notes", {"note_ids": [1001]}),
                          ("anki_add_image_to_note", {
                              "note_id": 1001, "field": "Back",
                              "data_base64": base64.b64encode(_png()).decode()}))
    assert image["status"] == "pending", image
    assert _last(world)["op"] == "anki.add_image_to_note"


def test_loop_run_refusal_refuses_anki_card_text_and_not_an_anki_image():
    """The store's own run rule, beside the tool's."""
    from mcp_tools.context import LoopRunScope
    from mcp_tools.proposals import loop_run_refusal
    proposal_ops.register_builtin_ops()
    scope = LoopRunScope(run_id=1, batch_id=1, session_id=1, collect_mode="metadata")
    note = {"op": "anki.add_notes",
            "payload": {"notes": [{"fields": {"Front": "x"}}], "words": "checked"}}
    assert loop_run_refusal(scope, None, note)[0] == "metadata_only"
    image = {"op": "anki.add_image_to_note", "payload": {"note_id": 1, "field": "Back"}}
    assert loop_run_refusal(scope, None, image) is None
    # #1153's rule for an image on a WIMI entry is unchanged; its own tests
    # (tests/app/test_mcp_image_files.py, #1153 comment 15753) pin it.


def test_the_reply_says_what_cleaning_removed(world):
    body = _calls(_server(world, "panel", messages=[SAID]),
                  _add({"Front": "Preload rises<script>alert(1)</script>",
                        "Back": '<b onclick="x()">because more blood comes back</b>'}))[0]
    assert body["removed"] == {"script": 1, "handler": 1}, body
    stored = _payload(world)["notes"][0]["fields"]
    assert stored == {"Front": "Preload rises",
                      "Back": "<b>because more blood comes back</b>"}


def test_a_remote_image_in_a_field_is_refused(world):
    body = _calls(_server(world, "panel", messages=[SAID]),
                  _add({"Front": 'Preload rises<img src="https://x.test/p.png">'}))[0]
    assert body["code"] == "field_outside_image"


# -- read first ------------------------------------------------------------------------------

def test_a_note_change_needs_the_note_read_first(world):
    server = _server(world, "panel", messages=["rises a lot"])
    refused, _read, filed = _calls(
        server, ("anki_update_note", {"note_id": 1001, "fields": {"Back": "rises a lot"}}),
        ("anki_get_notes", {"note_ids": [1001]}),
        ("anki_update_note", {"note_id": 1001, "fields": {"Back": "rises a lot"}}))
    assert refused["code"] == "read_first"
    assert filed["status"] == "pending", filed


def test_a_note_this_conversation_added_counts_as_read(world, monkeypatch):
    """The ids an applied add answers are the conversation's own notes."""
    from mcp_tools import propose_anki_notes
    from mcp_tools.anki_access import _seen
    ctx = _ctx(world, "panel")
    propose_anki_notes._note_ids_seen(ctx, None, json.dumps(
        {"status": "applied", "result": {"notes": [555, None]}}))
    assert 555 in _seen(ctx, None)["notes"]


# -- images ----------------------------------------------------------------------------------

def test_an_image_from_the_call_is_checked_named_and_kept_for_anki(world):
    png = _png()
    server = _server(world)
    _read, body = _calls(server, ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_add_image_to_note", {
                             "note_id": 1001, "field": "Back", "alt": "A tracing",
                             "data_base64": base64.b64encode(png).decode()}))
    assert body["status"] == "pending", body
    payload = _payload(world)
    assert payload["filename"].startswith("wimi-") and payload["filename"].endswith(".png")
    assert payload["alt"] == "A tracing" and payload["file_uuid"]
    assert "data_base64" not in json.dumps(payload) and "_wimi_image" not in payload
    media = world["tmp"] / "media" / "user_1_anki_user"
    assert any(p.name.startswith(payload["file_uuid"]) for p in media.iterdir())


def test_an_intake_refusal_reaches_the_tool_as_a_sentence(world):
    _read, body = _calls(_server(world), ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_add_image_to_note", {
                             "note_id": 1001, "field": "Back",
                             "data_base64": base64.b64encode(b"not an image").decode()}))
    assert body["code"].startswith("image_") and "WIMI" in body["error"], body
    assert _last(world) is None


def test_stdio_refuses_a_file_outside_every_trusted_folder(world, tmp_path_factory):
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "ecg.png").write_bytes(_png())
    _read, body = _calls(_server(world), ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_add_image_to_note", {"note_id": 1001, "field": "Back",
                                                     "path": str(outside / "ecg.png")}))
    assert body["code"] == "not_trusted", body
    assert _last(world) is None


def test_a_file_in_a_trusted_folder_is_read_without_asking(world, tmp_path_factory):
    trusted = tmp_path_factory.mktemp("trusted")
    (trusted / "ecg.png").write_bytes(_png())
    world["db"].add_trusted_image_folder(str(trusted))
    _read, body = _calls(_server(world), ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_add_image_to_note", {"note_id": 1001, "field": "Back",
                                                     "path": str(trusted / "ecg.png")}))
    assert body["status"] == "pending" and body["asked"] is False, body
    assert _payload(world)["source"]["kind"] == "disk"


def test_the_bank_page_source_is_refused_without_a_pane(world):
    _read, body = _calls(_server(world), ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_add_image_to_note", {"note_id": 1001, "field": "Back",
                                                     "bank_ref": "i1-1"}))
    assert body["code"] == "pane_not_available"


def test_exactly_one_image_source(world):
    body = _calls(_server(world), ("anki_add_image_to_note", {
        "note_id": 1001, "field": "Back", "svg": "<svg/>", "media_id": 3}))[0]
    assert body["code"] == "bad_argument"


def test_stdio_leaves_at_most_twenty_images_waiting(world, monkeypatch):
    from mcp_tools import images
    monkeypatch.setattr(images, "_pending_adds", lambda db: images.STDIO_PENDING_CAP)
    _read, body = _calls(_server(world), ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_add_image_to_note", {
                             "note_id": 1001, "field": "Back",
                             "data_base64": base64.b64encode(_png()).decode()}))
    assert body["code"] == "too_many_waiting"


# -- deletions ask first ---------------------------------------------------------------------

def test_deleting_notes_and_a_media_file_are_filed_to_ask_first(world):
    world["anki"].media["old.png"] = b"x"
    _read, notes, media = _calls(_server(world), ("anki_get_notes", {"note_ids": [1001]}),
                                 ("anki_delete_notes", {"note_ids": [1001]}),
                                 ("anki_delete_media_file", {"filename": "old.png"}))
    assert notes["status"] == "pending" and media["status"] == "pending", (notes, media)
    assert world["db"].proposal_asks_first(notes["proposal_id"])
    assert world["db"].proposal_asks_first(media["proposal_id"])


def test_a_loop_run_refuses_a_note_delete(world, monkeypatch):
    from mcp_tools import proposals
    monkeypatch.setattr(proposals, "page_read_refusal", lambda ctx, session: None)
    from mcp_tools.context import LoopRunScope
    db = world["db"]
    batch = db.create_assistant_batch("panel")["id"]
    scope = LoopRunScope(run_id=1, batch_id=batch, session_id=1, collect_mode="with_text")
    _read, body = _calls(_server(world, "panel", messages=["x"], loop_run=scope),
                         ("anki_get_notes", {"note_ids": [1001]}),
                         ("anki_delete_notes", {"note_ids": [1001]}))
    assert body["code"] == "removal_refused", body
