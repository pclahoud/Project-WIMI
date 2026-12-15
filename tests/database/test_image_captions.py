"""#1031: one caption per image -- stored, shared, searched, proposed.

The owner's decisions on #1031: one caption on the image itself, shown on
every entry that uses it (1); the caption is the alt text (3); entry search
finds caption text (4); the assistant reads captions and may PROPOSE a
change, which the student accepts and can undo (5).

Search returns an entry only while the image is ACTIVELY attached to it:
the image is shared, and a caption match should return the entries the
student would see it on, not one it was removed from.
"""
from __future__ import annotations

from datetime import date

import pytest

from database import UserDatabase
from database.domains.media import CAPTION_MAX_LENGTH
from database.exceptions import ProposalError, ValidationError
from database.proposal_ops_content import register_all

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "c.db", 1, "cap")
    yield database
    database.close()


@pytest.fixture
def s(db):
    exam = db.create_exam_context(exam_name="Step 1", exam_description="")
    other = db.create_exam_context(exam_name="Step 2", exam_description="")
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=10, total_incorrect=3,
        session_name="Block", date_encountered=date(2026, 11, 16))
    session2 = db.create_review_session(
        exam_context_id=other.id, total_questions=10, total_incorrect=1,
        session_name="Block 2", date_encountered=date(2026, 11, 16))
    entries = [db.create_question_entry(session.id, "A", "B", question_id=f"Q{i}").id
               for i in range(3)]
    elsewhere = db.create_question_entry(session2.id, "A", "B", question_id="QX").id
    image = db.add_entry_media(entries[0], "uuid-1", original_filename="ecg.png",
                               mime_type="image/png", file_size_bytes=1)
    db.attach_existing_media_to_entry(image.id, entries[1])
    return {"exam": exam, "entries": entries, "elsewhere": elsewhere,
            "image": image.id}


# -- storing --------------------------------------------------------------

def test_a_new_image_has_no_caption(db, s):
    assert db.get_entry_media(s["image"]).caption is None


def test_a_caption_is_stored_trimmed_and_a_blank_one_clears_it(db, s):
    assert db.update_media_caption(s["image"], "  ST elevation in V1-V4  ").caption \
        == "ST elevation in V1-V4"
    assert db.update_media_caption(s["image"], "   ").caption is None
    db.update_media_caption(s["image"], "again")
    assert db.update_media_caption(s["image"], None).caption is None


def test_an_over_long_caption_is_refused_with_a_sentence(db, s):
    db.update_media_caption(s["image"], "kept")
    with pytest.raises(ValidationError, match="at most 1,000 characters"):
        db.update_media_caption(s["image"], "x" * (CAPTION_MAX_LENGTH + 1))
    assert db.get_entry_media(s["image"]).caption == "kept"
    assert db.update_media_caption(s["image"], "y" * CAPTION_MAX_LENGTH).caption \
        == "y" * CAPTION_MAX_LENGTH


def test_an_image_that_does_not_exist_is_refused(db, s):
    with pytest.raises(ValidationError, match="There is no image 9999"):
        db.update_media_caption(9999, "x")


def test_one_caption_shows_on_every_entry_the_image_is_on(db, s):
    """Decision 1: set on one entry's image, read on the other's."""
    db.update_media_caption(s["image"], "Shared")
    for entry_id in s["entries"][:2]:
        assert [m.caption for m in db.get_entry_media_list(entry_id)] == ["Shared"]


def test_the_entry_count_is_active_attachments(db, s):
    assert db.count_media_entries(s["image"]) == 2
    db.detach_media_from_entry(s["image"], s["entries"][1])
    assert db.count_media_entries(s["image"]) == 1


def test_the_alt_text_is_the_caption_then_the_name(db, s):
    """Decision 3, Python side. ``media_caption.js`` is the page side."""
    image = db.get_entry_media(s["image"])
    assert image.alt_text == "ecg.png"
    db.update_media_filename(s["image"], "my ecg.png")
    assert db.get_entry_media(s["image"]).alt_text == "my ecg.png"
    db.update_media_caption(s["image"], "Anterior STEMI")
    assert db.get_entry_media(s["image"]).alt_text == "Anterior STEMI"


def test_the_entry_detail_carries_each_images_caption(db, s):
    db.update_media_caption(s["image"], "On the detail")
    detail = db.get_entry_with_context(s["entries"][0])
    assert [m["caption"] for m in detail["entry"]["media"]] == ["On the detail"]


# -- searching ------------------------------------------------------------

def _ids(rows):
    return sorted(e.id for e in rows)


def test_entry_search_finds_caption_text_on_active_attachments_only(db, s):
    db.update_media_caption(s["image"], "Wellens sign")
    hits = _ids(db.search_entries_fulltext("wellens"))
    assert hits == sorted(s["entries"][:2])
    paged, total = db.get_entries_paginated(search_query="Wellens", per_page=50)
    assert _ids(paged) == sorted(s["entries"][:2]) and total == 2

    db.detach_media_from_entry(s["image"], s["entries"][1])
    assert _ids(db.search_entries_fulltext("Wellens")) == [s["entries"][0]]
    paged, total = db.get_entries_paginated(search_query="Wellens", per_page=50)
    assert _ids(paged) == [s["entries"][0]] and total == 1


def test_a_caption_on_no_image_of_an_entry_does_not_find_it(db, s):
    db.update_media_caption(s["image"], "Wellens sign")
    assert s["entries"][2] not in _ids(db.search_entries_fulltext("Wellens"))
    assert s["elsewhere"] not in _ids(db.search_entries_fulltext("Wellens"))


def test_search_still_finds_what_it_found_before(db, s):
    """The control: the caption clause is added, not substituted."""
    assert _ids(db.search_entries_fulltext("Q2")) == [s["entries"][2]]


def test_the_image_picker_search_matches_the_caption(db, s):
    db.update_media_caption(s["image"], "Delta wave")
    assert [m.id for m in db.search_media("delta")] == [s["image"]]
    assert [m.id for m in db.search_media("ecg")] == [s["image"]]
    assert db.search_media("nothing like it") == []


# -- the assistant's proposal --------------------------------------------

def _fields(filed):
    return {f["key"]: f for f in filed["preview"]["fields"]}


def test_a_proposal_changes_nothing_until_accepted_and_shows_the_shared_count(db, s):
    db.update_media_caption(s["image"], "Old")
    filed = db.create_proposal("media.set_caption",
                               {"media_id": s["image"], "caption": "New"})
    assert db.get_entry_media(s["image"]).caption == "Old"
    fields = _fields(filed)
    assert fields["now_caption"]["value"] == "Old"
    assert (fields["caption"]["value"], fields["caption"]["editable"]) == ("New", True)
    assert fields["shows_on"]["value"].startswith("2 entries.")
    assert filed["preview"]["sentence"] == "Change an image's caption."


def test_accepting_writes_it_and_undo_puts_back_the_old_one(db, s):
    db.update_media_caption(s["image"], "Old")
    filed = db.create_proposal("media.set_caption",
                               {"media_id": s["image"], "caption": "New"})
    db.apply_proposals([filed["proposal_id"]])
    assert db.get_entry_media(s["image"]).caption == "New"
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_entry_media(s["image"]).caption == "Old"


def test_the_student_can_edit_the_caption_on_the_card(db, s):
    filed = db.create_proposal("media.set_caption",
                               {"media_id": s["image"], "caption": "Proposed"})
    assert filed["preview"]["sentence"] == "Add a caption to an image."
    db.apply_proposals([filed["proposal_id"]],
                       edits={filed["proposal_id"]: {"caption": "  Mine  "}})
    assert db.get_entry_media(s["image"]).caption == "Mine"
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_entry_media(s["image"]).caption is None


def test_an_empty_caption_proposes_clearing_it(db, s):
    db.update_media_caption(s["image"], "Old")
    filed = db.create_proposal("media.set_caption",
                               {"media_id": s["image"], "caption": ""})
    assert filed["preview"]["sentence"] == "Remove an image's caption."
    db.apply_proposals([filed["proposal_id"]])
    assert db.get_entry_media(s["image"]).caption is None


def test_a_caption_changed_since_it_was_filed_turns_the_proposal_stale(db, s):
    filed = db.create_proposal("media.set_caption",
                               {"media_id": s["image"], "caption": "Proposed"})
    db.update_media_caption(s["image"], "Typed by the student")
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]])
    assert db.get_entry_media(s["image"]).caption == "Typed by the student"


def test_undo_leaves_a_caption_edited_since_alone(db, s):
    filed = db.create_proposal("media.set_caption",
                               {"media_id": s["image"], "caption": "Proposed"})
    db.apply_proposals([filed["proposal_id"]])
    db.update_media_caption(s["image"], "Edited after")
    # The store's own refusal (#984 answer 7): nothing is undone, and it says
    # which change was edited again.
    with pytest.raises(ProposalError, match="changed again after it was accepted"):
        db.undo_assistant_batch(filed["batch_id"])
    assert db.get_entry_media(s["image"]).caption == "Edited after"


@pytest.mark.parametrize("payload, words", [
    ({"media_id": 9999, "caption": "x"}, "no image 9999"),
    ({"caption": "x"}, "media_id is required"),
    ({"media_id": "IMAGE", "caption": "x"}, "whole number"),
    ({"media_id": None}, "media_id is required"),
    ({"media_id": 0, "caption": "x" * (CAPTION_MAX_LENGTH + 1)}, "1,000"),
])
def test_bad_proposals_are_refused_with_a_sentence(db, s, payload, words):
    payload = dict(payload)
    if payload.get("media_id") == 0:
        payload["media_id"] = s["image"]
    with pytest.raises(ProposalError, match=words):
        db.create_proposal("media.set_caption", payload)


def test_a_proposal_without_a_caption_or_changing_nothing_is_refused(db, s):
    with pytest.raises(ProposalError, match="needs a caption"):
        db.create_proposal("media.set_caption", {"media_id": s["image"]})
    db.update_media_caption(s["image"], "Same")
    with pytest.raises(ProposalError, match="already has that caption"):
        db.create_proposal("media.set_caption",
                           {"media_id": s["image"], "caption": " Same "})
