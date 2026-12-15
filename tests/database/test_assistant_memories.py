"""The assistant's memory store (#1089, m054).

Owner, 2026-11-21: memories per question bank, per exam and general, in the
profile's SQLite file so they travel in a ``.wimi``. Default taken for the
open part: saved automatically, every one listed and editable or deletable
by the student, never a secret or key. These pin the store's rules.
"""
from __future__ import annotations

import pytest

from database import UserDatabase
from database.domains.assistant_memories import (
    MAX_PER_SCOPE, MAX_TEXT_CHARS, secret_reason,
)
from database.exceptions import ValidationError

pytestmark = pytest.mark.unit


@pytest.fixture
def db(tmp_path):
    d = UserDatabase(tmp_path / "u.db", 1, "nora")
    yield d
    d.close()


@pytest.fixture
def world(db):
    exam = db.create_exam_context(exam_name="Step 1", hierarchy_levels=["System"])
    other = db.create_exam_context(exam_name="Step 2", hierarchy_levels=["System"])
    bank = db.create_question_source(source_name="AMBOSS", url="https://www.amboss.com/us")
    uworld = db.create_question_source(source_name="UWorld", url="uworld.com")
    return {"db": db, "exam": exam.id, "other": other.id,
            "bank": bank.id, "uworld": uworld.id}


def test_three_scopes_each_naming_what_it_needs(world):
    db = world["db"]
    g = db.add_assistant_memory("general", "Answer in short bullets.")
    e = db.add_assistant_memory("exam", "Blocks are 40 questions.", exam_id=world["exam"])
    b = db.add_assistant_memory("bank", "Correct is the third column.", bank_id=world["bank"])
    assert (g["scope"], g["question_source_id"], g["exam_context_id"]) == ("general", None, None)
    assert (e["exam_context_id"], e["exam_name"]) == (world["exam"], "Step 1")
    assert (b["question_source_id"], b["bank_name"]) == (world["bank"], "AMBOSS")
    assert [m["scope"] for m in db.list_assistant_memories()] == ["general", "exam", "bank"]
    got = db.assistant_memories_for(exam_id=world["exam"], bank_id=world["bank"])
    assert [len(got[k]) for k in ("general", "exam", "bank")] == [1, 1, 1]
    # Another exam, another bank: only the general memory.
    got = db.assistant_memories_for(exam_id=world["other"], bank_id=world["uworld"])
    assert [len(got[k]) for k in ("general", "exam", "bank")] == [1, 0, 0]


@pytest.mark.parametrize("scope, kwargs", [
    ("subject", {}),
    ("general", {"exam_id": 1}),
    ("bank", {}),
    ("bank", {"bank_id": 999}),
    ("bank", {"bank_id": 1, "exam_id": 1}),
    ("exam", {}),
    ("exam", {"exam_id": 999}),
    ("exam", {"exam_id": 1, "bank_id": 1}),
])
def test_a_scope_naming_the_wrong_thing_is_refused_with_a_sentence(world, scope, kwargs):
    with pytest.raises(ValidationError) as exc:
        world["db"].add_assistant_memory(scope, "note", **kwargs)
    assert str(exc.value).endswith(".")
    assert not world["db"].list_assistant_memories()


def test_a_soft_deleted_bank_takes_no_new_memory(world):
    db = world["db"]
    db.delete_question_source(world["bank"])
    with pytest.raises(ValidationError):
        db.add_assistant_memory("bank", "x", bank_id=world["bank"])


def test_the_text_cap_and_the_per_scope_cap(world):
    db = world["db"]
    db.add_assistant_memory("general", "y" * MAX_TEXT_CHARS)
    with pytest.raises(ValidationError, match="at most 500"):
        db.add_assistant_memory("general", "z" * (MAX_TEXT_CHARS + 1))
    for i in range(MAX_PER_SCOPE - 1):
        db.add_assistant_memory("general", f"note number {i}")
    with pytest.raises(ValidationError, match="already 20 memories in general"):
        db.add_assistant_memory("general", "one too many")
    # The cap is per scope: a bank still has room.
    db.add_assistant_memory("bank", "fine", bank_id=world["bank"])
    with pytest.raises(ValidationError):
        db.add_assistant_memory("general", "   ")


def test_the_same_text_twice_is_one_memory(world):
    db = world["db"]
    first = db.add_assistant_memory("bank", "Correct is column 3.", bank_id=world["bank"])
    again = db.add_assistant_memory("bank", "correct is  column 3.", bank_id=world["bank"])
    assert again["duplicate"] is True and again["id"] == first["id"]
    # The same words for another bank are another memory.
    other = db.add_assistant_memory("bank", "Correct is column 3.", bank_id=world["uworld"])
    assert other["duplicate"] is False and other["id"] != first["id"]


SECRETS = [
    "password: hunter2!",
    "The student's AMBOSS password is Tr0ub4dor",
    "api key = sk-proj-abcdefghijklmnopqrstuvwx",
    "sk-ant-api03-abcdefghijklmnopqrstuvwxyz",
    "AKIAABCDEFGHIJKLMNOP",
    "ghp_abcdefghijklmnopqrstuvwxyz0123",
    "Authorization: Bearer abcdefghijklmnop1234",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.abc123def",
    "token: 9f8e7d6c5b4a",
    "-----BEGIN RSA PRIVATE KEY-----",
    "session cookie 4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e",
]

PLAIN = [
    "AMBOSS results: Correct/Incorrect is the third column.",
    "Open the Explanation tab, then read_bank_page.",
    "The login button is at the top right; the student signs in themselves.",
    "Results live at https://next.amboss.com/us/sessions/history/overview-page",
    "Question ids look like 0A1b2C; never more than eight characters.",
    "The password field is on the second step of sign-in; never type into it.",
]


@pytest.mark.parametrize("text", SECRETS)
def test_anything_that_looks_like_a_secret_is_refused(world, text):
    assert secret_reason(text)
    with pytest.raises(ValidationError, match="key, password or token"):
        world["db"].add_assistant_memory("general", text)
    assert not world["db"].list_assistant_memories()


@pytest.mark.parametrize("text", PLAIN)
def test_ordinary_notes_are_not_mistaken_for_secrets(world, text):
    assert secret_reason(text) is None
    world["db"].add_assistant_memory("general", text)


def test_an_edit_keeps_the_scope_and_meets_the_same_rules(world):
    db = world["db"]
    m = db.add_assistant_memory("exam", "Blocks are 40.", exam_id=world["exam"])
    edited = db.update_assistant_memory(m["id"], "Blocks are 40, timed.")
    assert (edited["text"], edited["scope"], edited["exam_context_id"]) == (
        "Blocks are 40, timed.", "exam", world["exam"])
    with pytest.raises(ValidationError):
        db.update_assistant_memory(m["id"], "password: hunter22")
    with pytest.raises(ValidationError):
        db.update_assistant_memory(m["id"], "x" * 501)
    with pytest.raises(ValidationError):
        db.update_assistant_memory(9999, "anything")
    assert db.get_assistant_memory(m["id"])["text"] == "Blocks are 40, timed."


def test_delete_returns_the_row_once(world):
    db = world["db"]
    m = db.add_assistant_memory("general", "Short answers.")
    assert db.delete_assistant_memory(m["id"])["text"] == "Short answers."
    assert db.delete_assistant_memory(m["id"]) is None
    assert db.list_assistant_memories() == []


def test_a_permanent_exam_delete_takes_its_memories_and_no_other(world):
    db = world["db"]
    db.add_assistant_memory("exam", "gone with it", exam_id=world["exam"])
    db.add_assistant_memory("exam", "stays", exam_id=world["other"])
    db.add_assistant_memory("general", "stays too")
    db.execute("UPDATE exam_contexts SET is_active = 0 WHERE id = ?", (world["exam"],))
    db.conn.commit()
    db.hard_delete_exam_context(world["exam"])
    assert sorted(m["text"] for m in db.list_assistant_memories()) == ["stays", "stays too"]


def test_last_used_is_recorded_at_most_once_a_day(world):
    db = world["db"]
    m = db.add_assistant_memory("general", "Short answers.")
    assert db.touch_assistant_memories([m["id"]]) == 1
    first = db.get_assistant_memory(m["id"])["last_used_at"]
    assert first
    assert db.touch_assistant_memories([m["id"]]) == 0  # not again today
    db.execute("UPDATE assistant_memories SET last_used_at = datetime('now', '-2 days')")
    db.conn.commit()
    assert db.touch_assistant_memories([m["id"]]) == 1
    assert db.touch_assistant_memories([]) == 0


@pytest.mark.parametrize("url, expected", [
    ("https://www.amboss.com/us/questions", "AMBOSS"),
    ("https://next.amboss.com/us", "AMBOSS"),
    ("https://apps.uworld.com/courseapp", "UWorld"),
    ("https://example.org/", None),
    ("about:blank", None),
    ("", None),
])
def test_the_pane_page_names_its_bank_by_site(world, url, expected):
    found = world["db"].assistant_bank_for_url(url)
    assert (found or {}).get("name") == expected


def test_the_rows_travel_in_an_exported_profile(tmp_path):
    """The table is in the user database, so a ``.wimi`` carries it, with
    the bank and exam it points at."""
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
            user_db.add_assistant_memory("general", "Short answers.")
            user_db.add_assistant_memory("exam", "Blocks are 40.", exam_id=profile.exam_id)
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
            rows = conn.execute("SELECT scope, exam_context_id, text FROM assistant_memories"
                                " ORDER BY id").fetchall()
        finally:
            conn.close()
        assert rows == [("general", None, "Short answers."),
                        ("exam", profile.exam_id, "Blocks are 40.")]
    finally:
        master.close()


# -- a memory waiting for the student's answer (#1117 Wave 0, m056) ------------

def test_a_pending_memory_is_kept_but_never_in_use(world):
    db = world["db"]
    db.add_assistant_memory("general", "In use.")
    p = db.add_assistant_memory("general", "Waiting.", pending=True)
    assert p["status"] == "pending"
    assert [m["text"] for m in db.list_assistant_memories()] == ["In use."]
    assert [m["text"] for m in db.assistant_memories_for()["general"]] == ["In use."]
    assert [m["text"] for m in db.list_pending_assistant_memories()] == ["Waiting."]
    assert {m["text"] for m in db.list_assistant_memories(include_pending=True)} == {
        "In use.", "Waiting."}
    assert db.get_assistant_memory(p["id"], active_only=True) is None


def test_allow_makes_it_active_and_dont_deletes_it(world):
    db = world["db"]
    a = db.add_assistant_memory("general", "Allow me.", pending=True)
    d = db.add_assistant_memory("general", "Not me.", pending=True)
    assert db.resolve_assistant_memory(a["id"], True)["outcome"] == "saved"
    assert db.resolve_assistant_memory(d["id"], False)["outcome"] == "discarded"
    assert [m["text"] for m in db.list_assistant_memories()] == ["Allow me."]
    assert db.list_pending_assistant_memories() == []
    # Answered: nothing is waiting any more.
    assert db.resolve_assistant_memory(a["id"], False) is None
    assert db.get_assistant_memory(a["id"])["status"] == "active"


def test_an_edit_waits_beside_the_text_in_use(world):
    db = world["db"]
    m = db.add_assistant_memory("general", "Old.")
    staged = db.stage_assistant_memory_update(m["id"], "New.")
    assert (staged["text"], staged["pending_text"], staged["status"]) == ("Old.", "New.", "active")
    assert [x["text"] for x in db.assistant_memories_for()["general"]] == ["Old."]
    # An answer about text the student was not shown changes nothing.
    assert db.resolve_assistant_memory(m["id"], True, expect_text="Other.") is None
    assert db.resolve_assistant_memory(m["id"], True, expect_text="New.")["outcome"] == "changed"
    row = db.get_assistant_memory(m["id"])
    assert (row["text"], row["pending_text"]) == ("New.", None)
    db.stage_assistant_memory_update(m["id"], "Newer.")
    assert db.resolve_assistant_memory(m["id"], False)["outcome"] == "kept_old"
    assert db.get_assistant_memory(m["id"])["text"] == "New."


def test_the_same_text_waiting_is_one_memory_and_counts_against_the_cap(world):
    db = world["db"]
    a = db.add_assistant_memory("general", "Same.", pending=True)
    b = db.add_assistant_memory("general", "same.", pending=True)
    assert a["id"] == b["id"]
    for n in range(MAX_PER_SCOPE - 1):
        db.add_assistant_memory("general", f"Note {n}.")
    with pytest.raises(ValidationError):
        db.add_assistant_memory("general", "One too many.")
    # Writing the waiting text by hand puts that memory in use.
    c = db.add_assistant_memory("general", "Same.")
    assert c["id"] == a["id"] and c["status"] == "active"


def test_an_edit_of_a_pending_memory_is_refused(world):
    db = world["db"]
    p = db.add_assistant_memory("general", "Waiting.", pending=True)
    with pytest.raises(ValidationError):
        db.stage_assistant_memory_update(p["id"], "Changed.")
