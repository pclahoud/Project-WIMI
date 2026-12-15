"""Why a change asks first, and what the dialog over the page says (#1240).

The dialog WIMI opens over the page when an assistant's change asks first
read *The assistant asks to remove this* for every such change. Since #1203
several Anki changes that remove nothing ask first too: more than 50 cards
or notes, deck options other decks share, card text from an app WIMI cannot
see, and a change WIMI cannot undo. Each operation now says why it asks
(``Op.asks_why``), and the card carries the dialog's heading as ``ask``.
"""
from __future__ import annotations

import pytest

from database import UserDatabase, proposal_ops
from database.proposal_ops import (
    ASK_HEADINGS, ASK_IRREVERSIBLE, ASK_LARGE, ASK_REMOVAL, ASK_SHARED_PRESET,
    ASK_UNCHECKED_TEXT, Op, RemoteSpec,
)

pytestmark = pytest.mark.unit

#: Every built-in operation that may ask first, and why. A new one has to be
#: added here, so its heading is a decision rather than a default.
EXPECTED = {
    "anki.add_notes": "callable",
    "anki.create_note_type_without_undo": ASK_IRREVERSIBLE,
    "anki.delete_deck": ASK_REMOVAL,
    "anki.delete_media_file": ASK_REMOVAL,
    "anki.delete_note_type": ASK_REMOVAL,
    "anki.delete_notes": ASK_REMOVAL,
    "anki.edit_note_type": ASK_LARGE,
    "anki.forget_cards": ASK_IRREVERSIBLE,
    "anki.move_cards": ASK_LARGE,
    "anki.relearn_cards": ASK_IRREVERSIBLE,
    "anki.remove_note_type_part": ASK_REMOVAL,
    "anki.set_deck_options": ASK_SHARED_PRESET,
    "anki.set_deck_options_rescheduling": ASK_IRREVERSIBLE,
    "anki.set_due_date": ASK_IRREVERSIBLE,
    "anki.set_ease_factors": ASK_IRREVERSIBLE,
    "anki.suspend_cards": ASK_LARGE,
    "anki.tag_notes": ASK_LARGE,
    "anki.unsuspend_cards": ASK_LARGE,
    "anki.update_note": ASK_UNCHECKED_TEXT,
    # WIMI's own changes that ask first are all removals (#1117 decision 6).
    "bank.category_subjects": None,
    "error_types.remove_from_exam": None,
    "import.subjects": None,
    "levels.remove": None,
    "note.delete": None,
    "note.detach": None,
    "plans.remove_planned_session": None,
    "subject.archive": None,
    "subject.move": None,
    "subject.remove_parent": None,
}


@pytest.fixture(scope="module", autouse=True)
def _builtin():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _why_of(op):
    return "callable" if callable(op.asks_why) else op.asks_why


def test_every_op_that_asks_first_says_why():
    asking = {n: _why_of(proposal_ops.get(n)) for n in proposal_ops.names()
              if proposal_ops.get(n).asks_first is not False
              and not proposal_ops.get(n).test_only}
    assert asking == EXPECTED


def test_only_a_removal_is_titled_as_one():
    assert ASK_HEADINGS[ASK_REMOVAL]["title"] == "The assistant asks to remove this"
    for kind, heading in ASK_HEADINGS.items():
        if kind == ASK_REMOVAL:
            continue
        words = (heading["title"] + " " + heading["intro"]).lower()
        assert "remove" not in words, (kind, heading)
        assert heading["intro"].endswith("The assistant waits for your answer."), kind


def _card(db, pid):
    for batch in db.list_assistant_batches():
        for card in batch["proposals"]:
            if card["id"] == pid:
                return card
    raise AssertionError(f"no card {pid}")


def _suspend(db, n):
    ids = list(range(1001, 1001 + n))
    observed = {str(c): {"suspended": False, "note": c} for c in ids}
    return db.create_proposal("anki.suspend_cards",
                              {"card_ids": ids, "observed": observed})["proposal_id"]


def test_suspending_51_cards_asks_as_a_large_change_not_a_removal(db):
    """The issue's reproduction: 51 cards suspended."""
    card = _card(db, _suspend(db, 51))
    assert card["asks_first"] is True
    assert card["ask"]["kind"] == ASK_LARGE
    assert card["ask"]["title"] == "The assistant asks to make a large change"
    assert "remove" not in card["ask"]["title"]


def test_a_change_that_does_not_ask_carries_no_heading(db):
    card = _card(db, _suspend(db, 50))
    assert card["asks_first"] is False
    assert "ask" not in card


def test_a_removal_keeps_the_removal_heading(db):
    pid = db.create_proposal("anki.delete_notes",
                             {"note_ids": [7], "observed": {"7": {"model": "Basic", "cards": 1, "first": "x"}}})
    card = _card(db, pid["proposal_id"])
    assert card["asks_first"] is True
    assert card["ask"] == {"kind": ASK_REMOVAL, **ASK_HEADINGS[ASK_REMOVAL]}


def test_add_notes_asks_for_the_reason_it_asks():
    op = proposal_ops.get("anki.add_notes")
    many = {"notes": [{"deck": "D", "model": "Basic", "fields": {}}] * 51}
    assert proposal_ops.op_asks_why(op, None, many) == ASK_LARGE
    unchecked = {"notes": [{"deck": "D", "model": "Basic", "fields": {"Front": "x"}}],
                 "words": "unverified"}
    assert proposal_ops.op_asks_first(op, None, unchecked)
    assert proposal_ops.op_asks_why(op, None, unchecked) == ASK_UNCHECKED_TEXT
    # Both reasons at once: unchecked text names the dialog.
    both = {"notes": unchecked["notes"] * 51, "words": "unverified"}
    assert proposal_ops.op_asks_why(op, None, both) == ASK_UNCHECKED_TEXT


def test_an_unknown_kind_reads_as_a_removal():
    assert proposal_ops.ask_heading("nonsense")["kind"] == ASK_REMOVAL


def _spec():
    return RemoteSpec(read=lambda c, p: None, apply=lambda c, p, s: None,
                      read_back=lambda c, p, r: None)


def _remote(name, **kw):
    return Op(name=name, target_kind="anki_card", title="x",
              validate=lambda db, p: p, describe=lambda db, p: {"fields": []},
              marks=lambda db, p, r: [], remote=_spec(), **kw)


def test_a_remote_op_that_may_ask_first_must_say_why():
    with pytest.raises(ValueError, match="asks_why"):
        proposal_ops.register(_remote("test.r_why", asks_first=True))
    assert "test.r_why" not in proposal_ops.names()


def test_asks_why_must_be_a_known_kind():
    with pytest.raises(ValueError, match="asks_why"):
        proposal_ops.register(_remote("test.r_why", asks_first=True, asks_why="big"))
    assert "test.r_why" not in proposal_ops.names()
