"""#1031: the caption slot and the caption in every media payload.

``updateMediaCaption(int, str)`` is what the entry form's *Edit caption*
dialog saves through; a refusal comes back as ``success=false`` with the
domain's sentence, never a traceback. Both media serialisers carry
``caption`` and ``entry_count``, the number the dialog shows because one
caption is shared by every entry the image is on.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app.bridge import DatabaseBridge
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def user_db(tmp_path: Path):
    db = UserDatabase(db_path=tmp_path / "b.db", user_id=1, username="test_user")
    yield db
    db.close()


@pytest.fixture
def bridge(user_db) -> DatabaseBridge:
    return DatabaseBridge(master_db=None, user_db=user_db)


@pytest.fixture
def seeded(user_db):
    exam = user_db.create_exam_context(exam_name="Step 1", exam_description="")
    session = user_db.create_review_session(
        exam_context_id=exam.id, total_questions=5, total_incorrect=2,
        session_name="S", date_encountered=date(2026, 11, 16))
    a = user_db.create_question_entry(session.id, "A", "B").id
    b = user_db.create_question_entry(session.id, "A", "B").id
    media = user_db.add_entry_media(a, "uuid-b", original_filename="x.png")
    user_db.attach_existing_media_to_entry(media.id, b)
    return {"a": a, "b": b, "media": media.id}


def _call(bridge, slot, *args):
    return json.loads(getattr(bridge, slot)(*args))


def test_the_slot_saves_and_says_how_many_entries_share_it(bridge, user_db, seeded):
    out = _call(bridge, "updateMediaCaption", seeded["media"], "  A caption ")
    assert out["success"] is True
    assert out["data"] == {"id": seeded["media"], "caption": "A caption", "entry_count": 2}
    assert user_db.get_entry_media(seeded["media"]).caption == "A caption"


def test_an_empty_caption_clears_it(bridge, user_db, seeded):
    user_db.update_media_caption(seeded["media"], "Old")
    out = _call(bridge, "updateMediaCaption", seeded["media"], "")
    assert out["success"] is True and out["data"]["caption"] is None


def test_a_refusal_is_the_domains_sentence(bridge, seeded):
    out = _call(bridge, "updateMediaCaption", seeded["media"], "x" * 1001)
    assert out["success"] is False
    assert "at most 1,000 characters" in out["error"]
    out = _call(bridge, "updateMediaCaption", 9999, "x")
    assert out == {"success": False, "error": "There is no image 9999."}


def test_no_profile_is_refused(seeded):
    out = json.loads(DatabaseBridge(master_db=None, user_db=None)
                     .updateMediaCaption(seeded["media"], "x"))
    assert out["success"] is False


def test_every_media_payload_carries_the_caption_and_count(bridge, user_db, seeded):
    user_db.update_media_caption(seeded["media"], "<b>bold</b> & co")
    listed = _call(bridge, "getQuestionMedia", seeded["a"])["data"]
    assert [(m["caption"], m["entry_count"]) for m in listed] == [("<b>bold</b> & co", 2)]
    found = _call(bridge, "searchMedia", "bold", 50)["data"]
    assert [m["caption"] for m in found] == ["<b>bold</b> & co"]
    # The entry form loads an entry through getQuestionEntry; the entry
    # detail page reads getEntryWithContext and getQuestionMedia.
    entry = _call(bridge, "getQuestionEntry", seeded["b"])
    assert [m["caption"] for m in entry["data"]["media"]] == ["<b>bold</b> & co"]
    detail = _call(bridge, "getEntryWithContext", seeded["b"])
    assert [m["caption"] for m in detail["data"]["entry"]["media"]] == ["<b>bold</b> & co"]
