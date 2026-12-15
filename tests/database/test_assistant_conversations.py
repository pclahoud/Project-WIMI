"""The assistant panel's conversation store (#1077, m051).

Owner, 2026-11-21: past conversations are kept in the profile, so they
travel with a ``.wimi``. These pin the store's own rules: a title from the
first student message, newest first, an update in place, a delete, no key
anywhere, and the rows riding in an exported archive.
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.domains.assistant_conversations import TITLE_MAX, conversation_title
from database.exceptions import ValidationError

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    d = UserDatabase(tmp_path / "u.db", 1, "nora")
    yield d
    d.close()


def _messages(first="What is preload?"):
    return [
        {"role": "user", "text": first},
        {"role": "assistant", "text": "", "tool_calls": [
            {"id": "c1", "name": "search_entries", "arguments": {"q": "preload"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "search_entries",
         "content": "{}", "is_error": False},
        {"role": "assistant", "text": "Preload is the stretch.", "tool_calls": []},
    ]


def test_a_title_is_the_first_message_on_one_line():
    assert conversation_title("  What   is\npreload? ") == "What is preload?"
    long = "word " * 60
    title = conversation_title(long)
    assert len(title) <= TITLE_MAX and title.endswith("...")
    # A quote sent from the question-bank pane is named by its text.
    assert conversation_title("> A 54-year-old man\n>\n> has chest pain\n\nWhy?").startswith(
        "A 54-year-old man has chest pain")
    assert conversation_title("") == "Conversation"


def test_save_list_get_update_delete(db):
    first = db.save_assistant_conversation(None, messages=_messages(),
                                           provider="local", model="fake-model")
    second = db.save_assistant_conversation(None, messages=_messages("Plan my week"),
                                            provider="anthropic", model="m2")
    listed = db.list_assistant_conversations()
    assert [r["id"] for r in listed] == [second, first]
    assert listed[1]["title"] == "What is preload?"
    assert listed[1]["model"] == "fake-model" and listed[1]["provider"] == "local"
    assert listed[1]["message_count"] == 4

    more = _messages() + [{"role": "user", "text": "And afterload?"}]
    assert db.save_assistant_conversation(first, messages=more, provider="local",
                                          model="other") == first
    got = db.get_assistant_conversation(first)
    assert got["messages"] == more
    assert got["title"] == "What is preload?", "the title stays the first message"
    assert got["model"] == "other"
    assert [r["id"] for r in db.list_assistant_conversations()][0] == first, (
        "an update moves the conversation to the top")

    assert db.delete_assistant_conversation(first) is True
    assert db.get_assistant_conversation(first) is None
    assert db.delete_assistant_conversation(first) is False


def test_a_conversation_with_no_student_message_is_not_saved(db):
    with pytest.raises(ValidationError):
        db.save_assistant_conversation(None, messages=[{"role": "assistant", "text": "Hi"}])
    assert db.list_assistant_conversations() == []


def test_an_update_to_a_deleted_row_saves_a_new_one(db):
    cid = db.save_assistant_conversation(None, messages=_messages())
    db.delete_assistant_conversation(cid)
    again = db.save_assistant_conversation(cid, messages=_messages())
    assert db.get_assistant_conversation(again) is not None


def test_the_rows_travel_in_an_exported_profile(tmp_path):
    """The table is in the user database, so a ``.wimi`` carries it: export
    one and read the packed database back."""
    import sqlite3
    import zipfile
    from app.profile_archive import build_profile_archive
    from database.master_db import MasterDatabase
    from tests.app._mcp_seed import seed_profile

    master = MasterDatabase(data_dir=tmp_path / "data", error_logger=None)
    try:
        profile = seed_profile(master, "nora")
        user_db = UserDatabase(profile.db_path, profile.user_id, "nora",
                               device_id=master.get_device_id())
        try:
            user_db.save_assistant_conversation(None, messages=_messages())
        finally:
            user_db.close()
        out = tmp_path / "nora.wimi"
        build_profile_archive(master, profile.user_id, out)
        with zipfile.ZipFile(out) as zf:
            name = next(n for n in zf.namelist() if n.endswith(".db"))
            (tmp_path / "x").mkdir()
            zf.extract(name, tmp_path / "x")
        conn = sqlite3.connect(tmp_path / "x" / name)
        try:
            titles = [r[0] for r in conn.execute("SELECT title FROM assistant_conversations")]
        finally:
            conn.close()
        assert titles == ["What is preload?"]
    finally:
        master.close()
