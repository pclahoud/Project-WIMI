"""A change made in Anki, in the proposal store (#1203 Wave 1).

The store half: the registry's narrow no-inverse exception, the refusal of
``apply_proposals`` and ``apply_direct`` for a remote operation, the
in-flight marker and the outcome records, and how Accept-the-rest, batch
undo and a turn's undo hand the Anki rows to their caller. No Anki is
contacted here; ``tests/app/test_assistant_anki_changes.py`` runs the jobs
against the fake.
"""
from __future__ import annotations

import json

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops import Op, RemoteSpec, digest, remote_digest
from database.proposal_test_ops import register_test_ops, unregister_test_ops
from tests._anki_remote_test_ops import (
    register_remote_test_ops, unregister_remote_test_ops,
)

pytestmark = pytest.mark.unit

OBSERVED = {"101": False, "102": False}


@pytest.fixture(autouse=True)
def ops():
    register_test_ops()
    register_remote_test_ops()
    yield
    unregister_remote_test_ops()
    unregister_test_ops()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _suspend(db, batch_id=None, **extra):
    return db.create_proposal(
        "test.anki_suspend",
        {"card_ids": [101, 102], "observed": dict(OBSERVED), "anki_profile": "User 1",
         **extra}, batch_id=batch_id)


def _row(db, pid):
    return dict(db.fetchone("SELECT * FROM assistant_proposals WHERE id = ?", (pid,)))


def _applied(db, pid, result=None):
    db.begin_remote_apply(pid)
    return db.record_remote_outcome(pid, {
        "kind": "applied", "before": OBSERVED,
        "result": result or {"suspended": [101, 102], "failed": [], "partial": False},
        "after_digest": remote_digest({"101": True, "102": True}),
        "anki_profile": "User 1"})


def _spec(**kw):
    base = dict(read=lambda c, p: None, apply=lambda c, p, s: None,
                read_back=lambda c, p, r: None)
    base.update(kw)
    return RemoteSpec(**base)


def _remote_op(name, **kw):
    base = dict(name=name, target_kind="anki_card", title="x",
                validate=lambda db, p: p, describe=lambda db, p: {"fields": []},
                marks=lambda db, p, r: [])
    base.update(kw)
    return Op(**base)


# -- the registry ---------------------------------------------------------------

def test_a_remote_op_with_no_inverse_must_ask_first_every_time():
    """Owner's Q1: allowed, asking first. A predicate that may say no is not
    "every time", so it is refused too."""
    for asks in (False, lambda db, p: True):
        with pytest.raises(ValueError, match="ask the student first"):
            proposal_ops.register(_remote_op("test.r_no_undo", remote=_spec(),
                                             asks_first=asks))
    assert "test.r_no_undo" not in proposal_ops.names()
    proposal_ops.register(_remote_op("test.r_no_undo", remote=_spec(), asks_first=True,
                                     asks_why=proposal_ops.ASK_IRREVERSIBLE))
    try:
        assert proposal_ops.get("test.r_no_undo").remote.inverse is None
    finally:
        proposal_ops.unregister("test.r_no_undo")


def test_a_wimi_op_with_no_inverse_is_still_refused_outright():
    """The exception is for Anki only; asking first does not buy a WIMI
    operation out of #984 decision 12."""
    with pytest.raises(ValueError, match="inverse"):
        proposal_ops.register(Op(
            name="test.w_no_undo", target_kind="x", title="x",
            validate=lambda db, p: p, describe=lambda db, p: {},
            fingerprint=lambda db, p: "", capture=lambda db, p: None,
            apply=lambda db, p, d: None, applied_state=lambda db, p, r: "",
            marks=lambda db, p, r: [], asks_first=True))
    assert "test.w_no_undo" not in proposal_ops.names()


def test_a_remote_spec_needs_read_apply_and_read_back():
    with pytest.raises(ValueError, match="read_back"):
        proposal_ops.register(_remote_op(
            "test.r_half", remote=RemoteSpec(read=lambda c, p: None,
                                             apply=lambda c, p, s: None,
                                             read_back=None),
            asks_first=True))


def test_wimi_tags_are_left_out_of_a_remote_digest():
    """Design 4: one change's tag bookkeeping never turns another stale."""
    plain = {"tags": ["cardio"], "fields": {"Front": "x"}}
    tagged = {"tags": ["cardio", "WIMI::assistant", "WIMI::copied-from-bank"],
              "fields": {"Front": "x"}}
    assert remote_digest(plain) == remote_digest(tagged)
    assert remote_digest(plain) != remote_digest({**plain, "tags": ["renal"]})
    assert remote_digest("cardio WIMI::assistant") == remote_digest("cardio")


# -- filing ---------------------------------------------------------------------

def test_a_remote_change_is_filed_with_the_digest_of_what_was_read(db):
    filed = _suspend(db)
    row = _row(db, filed["proposal_id"])
    assert row["status"] == "pending"
    assert row["fingerprint"] == proposal_ops.stamp(remote_digest(OBSERVED))


def test_a_remote_change_with_nothing_read_is_never_filed(db):
    with pytest.raises(ProposalError, match="read this from Anki"):
        db.create_proposal("test.anki_suspend", {"card_ids": [1]})
    assert db.count_pending_proposals() == 0


def test_no_dependency_crosses_wimi_and_anki(db):
    wimi = db.create_proposal("test.create_source", {"name": "UWorld"})
    with pytest.raises(ProposalError, match="cannot depend on each other"):
        db.create_proposal("test.anki_suspend",
                           {"card_ids": [1], "observed": {}},
                           batch_id=wimi["batch_id"],
                           depends_on_proposal_id=wimi["proposal_id"])
    anki = _suspend(db, batch_id=wimi["batch_id"])
    with pytest.raises(ProposalError, match="cannot depend on each other"):
        db.create_proposal("test.create_source", {"name": "Amboss"},
                           batch_id=wimi["batch_id"],
                           depends_on_proposal_id=anki["proposal_id"])


# -- never applied in the store -------------------------------------------------

def test_apply_proposals_refuses_a_remote_op_and_writes_nothing(db):
    """No Anki write may run inside this transaction on the GUI thread.
    Mutation check: drop the refusal and apply_proposals calls the op's
    absent db apply."""
    wimi = db.create_proposal("test.create_source", {"name": "UWorld"})
    anki = _suspend(db, batch_id=wimi["batch_id"])
    with pytest.raises(ProposalError, match="change in Anki"):
        db.apply_proposals([wimi["proposal_id"], anki["proposal_id"]])
    assert _row(db, wimi["proposal_id"])["status"] == "pending"
    assert _row(db, anki["proposal_id"])["status"] == "pending"


def test_apply_direct_refuses_a_remote_op(db):
    filed = _suspend(db)
    with pytest.raises(ProposalError, match="change in Anki"):
        db.apply_direct(filed["proposal_id"])
    assert _row(db, filed["proposal_id"])["result_json"] is None


def test_the_one_change_undo_refuses_a_remote_op(db):
    filed = _suspend(db)
    _applied(db, filed["proposal_id"])
    with pytest.raises(ProposalError, match="undoes through Anki"):
        db.undo_assistant_proposal(filed["proposal_id"])


# -- the in-flight marker and the outcomes ---------------------------------------

def test_begin_marks_the_row_in_flight_and_keeps_it_pending(db):
    pid = _suspend(db)["proposal_id"]
    begun = db.begin_remote_apply(pid)
    assert begun["payload"]["card_ids"] == [101, 102]
    row = _row(db, pid)
    assert row["status"] == "pending"
    assert "in_flight" in json.loads(row["result_json"])
    assert db.proposal_outcome(pid)["in_flight"] is True
    assert [r["id"] for r in db.in_flight_remote_proposals()] == [pid]
    with pytest.raises(ProposalError, match="being made in Anki already"):
        db.begin_remote_apply(pid)


def test_an_applied_outcome_records_the_change_and_its_marks(db):
    pid = _suspend(db)["proposal_id"]
    out = _applied(db, pid)
    assert out["status"] == "applied"
    row = _row(db, pid)
    assert row["status"] == "applied"
    assert row["applied_fingerprint"] == proposal_ops.stamp(
        remote_digest({"101": True, "102": True}))
    assert json.loads(row["before_json"]) == {"remote": True, "state": OBSERVED,
                                              "anki_profile": "User 1"}
    assert {(m["target_kind"], m["target_id"]) for m in out["marks"]} == {
        ("anki_card", 101), ("anki_card", 102)}
    assert db.in_flight_remote_proposals() == []


@pytest.mark.parametrize("kind", ["stale", "failed"])
def test_a_stale_or_failed_outcome_fails_what_depends_on_it(db, kind):
    first = _suspend(db)
    second = db.create_proposal(
        "test.anki_suspend", {"card_ids": [103], "observed": {"103": False}},
        batch_id=first["batch_id"], depends_on_proposal_id=first["proposal_id"])
    db.begin_remote_apply(first["proposal_id"])
    db.record_remote_outcome(first["proposal_id"], {"kind": kind, "error": "why"})
    assert _row(db, first["proposal_id"])["status"] == kind
    assert _row(db, first["proposal_id"])["error"] == "why"
    assert _row(db, second["proposal_id"])["status"] == "failed"


def test_anki_closed_at_accept_leaves_it_pending_and_says_so(db):
    pid = _suspend(db)["proposal_id"]
    db.begin_remote_apply(pid)
    db.record_remote_outcome(pid, {"kind": "not_sent"})
    row = _row(db, pid)
    assert row["status"] == "pending" and row["result_json"] is None
    assert "Open Anki" in row["error"]
    db.begin_remote_apply(pid)  # and it can be accepted again


def test_an_outcome_for_a_row_no_longer_in_flight_is_ignored(db):
    pid = _suspend(db)["proposal_id"]
    assert db.record_remote_outcome(pid, {"kind": "failed"})["recorded"] is False
    assert _row(db, pid)["status"] == "pending"


def test_a_dependent_change_waits_for_what_it_depends_on(db):
    first = _suspend(db)
    second = db.create_proposal(
        "test.anki_suspend", {"card_ids": [103], "observed": {"103": False}},
        batch_id=first["batch_id"], depends_on_proposal_id=first["proposal_id"])
    with pytest.raises(ProposalError, match="first"):
        db.begin_remote_apply(second["proposal_id"])
    _applied(db, first["proposal_id"])
    db.begin_remote_apply(second["proposal_id"])


def test_direct_never_begins_a_change_that_asks_first(db):
    filed = db.create_proposal("test.anki_delete_notes",
                               {"note_ids": [1], "observed": []})
    with pytest.raises(ProposalError, match="asks the student first"):
        db.begin_remote_apply(filed["proposal_id"], surface="direct")
    db.begin_remote_apply(filed["proposal_id"], surface="asked")


# -- what the cards and marks say ------------------------------------------------

def test_an_irreversible_card_says_it_cannot_be_undone(db):
    filed = db.create_proposal("test.anki_delete_notes",
                               {"note_ids": [1], "observed": []})
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["id"] == filed["proposal_id"]
    assert card["remote"] == "anki" and card["irreversible"] is True
    assert card["warning"] == "This cannot be undone from WIMI."
    assert card["asks_first"] is True


def test_can_undo_on_an_anki_change_is_unknown_never_a_promise(db):
    """#174: whether it can be undone needs Anki, so it is null, and the
    page offers Undo, which checks as it goes."""
    pid = _suspend(db)["proposal_id"]
    _applied(db, pid)
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["can_undo"] is None
    marks = db.get_assistant_marks("anki_card", [101])
    assert marks and marks[0]["can_undo"] is None


def test_an_undo_plan_refuses_an_irreversible_change(db):
    filed = db.create_proposal("test.anki_delete_notes",
                               {"note_ids": [1], "observed": []})
    db.begin_remote_apply(filed["proposal_id"], surface="asked")
    db.record_remote_outcome(filed["proposal_id"], {
        "kind": "applied", "before": [], "result": {"deleted": [1]},
        "after_digest": digest("x"), "anki_profile": None})
    with pytest.raises(ProposalError, match="cannot be undone from WIMI"):
        db.remote_undo_plan(filed["proposal_id"])


def test_an_undo_records_and_a_changed_one_clears_the_marks(db):
    pid = _suspend(db)["proposal_id"]
    _applied(db, pid)
    db.record_remote_undo(pid, {"kind": "changed", "error": "changed since"})
    row = _row(db, pid)
    assert row["status"] == "applied" and row["error"] == "changed since"
    assert db.get_assistant_marks("anki_card", [101, 102]) == []
    db.record_remote_undo(pid, {"kind": "undone"})
    assert _row(db, pid)["status"] == "undone"


# -- the Accept and Undo paths hand Anki rows to their caller ----------------------

def test_accept_the_rest_applies_wimi_and_returns_anki_rows(db):
    wimi = db.create_proposal("test.create_source", {"name": "UWorld"})
    anki = _suspend(db, batch_id=wimi["batch_id"])
    out = db.accept_rest_of_batch(wimi["batch_id"])
    assert out["applied"] == [wimi["proposal_id"]]
    assert out["remote"] == [anki["proposal_id"]]
    assert out["waiting"] == []
    assert _row(db, anki["proposal_id"])["status"] == "pending"


def test_batch_undo_undoes_wimi_and_returns_anki_rows(db):
    wimi = db.create_proposal("test.create_source", {"name": "UWorld"})
    db.apply_proposals([wimi["proposal_id"]])
    anki = _suspend(db, batch_id=wimi["batch_id"])
    _applied(db, anki["proposal_id"])
    gone = db.create_proposal("test.anki_delete_notes",
                              {"note_ids": [1], "observed": []},
                              batch_id=wimi["batch_id"])
    db.begin_remote_apply(gone["proposal_id"], surface="asked")
    db.record_remote_outcome(gone["proposal_id"], {
        "kind": "applied", "before": [], "result": {"deleted": [1]},
        "after_digest": digest("x"), "anki_profile": None})
    out = db.undo_assistant_batch(wimi["batch_id"])
    assert out["undone"] == [wimi["proposal_id"]]
    assert out["remote"] == [anki["proposal_id"]]
    assert [s["id"] for s in out["skipped"]] == [gone["proposal_id"]]
    assert out["message"].startswith("Undid 1 change in WIMI.")
    assert _row(db, anki["proposal_id"])["status"] == "applied"


def test_a_batch_of_anki_changes_only_is_not_refused_as_nothing_undone(db):
    anki = _suspend(db)
    _applied(db, anki["proposal_id"])
    out = db.undo_assistant_batch(anki["batch_id"])
    assert out["undone"] == [] and out["remote"] == [anki["proposal_id"]]


def test_a_turn_undo_leaves_anki_rows_to_the_caller(db):
    wimi = db.create_proposal("test.create_source", {"name": "UWorld"})
    db.apply_proposals([wimi["proposal_id"]])
    anki = _suspend(db, batch_id=wimi["batch_id"])
    _applied(db, anki["proposal_id"])
    out = db.undo_assistant_turn([wimi["proposal_id"], anki["proposal_id"]])
    assert out["undone"] == [wimi["proposal_id"]]
    assert out["remote"] == [anki["proposal_id"]]
