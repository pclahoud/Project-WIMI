"""#1007 Wave 1: ``rejectProposal`` carries a relation card's scope.

``{"scope": "not_related"}`` rejects the proposal and records the pair as
Never related in m027, in one transaction: if anything fails after both
writes, neither is kept, and the slot answers ``success=false``.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from database import UserDatabase
from database.proposal_ops_content import register_all

from tests.database._content_proposals import seed

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def ops():
    register_all()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "b.db", 1, "bea")
    yield database
    database.close()


@pytest.fixture
def filed(db):
    s = seed(db)
    causes = next(t for t in db.get_relation_types(s["exam"].id) if not t["is_symmetric"])
    out = db.create_proposal("relation.create", {
        "from_subject_id": s["htn"].id, "to_subject_id": s["chf"].id,
        "relation_type_id": causes["id"], "reason": "Pressure overload"})
    return {**s, "proposal_id": out["proposal_id"], "type_id": causes["id"]}


@pytest.fixture
def bridge(db):
    return DatabaseBridge(master_db=None, user_db=db)


def _reject(bridge, **params):
    return json.loads(bridge.rejectProposal(json.dumps(params)))


def _rejections(db):
    return [dict(r) for r in db.fetchall(
        "SELECT from_subject_id, to_subject_id, relation_type_id, kind"
        " FROM subject_relation_rejections")]


def _status(db):
    return db.fetchone("SELECT status FROM assistant_proposals")["status"]


def test_never_related_records_the_pair_with_the_reject(bridge, db, filed):
    out = _reject(bridge, id=filed["proposal_id"], note=None, scope="not_related")
    assert out["success"] is True and out["data"]["never_related"] is True
    assert _status(db) == "rejected"
    assert _rejections(db) == [{"from_subject_id": filed["htn"].id,
                                "to_subject_id": filed["chf"].id,
                                "relation_type_id": filed["type_id"],
                                "kind": "not_related"}]


def test_no_scope_records_nothing(bridge, db, filed):
    out = _reject(bridge, id=filed["proposal_id"], note="no")
    assert out["success"] is True and out["data"]["never_related"] is False
    assert _status(db) == "rejected" and _rejections(db) == []


def test_a_failure_after_both_writes_rolls_both_back(bridge, db, filed, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("after both writes")
    monkeypatch.setattr(db, "_fail_dependents", boom)
    out = _reject(bridge, id=filed["proposal_id"], scope="not_related")
    assert out["success"] is False
    assert _status(db) == "pending" and _rejections(db) == []


def test_a_failing_rejection_write_rolls_the_reject_back(bridge, db, filed, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("m027 write failed")
    monkeypatch.setattr(db, "record_relation_rejection", boom)
    out = _reject(bridge, id=filed["proposal_id"], scope="not_related")
    assert out["success"] is False
    assert _status(db) == "pending" and _rejections(db) == []
