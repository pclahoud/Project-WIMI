"""#1031 decision 5: the assistant reads captions and PROPOSES caption
changes, through the MCP SDK's in-memory client.

* ``get_entry_detail`` lists each image's caption (null when it has none).
* ``search_entries`` and ``list_entries``' ``search_query`` find caption
  text, on entries the image is actively attached to.
* ``propose_image_caption`` files a ``media.set_caption`` proposal and
  writes nothing else; the caption changes only when the student accepts it
  in WIMI, and the write switch still governs it.
"""
from __future__ import annotations

import pytest

from database import MasterDatabase, UserDatabase, proposal_ops
from mcp_server import build_server
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import call, file_state, seed_profile

pytestmark = pytest.mark.unit


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "cleo")
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username,
                       device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True)
        first, second = profile.entry_ids[0], profile.entry_ids[1]
        media = gui.add_entry_media(first, "uuid-c", original_filename="ecg.png")
        gui.attach_existing_media_to_entry(media.id, second)
        gui.update_media_caption(media.id, "Hyperacute T waves")
    finally:
        gui.close()
    return {"data": data, "profile": profile, "device_id": device_id,
            "media": media.id, "entries": [first, second]}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _server(folder):
    return build_server(stdio_context(folder["data"], dev_tools=True))


def test_the_entry_detail_lists_each_images_caption(folder):
    reply = call(_server(folder), "get_entry_detail", {"entry_id": folder["entries"][0]})
    assert [(m["id"], m["caption"]) for m in reply["entry"]["media"]] == [
        (folder["media"], "Hyperacute T waves")]


def test_searching_finds_the_caption(folder):
    server = _server(folder)
    found = call(server, "search_entries", {"query": "hyperacute"})
    assert sorted(e["id"] for e in found["items"]) == sorted(folder["entries"])
    listed = call(server, "list_entries", {"search_query": "Hyperacute"})
    assert sorted(e["id"] for e in listed["items"]) == sorted(folder["entries"])


def test_a_caption_proposal_writes_nothing_until_the_student_accepts_it(folder):
    before = None
    gui = _gui(folder)
    try:
        before = gui.get_entry_media(folder["media"]).caption
    finally:
        gui.close()
    filed = call(_server(folder), "propose_image_caption",
                 {"media_id": folder["media"], "caption": "Wellens pattern",
                  "rationale": "Matches the reflection."})
    assert filed["status"] == "pending", filed
    gui = _gui(folder)
    try:
        assert gui.get_entry_media(folder["media"]).caption == before
        assert gui.count_pending_proposals() == 1
        row = gui.fetchone("SELECT op, target_kind FROM assistant_proposals")
        assert (row["op"], row["target_kind"]) == ("media.set_caption", "media")
        gui.apply_proposals([filed["proposal_id"]])
        assert gui.get_entry_media(folder["media"]).caption == "Wellens pattern"
        gui.undo_assistant_batch(filed["batch_id"])
        assert gui.get_entry_media(folder["media"]).caption == before
    finally:
        gui.close()


def test_with_the_switch_off_nothing_is_filed(folder):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=False)
    finally:
        gui.close()
    before = file_state(folder["profile"].db_path)
    reply = call(_server(folder), "propose_image_caption",
                 {"media_id": folder["media"], "caption": "x"})
    assert reply["code"] == "writes_off"
    assert file_state(folder["profile"].db_path) == before


def test_a_refusal_comes_back_as_a_sentence(folder):
    reply = call(_server(folder), "propose_image_caption",
                 {"media_id": 987654, "caption": "x"})
    assert reply["code"] == "proposal_refused"
    assert "There is no image 987654" in reply["error"]


def test_the_operation_is_a_student_facing_one(folder):
    _server(folder)
    assert not proposal_ops.get("media.set_caption").test_only
