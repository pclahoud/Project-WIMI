"""#984 Wave 4: note proposals (#848; decisions 15, 16).

A free note has no junction row; an edit shows the text now beside the
text proposed and goes stale when the note changed; a detach says when the
note becomes a note on its own; a deleted note shared by three entries
comes back on all three, and undo names an entry that has gone since.
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.exceptions import ProposalError
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def s(db):
    out = seed(db)
    out["entries"] = [db.create_question_entry(
        review_session_id=out["session"].id, user_answer="A", correct_answer="B",
        question_id=f"Q{i}", primary_subject_ids=[out["chf"].id]).id for i in range(3)]
    return out


def _attachments(db, note_id):
    return sorted(r["question_entry_id"] for r in db.fetchall(
        "SELECT question_entry_id FROM entry_note_attachments WHERE note_id = ?", (note_id,)))


def test_a_free_note_has_no_junction_row(db, s):
    filed = db.create_proposal("note.create", {"content_html": "Loose thought",
                                               "linked_subject_ids": [s["chf"].id]})
    db.apply_proposals([filed["proposal_id"]])
    note = db.list_free_notes()[0]
    assert note.content_html == "Loose thought"
    assert _attachments(db, note.id) == []
    assert db.fetchone("SELECT question_entry_id FROM entry_notes WHERE id = ?",
                       (note.id,))["question_entry_id"] is None


def test_an_entry_note_is_written_on_its_entry(db, s):
    filed = db.create_proposal("note.create", {"content_html": "On Q0",
                                               "entry_id": s["entries"][0]})
    db.apply_proposals([filed["proposal_id"]])
    note = db.fetchone("SELECT id FROM entry_notes WHERE content_html = 'On Q0'")
    assert _attachments(db, note["id"]) == [s["entries"][0]]


def test_an_empty_note_is_refused(db, s):
    with pytest.raises(ProposalError, match="empty"):
        db.create_proposal("note.create", {"content_html": "   "})


def test_an_edit_shows_before_and_after_and_goes_stale(db, s):
    note = db.add_free_note(content_html="<p>Old</p>")
    filed = db.create_proposal("note.update", {"note_id": note.id,
                                               "content_html": "<p>New</p>"})
    fields = {f["key"]: f for f in filed["preview"]["fields"]}
    assert (fields["now_content"]["value"], fields["now_content"]["kind"]) == ("<p>Old</p>", "rich")
    assert (fields["content_html"]["value"], fields["content_html"]["kind"]) == ("<p>New</p>", "rich")
    db.update_entry_note(note.id, content_html="<p>Mine</p>")
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]])
    assert db.get_entry_note(note.id).content_html == "<p>Mine</p>"


def test_an_edit_applies_and_undoes(db, s):
    note = db.add_entry_note(s["entries"][0], content_html="Old", content_json='{"x":1}')
    filed = db.create_proposal("note.update", {"note_id": note.id, "content_html": "New"})
    db.apply_proposals([filed["proposal_id"]])
    assert db.get_entry_note(note.id).content_html == "New"
    assert not db.get_entry_note(note.id).content_json
    db.undo_assistant_batch(filed["batch_id"])
    back = db.get_entry_note(note.id)
    assert (back.content_html, back.content_json) == ("Old", '{"x":1}')


def test_a_detach_says_when_the_note_becomes_one_on_its_own(db, s):
    note = db.add_entry_note(s["entries"][0], content_html="Shared")
    db.attach_existing_note_to_entry(note.id, s["entries"][1])
    first = db.create_proposal("note.detach", {"note_id": note.id, "entry_id": s["entries"][1]})
    after = {f["key"]: f["value"] for f in first["preview"]["fields"]}["after"]
    assert "stays on 1 other entry" in after
    db.apply_proposals([first["proposal_id"]])
    last = db.create_proposal("note.detach", {"note_id": note.id, "entry_id": s["entries"][0]})
    after = {f["key"]: f["value"] for f in last["preview"]["fields"]}["after"]
    assert "last entry" in after and "note on its own" in after
    db.apply_proposals([last["proposal_id"]])
    assert note.id in [n.id for n in db.list_free_notes()]


def test_attach_then_undo(db, s):
    note = db.add_free_note(content_html="Free")
    filed = db.create_proposal("note.attach", {"note_id": note.id, "entry_id": s["entries"][2]})
    db.apply_proposals([filed["proposal_id"]])
    assert _attachments(db, note.id) == [s["entries"][2]]
    db.undo_assistant_batch(filed["batch_id"])
    assert _attachments(db, note.id) == []


def test_deleting_a_note_shared_by_three_entries_then_undoing_puts_it_on_all_three(db, s):
    """Mutation check: drop one attachment from the delete's before_json
    and the recreated note is on two entries."""
    a, b, c = s["entries"]
    note = db.add_entry_note(a, content_html="<p>Shared</p>", content_json='{"j":1}',
                             linked_subject_ids=[s["chf"].id])
    db.attach_existing_note_to_entry(note.id, b)
    db.attach_existing_note_to_entry(note.id, c)
    filed = db.create_proposal("note.delete", {"note_id": note.id})
    fields = {f["key"]: f["value"] for f in filed["preview"]["fields"]}
    assert fields["count"] == 3 and "On 3 entries" in fields["entries"]
    assert "Q0" in fields["entries"] and "Q2" in fields["entries"]
    db.apply_proposals([filed["proposal_id"]])
    assert db.get_entry_note(note.id) is None
    before = db.fetchone("SELECT before_json FROM assistant_proposals WHERE id = ?",
                         (filed["proposal_id"],))["before_json"]
    assert '"linked_subject_ids"' in before and '"origin"' in before
    db.undo_assistant_batch(filed["batch_id"])
    back = db.fetchone("SELECT * FROM entry_notes WHERE content_html = '<p>Shared</p>'")
    assert back["question_entry_id"] == a and back["content_json"] == '{"j":1}'
    assert back["linked_subject_ids"] == f"[{s['chf'].id}]"
    assert _attachments(db, back["id"]) == [a, b, c]


def test_undoing_a_delete_names_an_entry_that_has_gone(db, s):
    a, b, c = s["entries"]
    note = db.add_entry_note(a, content_html="Shared")
    db.attach_existing_note_to_entry(note.id, b)
    filed = db.create_proposal("note.delete", {"note_id": note.id})
    db.apply_proposals([filed["proposal_id"]])
    db.delete_question_entry(b)
    outcome = db.undo_assistant_batch(filed["batch_id"])
    assert f"entry {b}" in outcome["message"] and "no longer there" in outcome["message"]
    back = db.fetchone("SELECT id FROM entry_notes WHERE content_html = 'Shared'")
    assert _attachments(db, back["id"]) == [a]
