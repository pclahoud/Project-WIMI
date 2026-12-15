"""#1153 Wave 2: what the pages are given to show an assistant's image.

* Every image the entry form lists carries ``mapping_id``, its place on THIS
  entry (``entry_media_mapping.id``), which is what ``media.add`` and
  ``media.attach`` mark as ``("entry_media", mapping_id)``, so the form can
  put the bubble on the right thumbnail. A read that is not of one entry's
  images (one image's update) carries ``None``.
* The Assistant changes list's copy of an image card carries
  ``thumbnail_url``, a data URL built by the bridge, while the store's card
  names the file and never carries bytes. A file not on this computer gives
  an empty string, which the card draws as a sentence.

Run with: pytest tests/app/test_bridge_assistant_image_payloads.py --no-cov -v
"""
from __future__ import annotations

import hashlib
import io
import json
import uuid

import pytest

from app.bridge import DatabaseBridge
from app.media_manager import MediaManager
from database import UserDatabase, proposal_ops
from database.proposal_ops_media import (
    media_dir_for, media_dir_resolver, set_media_dir_resolver,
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
def bridge(db, mm):
    out = DatabaseBridge(master_db=None, user_db=db)
    out.media_manager = mm
    return out


@pytest.fixture
def entries(db):
    s = seed(db)
    return [db.create_question_entry(s["session"].id, "A", "B", question_id=f"Q{i}").id
            for i in range(2)]


def _png() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 3), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _add_payload(mm, entry_id, *, save=True):
    data = _png()
    if save:
        file_uuid = mm.save_media_from_bytes(0, data, "ecg.png", mime_type="image/png").file_uuid
    else:
        file_uuid = str(uuid.uuid4())
    return {"entry_id": entry_id, "file_uuid": file_uuid, "original_filename": "ecg.png",
            "mime_type": "image/png", "file_size": len(data), "width": 4, "height": 3,
            "sha256": hashlib.sha256(data).hexdigest(),
            "source": {"kind": "client", "client": "Claude Desktop"}}


def _call(bridge, slot, *args):
    out = json.loads(getattr(bridge, slot)(*args))
    assert out["success"] is True, out
    return out.get("data")


def test_each_listed_image_carries_its_place_on_this_entry(bridge, db, mm, entries):
    a, b = entries
    filed = db.create_proposal("media.add", _add_payload(mm, a))
    out = db.apply_direct(filed["proposal_id"])
    assert out["status"] == "applied", out
    media_id = out["result"]["media_id"]
    db.attach_existing_media_to_entry(media_id, b)

    on_a = _call(bridge, "getQuestionMedia", a)
    on_b = _call(bridge, "getQuestionMedia", b)
    mapping = {r["question_entry_id"]: r["id"] for r in db.fetchall(
        "SELECT id, question_entry_id FROM entry_media_mapping WHERE media_id = ?",
        (media_id,))}
    assert [m["mapping_id"] for m in on_a] == [mapping[a]] == [out["result"]["mapping_id"]]
    assert [m["mapping_id"] for m in on_b] == [mapping[b]]
    assert mapping[a] != mapping[b]
    # The mark the form looks the bubble up by names exactly that row.
    assert ("entry_media", mapping[a]) in {
        (m["target_kind"], m["target_id"]) for m in out["marks"]}


def test_a_read_of_one_image_carries_no_place(bridge, db, mm, entries):
    media = db.add_entry_media(entries[0], str(uuid.uuid4()), original_filename="x.png")
    updated = _call(bridge, "updateMediaDimension", media.id, 0)
    assert "mapping_id" in updated and updated["mapping_id"] is None


def test_an_image_card_shows_the_picture_on_the_review_page(bridge, db, mm, entries):
    filed = db.create_proposal("media.add", _add_payload(mm, entries[0]))
    data = _call(bridge, "getAssistantProposals")
    card = next(p for b in data["batches"] for p in b["proposals"]
                if p["id"] == filed["proposal_id"])
    image = next(f for f in card["fields"] if f["key"] == "image")
    assert image["kind"] == "image"
    assert image["thumbnail_url"].startswith("data:image/")
    # The store's own card (what an MCP preview reads) carries no bytes.
    stored = next(p for b in db.list_assistant_batches() for p in b["proposals"]
                  if p["id"] == filed["proposal_id"])
    assert "thumbnail_url" not in next(f for f in stored["fields"] if f["key"] == "image")


def test_an_image_not_on_this_computer_gives_an_empty_picture(bridge, db, mm, entries):
    filed = db.create_proposal("media.add", _add_payload(mm, entries[0], save=False))
    data = _call(bridge, "getAssistantProposals")
    card = next(p for b in data["batches"] for p in b["proposals"]
                if p["id"] == filed["proposal_id"])
    image = next(f for f in card["fields"] if f["key"] == "image")
    assert image["thumbnail_url"] == ""


def test_an_attach_card_shows_the_existing_picture(bridge, db, mm, entries):
    a, b = entries
    filed = db.create_proposal("media.add", _add_payload(mm, a))
    media_id = db.apply_direct(filed["proposal_id"])["result"]["media_id"]
    attach = db.create_proposal("media.attach", {"media_id": media_id, "entry_id": b})
    data = _call(bridge, "getAssistantProposals")
    card = next(p for bt in data["batches"] for p in bt["proposals"]
                if p["id"] == attach["proposal_id"])
    image = next(f for f in card["fields"] if f["key"] == "image")
    assert image["thumbnail_url"].startswith("data:image/")
