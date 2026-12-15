"""#1153 Wave 1: ``media.add`` and ``media.attach``, and removing the files
they no longer need (``docs/planning/ASSISTANT_IMAGES_PLAN.md`` sections 2
and 5).

Every image here is saved the way an assistant's will be: real bytes through
``MediaManager.save_media_from_bytes``, then the change filed and applied at
once (``apply_direct``, #1117), the way the in-app hops apply it.

Run with: pytest tests/database/test_media_proposal_ops.py --no-cov -v
"""
from __future__ import annotations

import io
import json

import pytest

from app.assistant.media_release import files_to_release, release_assistant_media_files
from app.media_manager import MediaManager
from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops_media import (
    ASSISTANT_IMAGE_TYPES, media_dir_for, media_dir_resolver, set_media_dir_resolver,
)
from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def app_data(tmp_path):
    folder = tmp_path / "app_data"
    folder.mkdir()
    previous = media_dir_resolver()
    set_media_dir_resolver(media_dir_for(folder))
    yield folder
    set_media_dir_resolver(previous)


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "m.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def mm(db, app_data):
    return MediaManager(base_path=app_data, user_id=db.user_id, username=db.username)


@pytest.fixture
def s(db):
    out = seed(db)
    out["entries"] = [db.create_question_entry(out["session"].id, "A", "B",
                                               question_id=f"Q{i}").id
                      for i in range(3)]
    return out


def _png(color=(200, 30, 30)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 3), color).save(buf, "PNG")
    return buf.getvalue()


def _saved(mm, data=None, name="ecg.png"):
    """Save bytes as an assistant's image would be, and return the payload
    half that describes the file."""
    import hashlib
    data = data or _png()
    info = mm.save_media_from_bytes(0, data, name, mime_type="image/png")
    return info, {"file_uuid": info.file_uuid, "original_filename": name,
                  "mime_type": "image/png", "file_size": len(data),
                  "width": 4, "height": 3,
                  "sha256": hashlib.sha256(data).hexdigest(),
                  "source": {"kind": "client", "client": "Claude Desktop"}}


def _add(db, payload, **kw):
    filed = db.create_proposal("media.add", payload, **kw)
    return filed["proposal_id"], db.apply_direct(filed["proposal_id"])


def _row(db, media_id):
    return db.fetchone("SELECT * FROM entry_media WHERE id = ?", (media_id,))


# -- types ---------------------------------------------------------------------

def test_the_types_match_the_intake_and_the_media_manager():
    from app.image_intake import ASSISTANT_IMAGE_TYPES as intake_types
    from app.media_manager import SUPPORTED_MIME_TYPES
    assert ASSISTANT_IMAGE_TYPES == intake_types == SUPPORTED_MIME_TYPES


# -- validate ------------------------------------------------------------------

@pytest.mark.parametrize("change, sentence", [
    ({"entry_id": None}, "Name the entry"),
    ({"entry_proposal_id": 1}, "Name the entry"),          # both
    ({"entry_id": 99999}, "no entry 99999"),
    ({"file_uuid": "not-a-uuid"}, "file_uuid"),
    ({"mime_type": "text/html"}, "WIMI accepts"),
    ({"sha256": "ABC"}, "sha256"),
    ({"source": {"kind": "elsewhere"}}, "source"),
    ({"original_filename": "../../x.png"}, "not a path"),
    ({"file_size": 0}, "at least 1"),
    ({"width": -3}, "at least 1"),
    ({"caption": "x" * 1001}, "at most 1,000"),
])
def test_validate_refuses_with_a_sentence(db, s, mm, change, sentence):
    _info, payload = _saved(mm)
    payload = {**payload, "entry_id": s["entries"][0], **change}
    payload = {k: v for k, v in payload.items() if v is not None}
    with pytest.raises(ProposalError, match=sentence):
        db.create_proposal("media.add", payload)


def test_a_file_already_in_wimi_cannot_be_added_twice(db, s, mm):
    _info, payload = _saved(mm)
    _pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    assert out["status"] == "applied"
    with pytest.raises(ProposalError, match="already in WIMI"):
        db.create_proposal("media.add", {**payload, "entry_id": s["entries"][1]})


def test_an_svg_without_a_size_is_accepted(db, s, mm):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    import hashlib
    info = mm.save_media_from_bytes(0, svg, "d.svg", mime_type="image/svg+xml")
    _pid, out = _add(db, {"entry_id": s["entries"][0], "file_uuid": info.file_uuid,
                          "original_filename": "d.svg", "mime_type": "image/svg+xml",
                          "file_size": len(svg), "sha256": hashlib.sha256(svg).hexdigest(),
                          "source": {"kind": "client"}})
    assert out["status"] == "applied", out


# -- apply and marks -----------------------------------------------------------

def test_apply_puts_the_image_on_the_entry_and_marks_it(db, s, mm):
    entry = s["entries"][0]
    _info, payload = _saved(mm)
    pid, out = _add(db, {**payload, "entry_id": entry, "caption": "ST elevation"})
    assert out["status"] == "applied", out
    result = out["result"]
    assert set(result) == {"media_id", "entry_id", "mapping_id", "file_uuid"}
    row = _row(db, result["media_id"])
    assert row["question_entry_id"] == entry
    assert row["file_uuid"] == payload["file_uuid"]
    assert row["caption"] == "ST elevation"
    assert row["mime_type"] == "image/png" and row["file_size_bytes"] == payload["file_size"]
    listed = db.get_entry_media_list(entry)
    assert [(m.id, m.mapping_id) for m in listed] == [
        (result["media_id"], result["mapping_id"])]
    marks = {(m["target_kind"], m["target_id"], m["field"]) for m in out["marks"]}
    assert marks == {("entry", entry, "media"),
                     ("entry_media", result["mapping_id"], None),
                     ("media", result["media_id"], "caption")}


def test_without_a_caption_there_is_no_caption_mark(db, s, mm):
    _info, payload = _saved(mm)
    _pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    assert "media" not in {m["target_kind"] for m in out["marks"]}
    assert _row(db, out["result"]["media_id"])["caption"] is None


# -- ready ---------------------------------------------------------------------

def test_a_missing_file_leaves_the_change_pending(db, s, mm):
    info, payload = _saved(mm)
    info.file_path.unlink()
    pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    assert out["status"] == "pending"
    assert "not on this computer" in out["error"]
    assert db.fetchone("SELECT status FROM assistant_proposals WHERE id = ?",
                       (pid,))["status"] == "pending"
    assert not db.fetchone("SELECT 1 FROM entry_media WHERE file_uuid = ?",
                           (payload["file_uuid"],))


def test_a_different_file_leaves_the_change_pending(db, s, mm):
    info, payload = _saved(mm)
    info.file_path.write_bytes(_png((1, 2, 3)))
    _pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    assert out["status"] == "pending"
    assert "not the one the assistant sent" in out["error"]


def test_with_no_resolver_nothing_is_ready(db, s, mm):
    _info, payload = _saved(mm)
    set_media_dir_resolver(None)
    _pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    assert out["status"] == "pending"


# -- undo ----------------------------------------------------------------------

def test_undo_with_no_other_entry_deletes_the_row_and_the_sweep_the_file(db, s, mm):
    info, payload = _saved(mm)
    pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    media_id = out["result"]["media_id"]
    undone = db.undo_assistant_proposal(pid)
    assert undone["undone"] == [pid] and undone["notes"] == []
    assert _row(db, media_id) is None
    assert not db.fetchone("SELECT 1 FROM entry_media_mapping WHERE media_id = ?",
                           (media_id,))
    assert info.file_path.exists()  # the transaction never touches a file
    assert release_assistant_media_files(db, mm, [pid]) == [payload["file_uuid"]]
    assert not info.file_path.exists()
    assert not mm.get_thumbnail_path(0, payload["file_uuid"])


def test_undo_while_another_entry_uses_it_keeps_the_image_and_says_so(db, s, mm):
    info, payload = _saved(mm)
    entry, other = s["entries"][0], s["entries"][1]
    pid, out = _add(db, {**payload, "entry_id": entry})
    media_id = out["result"]["media_id"]
    db.attach_existing_media_to_entry(media_id, other)   # the student's own reuse
    undone = db.undo_assistant_proposal(pid)
    assert undone["notes"] == [
        "The image was taken off this entry and kept: it is also on 1 other entry."]
    assert "kept" in undone["message"]
    assert _row(db, media_id) is not None
    assert [m.id for m in db.get_entry_media_list(entry)] == []
    assert [m.id for m in db.get_entry_media_list(other)] == [media_id]
    assert release_assistant_media_files(db, mm, [pid]) == []
    assert info.file_path.exists()


def test_undo_after_the_student_captioned_it_is_refused(db, s, mm):
    _info, payload = _saved(mm)
    pid, out = _add(db, {**payload, "entry_id": s["entries"][0]})
    db.update_media_caption(out["result"]["media_id"], "my own words")
    assert db._can_undo(pid) is False
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(pid)
    assert _row(db, out["result"]["media_id"])["caption"] == "my own words"


def test_undoing_an_entry_undoes_its_image_first(db, s, mm):
    info, payload = _saved(mm)
    entry = db.create_proposal("entry.create", {
        "review_session_id": s["session"].id, "user_answer": "A",
        "correct_answer": "B", "question_id": "QNEW",
        "primary_subject_ids": [s["chf"].id]})
    image = db.create_proposal("media.add", {**payload,
                                             "entry_proposal_id": entry["proposal_id"]},
                               batch_id=entry["batch_id"],
                               depends_on_proposal_id=entry["proposal_id"])
    assert db.apply_direct(entry["proposal_id"])["status"] == "applied"
    out = db.apply_direct(image["proposal_id"])
    assert out["status"] == "applied", out
    entry_id = out["result"]["entry_id"]
    assert db.get_question_entry(entry_id) is not None
    undone = db.undo_assistant_proposal(entry["proposal_id"])
    assert undone["undone"] == [image["proposal_id"], entry["proposal_id"]]
    assert db.get_question_entry(entry_id) is None
    assert not db.fetchone("SELECT 1 FROM entry_media WHERE file_uuid = ?",
                           (payload["file_uuid"],))
    assert release_assistant_media_files(db, mm, undone["undone"]) == [payload["file_uuid"]]
    assert not info.file_path.exists()


def test_an_entry_deleted_outside_undo_leaves_no_undo_and_the_sweep_removes_the_file(db, s, mm):
    info, payload = _saved(mm)
    entry = s["entries"][0]
    pid, out = _add(db, {**payload, "entry_id": entry})
    db.delete_question_entry(entry)
    assert _row(db, out["result"]["media_id"]) is None   # the cascade took it
    assert db._can_undo(pid) is False
    assert files_to_release(db) == [payload["file_uuid"]]
    assert release_assistant_media_files(db, mm) == [payload["file_uuid"]]
    assert not info.file_path.exists()


# -- rejecting, and what the sweep leaves alone --------------------------------

def test_a_pending_add_keeps_its_file_and_a_rejected_one_loses_it(db, s, mm):
    info, payload = _saved(mm)
    filed = db.create_proposal("media.add", {**payload, "entry_id": s["entries"][0]})
    pid = filed["proposal_id"]
    assert release_assistant_media_files(db, mm) == []        # pending: kept
    assert info.file_path.exists()
    db.reject_proposal(pid)
    assert release_assistant_media_files(db, mm, [pid]) == [payload["file_uuid"]]
    assert not info.file_path.exists()


def test_the_sweep_never_deletes_a_file_an_image_row_uses(db, s, mm):
    """Even a finished change: its file is deleted only when no entry_media
    row names it. Mutation check: drop the entry_media check in
    files_to_release and this deletes the student's image."""
    info, payload = _saved(mm)
    filed = db.create_proposal("media.add", {**payload, "entry_id": s["entries"][0]})
    db.reject_proposal(filed["proposal_id"])
    # The same file reached an entry another way (the student's own upload).
    db.add_entry_media(s["entries"][1], payload["file_uuid"], "ecg.png", "image/png", 10)
    assert release_assistant_media_files(db, mm) == []
    assert info.file_path.exists()


def test_the_sweep_leaves_the_students_own_files_alone(db, s, mm):
    own, _p = _saved(mm, name="mine.png")      # never part of any change
    assert release_assistant_media_files(db, mm) == []
    assert own.file_path.exists()


def test_a_sweep_that_fails_never_raises(db, s, mm):
    class Broken:
        def delete_media(self, *_a):
            raise OSError("locked")
    info, payload = _saved(mm)
    filed = db.create_proposal("media.add", {**payload, "entry_id": s["entries"][0]})
    db.reject_proposal(filed["proposal_id"])
    assert release_assistant_media_files(db, Broken()) == []
    assert info.file_path.exists()


# -- media.attach --------------------------------------------------------------

def _image_on(db, entry_id, uuid="11111111-1111-4111-8111-111111111111"):
    return db.add_entry_media(entry_id, uuid, original_filename="ecg.png",
                              mime_type="image/png", file_size_bytes=1).id


def test_attach_puts_an_existing_image_on_an_entry_and_undo_takes_it_off(db, s):
    first, target = s["entries"][0], s["entries"][1]
    media_id = _image_on(db, first)
    filed = db.create_proposal("media.attach", {"media_id": media_id, "entry_id": target})
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied", out
    mapping_id = out["result"]["mapping_id"]
    assert {(m["target_kind"], m["target_id"], m["field"]) for m in out["marks"]} == {
        ("entry", target, "media"), ("entry_media", mapping_id, None)}
    assert [m.mapping_id for m in db.get_entry_media_list(target)] == [mapping_id]
    db.undo_assistant_proposal(filed["proposal_id"])
    assert db.get_entry_media_list(target) == []
    assert [m.id for m in db.get_entry_media_list(first)] == [media_id]
    assert _row(db, media_id) is not None


def test_attach_reactivates_an_inactive_mapping_and_undo_deactivates_it(db, s):
    first, target = s["entries"][0], s["entries"][1]
    media_id = _image_on(db, first)
    db.attach_existing_media_to_entry(media_id, target)
    db.detach_media_from_entry(media_id, target)
    old = db.fetchone("SELECT id FROM entry_media_mapping WHERE question_entry_id = ?"
                      " AND media_id = ?", (target, media_id))["id"]
    filed = db.create_proposal("media.attach", {"media_id": media_id, "entry_id": target})
    out = db.apply_direct(filed["proposal_id"])
    assert out["result"]["mapping_id"] == old
    db.undo_assistant_proposal(filed["proposal_id"])
    row = db.fetchone("SELECT id, is_active FROM entry_media_mapping WHERE id = ?", (old,))
    assert (row["id"], row["is_active"]) == (old, 0)


def test_attach_refuses_an_image_already_there_and_one_not_this_profiles(db, s):
    media_id = _image_on(db, s["entries"][0])
    with pytest.raises(ProposalError, match="already on that entry"):
        db.create_proposal("media.attach", {"media_id": media_id,
                                            "entry_id": s["entries"][0]})
    db.execute("UPDATE entry_media SET user_id = 999 WHERE id = ?", (media_id,))
    db.conn.commit()
    with pytest.raises(ProposalError, match=f"no image {media_id}"):
        db.create_proposal("media.attach", {"media_id": media_id,
                                            "entry_id": s["entries"][1]})


def test_undoing_a_new_entry_with_an_attached_image_works(db, s):
    """An attach on an entry this batch adds: undoing the entry undoes the
    attach first and leaves no (entry, image) row behind, or entry.create's
    Undo would see a changed entry and refuse. Mutation check: make the
    inverse only detach and this undo is refused."""
    media_id = _image_on(db, s["entries"][0])
    entry = db.create_proposal("entry.create", {
        "review_session_id": s["session"].id, "user_answer": "A",
        "correct_answer": "B", "question_id": "QNEW",
        "primary_subject_ids": [s["chf"].id]})
    attach = db.create_proposal("media.attach", {
        "media_id": media_id, "entry_proposal_id": entry["proposal_id"]},
        batch_id=entry["batch_id"], depends_on_proposal_id=entry["proposal_id"])
    db.apply_direct(entry["proposal_id"])
    assert db.apply_direct(attach["proposal_id"])["status"] == "applied"
    undone = db.undo_assistant_proposal(entry["proposal_id"])
    assert undone["undone"] == [attach["proposal_id"], entry["proposal_id"]]
    assert [m.id for m in db.get_entry_media_list(s["entries"][0])] == [media_id]


def test_the_review_card_names_the_image_and_where_it_came_from(db, s, mm):
    _info, payload = _saved(mm)
    filed = db.create_proposal("media.add", {**payload, "entry_id": s["entries"][0],
                                             "source": {"kind": "page",
                                                        "host": "bank.example"}})
    fields = {f["key"]: f for f in filed["preview"]["fields"]}
    assert fields["image"]["kind"] == "image"
    assert fields["image"]["file_uuid"] == payload["file_uuid"]
    assert fields["source"]["value"] == "the question bank page at bank.example"
    assert "base64" not in json.dumps(filed["preview"])
