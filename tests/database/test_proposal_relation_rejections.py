"""#1007 Wave 1: an assistant's relation proposal respects m027.

A pair the student marked *Never related* (``not_related``) is refused when
the assistant files it, and a proposal filed before such a rejection can
only be rejected. Rejecting a relation card as *Never related* records the
m027 row in the same transaction as the reject.

Direction and type count exactly as m027 counts them, because the lookup
is ``is_relation_rejected``, the function m027's writer canonicalises with:
an asymmetric type is directional, a symmetric one is one pair whichever
end it is named from, and a ``misread`` rejection, which belongs to one
entry's text, never blocks a proposal that has no entry.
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
    types = db.get_relation_types(out["exam"].id)
    out["asym"] = next(t for t in types if not t["is_symmetric"])
    out["sym"] = next(t for t in types if t["is_symmetric"])
    return out


def _relation(s, a="htn", b="chf", type_key="asym", reason="Pressure overload"):
    payload = {"from_subject_id": s[a].id, "to_subject_id": s[b].id, "reason": reason}
    if type_key is not None:
        payload["relation_type_id"] = s[type_key]["id"]
    return payload


def _never(db, s, a="htn", b="chf", type_key="asym"):
    return db.record_relation_rejection(
        s[a].id, s[b].id, kind="not_related",
        relation_type_id=s[type_key]["id"] if type_key else None)


def test_filing_a_never_related_pair_is_refused_with_a_sentence(db, s):
    _never(db, s)
    with pytest.raises(ProposalError) as exc:
        db.create_proposal("relation.create", _relation(s))
    message = str(exc.value)
    assert "never related" in message and "HTN" in message and "CHF" in message
    assert "list_relation_rejections" in message
    assert db.fetchone("SELECT 1 FROM assistant_proposals") is None


def test_a_rejection_after_filing_leaves_the_card_reject_only(db, s):
    filed = db.create_proposal("relation.create", _relation(s))
    _never(db, s)
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["target_gone"] is True
    assert "never related" in card["sentence"]
    assert "reject_scopes" not in card
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT 1 FROM subject_relations") is None
    status = db.fetchone("SELECT status FROM assistant_proposals")["status"]
    assert status == "stale"


def test_accept_the_rest_leaves_a_later_rejected_pair_out(db, s):
    filed = db.create_proposal("relation.create", _relation(s))
    db.create_proposal("relation.create", _relation(s, b="renal"),
                       batch_id=filed["batch_id"])
    _never(db, s)
    outcome = db.accept_rest_of_batch(filed["batch_id"])
    assert len(outcome["applied"]) == 1
    assert [x["id"] for x in outcome["stale"]] == [filed["proposal_id"]]
    pairs = {(r["from_subject_id"], r["to_subject_id"])
             for r in db.fetchall("SELECT * FROM subject_relations")}
    assert pairs == {(s["htn"].id, s["renal"].id)}


def test_an_asymmetric_rejection_is_directional(db, s):
    _never(db, s, a="htn", b="chf")
    # The other direction is a different claim, and stays proposable.
    db.create_proposal("relation.create", _relation(s, a="chf", b="htn"))


def test_a_rejection_is_per_type(db, s):
    _never(db, s, type_key="asym")
    db.create_proposal("relation.create", _relation(s, type_key="sym"))
    db.create_proposal("relation.create", _relation(s, type_key=None))


def test_a_symmetric_rejection_blocks_both_ends(db, s):
    _never(db, s, a="chf", b="htn", type_key="sym")  # stored in canonical order
    for a, b in (("htn", "chf"), ("chf", "htn")):
        with pytest.raises(ProposalError, match="never related"):
            db.create_proposal("relation.create", _relation(s, a=a, b=b, type_key="sym"))


def test_an_untyped_rejection_blocks_an_untyped_proposal(db, s):
    _never(db, s, type_key=None)
    with pytest.raises(ProposalError, match="never related"):
        db.create_proposal("relation.create", _relation(s, type_key=None))


def test_a_misread_on_some_entry_does_not_block_an_assistant(db, s):
    entry = db.create_question_entry(review_session_id=s["session"].id, user_answer="A",
                                     correct_answer="B", primary_subject_ids=[s["chf"].id])
    db.record_relation_rejection(s["htn"].id, s["chf"].id, kind="misread",
                                 relation_type_id=s["asym"]["id"],
                                 source_entry_id=entry.id)
    filed = db.create_proposal("relation.create", _relation(s))
    db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT COUNT(*) AS n FROM subject_relations")["n"] == 1


def test_an_open_card_offers_never_related(db, s):
    db.create_proposal("relation.create", _relation(s))
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["reject_scopes"] == ["not_related"]
    assert not card.get("target_gone")


def test_a_proposal_filed_before_1007_keeps_its_fingerprint(db, s):
    """No rejection: the fingerprint digests exactly what it did before, so
    pending proposals in a student's profile do not all go out of date."""
    from database.proposal_ops import digest, stamp
    from database.proposal_ops_subjects import _node_state
    filed = db.create_proposal("relation.create", _relation(s))
    stored = db.fetchone("SELECT fingerprint FROM assistant_proposals")["fingerprint"]
    # Stored with its digest version since #1170; a bare one filed before
    # that is still compared the old way (test_proposal_digest_versions.py).
    assert filed and stored == stamp(digest("relation", None, _node_state(db, s["htn"].id),
                                            _node_state(db, s["chf"].id)))


# -- rejecting with a scope ---------------------------------------------------

def _rejections(db):
    return [(r["from_subject_id"], r["to_subject_id"], r["relation_type_id"], r["kind"],
             r["source_entry_id"])
            for r in db.fetchall("SELECT * FROM subject_relation_rejections")]


def test_a_plain_reject_records_nothing(db, s):
    filed = db.create_proposal("relation.create", _relation(s))
    out = db.reject_proposal(filed["proposal_id"])
    assert out["never_related"] is False
    assert _rejections(db) == []


def test_never_related_records_the_pair_and_refuses_it_next_time(db, s):
    filed = db.create_proposal("relation.create", _relation(s))
    out = db.reject_proposal(filed["proposal_id"], "nope", scope="not_related")
    assert out["never_related"] is True and out["rejection_id"]
    assert _rejections(db) == [(s["htn"].id, s["chf"].id, s["asym"]["id"],
                                "not_related", None)]
    with pytest.raises(ProposalError, match="never related"):
        db.create_proposal("relation.create", _relation(s))


def test_never_related_on_a_symmetric_type_is_stored_canonically(db, s):
    filed = db.create_proposal("relation.create",
                               _relation(s, a="chf", b="htn", type_key="sym"))
    db.reject_proposal(filed["proposal_id"], scope="not_related")
    low, high = sorted((s["htn"].id, s["chf"].id))
    assert _rejections(db) == [(low, high, s["sym"]["id"], "not_related", None)]


def test_never_related_twice_writes_one_row(db, s):
    first = db.create_proposal("relation.create", _relation(s))
    second = db.create_proposal("relation.create", _relation(s, reason="again"))
    db.reject_proposal(first["proposal_id"], scope="not_related")
    db.reject_proposal(second["proposal_id"], scope="not_related")
    assert len(_rejections(db)) == 1


def test_a_scope_is_refused_on_any_other_operation(db, s):
    filed = db.create_proposal("subject.rename", {"subject_id": s["chf"].id,
                                                  "name": "Heart failure"})
    with pytest.raises(ProposalError, match="can only be rejected"):
        db.reject_proposal(filed["proposal_id"], scope="not_related")
    assert db.fetchone("SELECT status FROM assistant_proposals")["status"] == "pending"


def test_misread_is_not_a_scope_here(db, s):
    filed = db.create_proposal("relation.create", _relation(s))
    with pytest.raises(ProposalError):
        db.reject_proposal(filed["proposal_id"], scope="misread")
    assert _rejections(db) == []


def test_a_failure_after_both_writes_rolls_both_back(db, s, monkeypatch):
    filed = db.create_proposal("relation.create", _relation(s))

    def boom(*_a, **_k):
        raise RuntimeError("after both writes")
    monkeypatch.setattr(db, "_fail_dependents", boom)
    with pytest.raises(RuntimeError):
        db.reject_proposal(filed["proposal_id"], scope="not_related")
    assert _rejections(db) == []
    assert db.fetchone("SELECT status FROM assistant_proposals")["status"] == "pending"
