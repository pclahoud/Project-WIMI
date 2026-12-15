"""#1153 Wave 3: images an app sends, and images WIMI already has, through
the MCP SDK's in-memory client (``docs/planning/ASSISTANT_IMAGES_PLAN.md``,
sections 3 and 4).

* ``add_image_to_entry`` checks the switch and the entry before it reads a
  byte, so a refused call writes no file;
* over stdio (no window) the change waits, its file in the profile's media
  folder, and a rejected one's file is removed by the sweep;
* with a window (a stand-in for the GUI-thread hops) the image is added at
  once, the reply carries no bytes and stays under the 40 KB cap, and a
  change that goes stale has its file removed;
* an SVG's scripts are taken out and the reply says how many;
* stdio may leave at most twenty image changes waiting;
* ``propose_image_attach`` and ``list_images``;
* the panel's conversation keeps one line in place of the base64.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import uuid
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools._paging import MAX_REPLY_BYTES
from mcp_tools.context import ServedProfile, ServerContext, stdio_context

from tests.app._mcp_seed import call, call_text, seed_profile

pytestmark = pytest.mark.unit

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20" '
       'onload="alert(1)"><script>alert(2)</script>'
       '<rect width="40" height="20" fill="red"/></svg>')


def png_bytes(width=48, height=36) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 40, 40)).save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "ines")
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username,
                       device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True)
    finally:
        gui.close()
    return {"data": data, "profile": profile, "device_id": device_id,
            "media_dir": data / "media" / f"user_{profile.user_id}_{profile.username}"}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _manager(folder):
    from app.media_manager import MediaManager
    p = folder["profile"]
    return MediaManager(base_path=folder["data"], user_id=p.user_id, username=p.username)


def _files(folder):
    d = folder["media_dir"]
    return sorted(f.name for f in d.iterdir()) if d.exists() else []


def _originals(folder):
    return [n for n in _files(folder) if "_thumb" not in n]


def _stdio(folder):
    return build_server(stdio_context(folder["data"], dev_tools=False))


def _windowed(folder, *, before_apply=None, log=None):
    """A server with stand-ins for the window's two GUI-thread hops: the
    change applied through ``apply_direct`` on a GUI connection, the file
    saved by a ``MediaManager``, as the real hops do on WIMI's GUI thread."""
    from app.assistant.media_release import media_op
    from database.proposal_ops_media import media_dir_for, set_media_dir_resolver
    p = folder["profile"]
    served = ServedProfile(p.user_id, p.username, p.db_path, folder["device_id"],
                           "open_in_wimi")

    def apply(proposal_id, _who):
        db = _gui(folder)
        try:
            if before_apply is not None:
                before_apply(db)
            return db.apply_direct(proposal_id)
        finally:
            db.close()

    def media(action, args):
        if log is not None:
            log.append(action)
        db = _gui(folder)
        try:
            return media_op(db, _manager(folder), action, args)
        finally:
            db.close()

    server = build_server(ServerContext(
        app_data_dir=folder["data"], profile_resolver=lambda: served,
        transport="in-app", dev_tools=False, apply=apply, media=media))
    set_media_dir_resolver(media_dir_for(folder["data"]))
    return server


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# -- nothing is written for a refused call ---------------------------------------

def test_with_writes_off_no_file_is_written(folder):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=False)
    finally:
        gui.close()
    log = []
    reply = call(_windowed(folder, log=log), "add_image_to_entry",
                 {"entry_id": folder["profile"].entry_ids[0], "data_base64": _b64(png_bytes())})
    assert reply["code"] == "writes_off", reply
    assert log == [], "the switch is read before anything is saved"
    assert _files(folder) == []


@pytest.mark.parametrize("windowed", [False, True])
def test_an_unknown_entry_writes_no_file(folder, windowed):
    log = []
    server = _windowed(folder, log=log) if windowed else _stdio(folder)
    reply = call(server, "add_image_to_entry",
                 {"entry_id": 987654, "data_base64": _b64(png_bytes())})
    assert reply["code"] == "proposal_refused", reply
    assert "There is no entry 987654" in reply["error"]
    assert log == [], "the entry is checked before anything is saved"
    assert _files(folder) == []


def test_bytes_that_are_not_an_image_write_no_file(folder):
    reply = call(_stdio(folder), "add_image_to_entry",
                 {"entry_id": folder["profile"].entry_ids[0],
                  "data_base64": _b64(b"<html><body>not a picture</body></html>")})
    assert reply["code"].startswith("image_"), reply
    assert _files(folder) == []


def test_exactly_one_kind_of_bytes_is_taken(folder):
    entry = folder["profile"].entry_ids[0]
    both = call(_stdio(folder), "add_image_to_entry",
                {"entry_id": entry, "data_base64": _b64(png_bytes()), "svg": SVG})
    neither = call(_stdio(folder), "add_image_to_entry", {"entry_id": entry})
    assert both["code"] == neither["code"] == "bad_argument"
    assert _files(folder) == []


def test_a_call_refused_after_the_save_leaves_no_file(folder):
    """A caption over the limit is refused by media.add's own validation,
    after the file was saved: the file is discarded, not left behind."""
    log = []
    reply = call(_windowed(folder, log=log), "add_image_to_entry",
                 {"entry_id": folder["profile"].entry_ids[0],
                  "data_base64": _b64(png_bytes()), "caption": "x" * 5000})
    assert reply["code"] == "proposal_refused", reply
    assert log == ["save", "discard"]
    assert _files(folder) == []


def test_discard_never_deletes_a_file_a_row_or_a_waiting_change_names(folder):
    """The hop's ``discard`` is for a file nothing was recorded for; asked
    about one an image row or a pending media.add names, it keeps it."""
    from app.assistant.media_release import media_op
    data = png_bytes()
    manager = _manager(folder)
    used = manager.save_media_from_bytes(0, data, "used.png", mime_type="image/png")
    waiting = manager.save_media_from_bytes(0, data, "waiting.png", mime_type="image/png")
    loose = manager.save_media_from_bytes(0, data, "loose.png", mime_type="image/png")
    gui = _gui(folder)
    try:
        gui.add_entry_media(folder["profile"].entry_ids[0], used.file_uuid,
                            original_filename="used.png")
        gui.create_proposal("media.add", {
            "entry_id": folder["profile"].entry_ids[0], "file_uuid": waiting.file_uuid,
            "original_filename": "waiting.png", "mime_type": "image/png",
            "file_size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "source": {"kind": "client"}})
        gui.conn.commit()
        for kept in (used, waiting):
            assert media_op(gui, manager, "discard", {"file_uuid": kept.file_uuid}) == {
                "ok": True, "deleted": []}
        assert media_op(gui, manager, "discard", {"file_uuid": loose.file_uuid}) == {
            "ok": True, "deleted": [loose.file_uuid]}
    finally:
        gui.close()
    assert sorted(_originals(folder)) == sorted(
        [used.file_uuid + ".png", waiting.file_uuid + ".png"])


# -- stdio: pending, with the file in the media folder ---------------------------

def test_stdio_leaves_it_pending_and_a_rejection_removes_the_file(folder):
    from app.assistant.media_release import release_assistant_media_files
    data = png_bytes()
    reply = call(_stdio(folder), "add_image_to_entry",
                 {"entry_id": folder["profile"].entry_ids[0], "data_base64": _b64(data),
                  "filename": "ecg.png"})
    assert reply["status"] == "pending", reply
    assert reply["image"] == {"mime_type": "image/png", "width": 48, "height": 36,
                              "bytes": len(data), "removed": {}}
    [name] = _originals(folder)
    assert (folder["media_dir"] / name).read_bytes() == data
    gui = _gui(folder)
    try:
        row = gui.fetchone("SELECT op, status, payload_json FROM assistant_proposals")
        payload = json.loads(row["payload_json"])
        assert (row["op"], row["status"]) == ("media.add", "pending")
        assert payload["sha256"] == hashlib.sha256(data).hexdigest()
        assert payload["source"]["kind"] == "client"
        assert name == payload["file_uuid"] + ".png"
        # A pending change keeps its file through a sweep.
        assert release_assistant_media_files(gui, _manager(folder)) == []
        assert _originals(folder) == [name]
        gui.reject_proposal(reply["proposal_id"])
        release_assistant_media_files(gui, _manager(folder), [reply["proposal_id"]])
    finally:
        gui.close()
    assert _files(folder) == []


def test_stdio_may_leave_twenty_waiting_and_no_more(folder):
    from mcp_tools.images import STDIO_PENDING_CAP
    data = png_bytes()
    gui = _gui(folder)
    try:
        for _ in range(STDIO_PENDING_CAP):
            gui.create_proposal("media.add", {
                "entry_id": folder["profile"].entry_ids[0], "file_uuid": str(uuid.uuid4()),
                "original_filename": "x.png", "mime_type": "image/png",
                "file_size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "source": {"kind": "client"}})
        gui.conn.commit()
    finally:
        gui.close()
    reply = call(_stdio(folder), "add_image_to_entry",
                 {"entry_id": folder["profile"].entry_ids[0], "data_base64": _b64(data)})
    assert reply["code"] == "too_many_waiting", reply
    assert str(STDIO_PENDING_CAP) in reply["error"]
    assert _files(folder) == []


# -- with a window: added at once ------------------------------------------------

def test_with_a_window_it_is_added_at_once_and_the_reply_carries_no_bytes(folder):
    data = png_bytes()
    entry = folder["profile"].entry_ids[0]
    text = call_text(_windowed(folder), "add_image_to_entry",
                     {"entry_id": entry, "data_base64": _b64(data), "caption": "ST elevation"})
    reply = json.loads(text)
    assert reply["status"] == "applied", reply
    assert len(text.encode("utf-8")) <= MAX_REPLY_BYTES
    assert _b64(data)[:40] not in text
    gui = _gui(folder)
    try:
        media = gui.get_entry_media_list(entry)
        assert [(m.caption, m.mime_type) for m in media] == [("ST elevation", "image/png")]
        kinds = {(m["target_kind"], m["field"]) for m in reply["marks"]}
        assert ("entry", "media") in kinds and ("entry_media", None) in kinds
    finally:
        gui.close()
    assert media[0].file_uuid + ".png" in _originals(folder)


def test_a_change_that_goes_stale_has_its_file_removed(folder):
    """The entry is deleted between the change being recorded and WIMI
    making it, so it goes stale; the file it saved goes too."""
    entry = folder["profile"].entry_ids[0]
    log = []
    reply = call(_windowed(folder, log=log,
                           before_apply=lambda db: db.delete_question_entry(entry)),
                 "add_image_to_entry", {"entry_id": entry, "data_base64": _b64(png_bytes())})
    assert reply["status"] == "stale", reply
    assert log == ["save", "release"]
    assert _files(folder) == []


def test_an_svg_is_sanitised_and_the_reply_counts_what_went(folder):
    entry = folder["profile"].entry_ids[0]
    reply = call(_windowed(folder), "add_image_to_entry", {"entry_id": entry, "svg": SVG})
    assert reply["status"] == "applied", reply
    assert reply["image"]["mime_type"] == "image/svg+xml"
    assert sum(reply["image"]["removed"].values()) >= 2, reply["image"]
    [name] = _originals(folder)
    stored = (folder["media_dir"] / name).read_text(encoding="utf-8")
    assert name.endswith(".svg")
    assert "script" not in stored and "onload" not in stored and "<rect" in stored


def test_an_image_on_an_entry_this_conversation_adds_depends_on_it(folder):
    """entry_proposal_id: the image goes in the entry's batch and its row
    depends on the entry's, so undoing the entry undoes the image first."""
    gui = _gui(folder)
    try:
        made = gui.create_proposal("entry.create", {
            "review_session_id": folder["profile"].session_id,
            "user_answer": "A", "correct_answer": "B"})
        gui.conn.commit()
    finally:
        gui.close()
    reply = call(_stdio(folder), "add_image_to_entry",
                 {"entry_proposal_id": made["proposal_id"], "data_base64": _b64(png_bytes())})
    assert reply["status"] == "pending", reply
    gui = _gui(folder)
    try:
        row = gui.fetchone("SELECT batch_id, depends_on_proposal_id FROM assistant_proposals"
                           " WHERE id = ?", (reply["proposal_id"],))
        entry_row = gui.fetchone("SELECT batch_id FROM assistant_proposals WHERE id = ?",
                                 (made["proposal_id"],))
        assert row["depends_on_proposal_id"] == made["proposal_id"]
        assert row["batch_id"] == entry_row["batch_id"]
    finally:
        gui.close()


# -- an image WIMI already has ---------------------------------------------------

def _existing_image(folder):
    gui = _gui(folder)
    try:
        first = folder["profile"].entry_ids[0]
        media = gui.add_entry_media(first, str(uuid.uuid4()), original_filename="murmur.png")
        gui.update_media_caption(media.id, "Holosystolic murmur")
        return media.id
    finally:
        gui.close()


def test_attach_puts_an_existing_image_on_another_entry(folder):
    media_id = _existing_image(folder)
    second = folder["profile"].entry_ids[1]
    reply = call(_windowed(folder), "propose_image_attach",
                 {"media_id": media_id, "entry_id": second})
    assert reply["status"] == "applied", reply
    gui = _gui(folder)
    try:
        assert [m.id for m in gui.get_entry_media_list(second)] == [media_id]
        gui.undo_assistant_proposal(reply["proposal_id"])
        assert gui.get_entry_media_list(second) == []
        assert gui.count_media_entries(media_id) == 1
    finally:
        gui.close()


def test_attach_over_stdio_waits(folder):
    media_id = _existing_image(folder)
    reply = call(_stdio(folder), "propose_image_attach",
                 {"media_id": media_id, "entry_id": folder["profile"].entry_ids[2]})
    assert reply["status"] == "pending", reply


def test_list_images_reads_metadata_only(folder):
    media_id = _existing_image(folder)
    server = _stdio(folder)
    listed = call(server, "list_images", {})
    assert listed["total"] == 1
    [item] = listed["items"]
    assert (item["id"], item["name"], item["caption"], item["entry_count"]) == (
        media_id, "murmur.png", "Holosystolic murmur", 1)
    assert call(server, "list_images", {"query": "holosystolic"})["total"] == 1
    assert call(server, "list_images", {"query": "nothing like it"})["total"] == 0


def test_list_images_by_subject(folder):
    media_id = _existing_image(folder)
    gui = _gui(folder)
    try:
        subject = gui.fetchone("SELECT id FROM subject_nodes LIMIT 1")["id"]
        gui.update_entry_media(media_id, linked_subject_ids=[subject])
    finally:
        gui.close()
    server = _stdio(folder)
    assert [i["id"] for i in call(server, "list_images", {"subject_id": subject})["items"]] == [media_id]
    assert call(server, "list_images", {"subject_id": subject, "query": "zzz"})["total"] == 0


# -- registration ----------------------------------------------------------------

def test_the_real_in_app_server_carries_the_media_hop(tmp_path, monkeypatch):
    import mcp_server
    from app.bridge import DatabaseBridge
    seen = []
    monkeypatch.setattr(mcp_server, "build_server", lambda ctx: seen.append(ctx))
    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    try:
        bridge = DatabaseBridge(master_db=master, user_db=None)
        bridge._build_in_app_mcp_server()
    finally:
        master.close()
    assert seen and seen[0].media == bridge._outside_media_hop


def test_the_panel_context_carries_the_media_hop(tmp_path):
    from app.assistant.client import panel_context
    hop = lambda action, args: {}  # noqa: E731
    ctx = panel_context(app_data_dir=tmp_path, profile_resolver=lambda: None,
                        student_messages=[], media=hop)
    assert ctx.media is hop


# -- the panel's conversation ----------------------------------------------------

def test_the_conversation_keeps_one_line_for_the_bytes_once_the_call_ran():
    from app.assistant.conversation import Conversation
    data = png_bytes()
    big = _b64(data)
    conv = Conversation()
    conv.add_user("Draw it")
    conv.add_assistant("", [{"id": "c1", "name": "add_image_to_entry",
                             "arguments": {"entry_id": 3, "data_base64": big}},
                            {"id": "c2", "name": "list_images", "arguments": {}}])
    assert conv.wire()[1]["tool_calls"][0]["arguments"]["data_base64"] == big
    conv.add_tool_result("c1", "add_image_to_entry", '{"status": "applied"}')
    conv.add_tool_result("c2", "list_images", '{"items": []}')
    line = f"[image, {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:12]}]"
    for wire in (conv.wire(), conv.provider_wire()):
        args = wire[1]["tool_calls"][0]["arguments"]
        assert args == {"entry_id": 3, "data_base64": line}
    assert big not in json.dumps(conv.wire())


def test_an_svg_argument_is_left_as_written():
    from app.assistant.conversation import Conversation
    conv = Conversation()
    conv.add_assistant("", [{"id": "c1", "name": "add_image_to_entry",
                             "arguments": {"entry_id": 3, "svg": SVG}}])
    conv.add_tool_result("c1", "add_image_to_entry", '{"status": "applied"}')
    assert conv.wire()[0]["tool_calls"][0]["arguments"]["svg"] == SVG
