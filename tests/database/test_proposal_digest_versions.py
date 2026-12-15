"""#1170: stored proposal digests carry a version, and each is compared the
way it was taken.

``_node_state`` (the subject operations' digest of a subject) took
``tuple()`` over the dicts ``fetchall`` returns, which is the column NAMES,
so it never saw a primary flag or a weight move. Version 2 digests the
values. Digests stored before #1170 are bare (version 1) and are still
recomputed the old way, so no change already made loses its Undo and no
pending one goes stale on update (owner, on PR #1172: "Versioned fix").

Each test names the mutant it kills.
"""
from __future__ import annotations

import json

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError
from database.proposal_ops import digest
from database.proposal_ops_content import register_all
from database.proposal_ops_subjects import _node_state
from database.proposal_ops_subjects import subject_row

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
    return seed(db)


def _under_version(version, compute):
    token = proposal_ops._reading_version.set(version)
    try:
        return compute()
    finally:
        proposal_ops._reading_version.reset(token)


def _pre_1170_node_state(db, sid):
    """``_node_state`` exactly as it was written before #1170, copied here
    so version 1 is checked against the code that stored real digests."""
    row = subject_row(db, sid, active=False)
    edges = [tuple(r) for r in db.fetchall(
        "SELECT id, parent_id, is_primary, relative_weight FROM subject_edges"
        " WHERE child_id = ? OR parent_id = ? ORDER BY id", (sid, sid))]
    tagged = db.fetchone("SELECT COUNT(*) AS n FROM entry_subject_mappings"
                         " WHERE subject_node_id = ?", (sid,))["n"]
    return digest("subject", dict(row) if row else None, edges, tagged)


def _row(db, pid):
    return db.fetchone("SELECT * FROM assistant_proposals WHERE id = ?", (pid,))


def _move_htn_off_renal(db, s):
    """HTN: Cardio primary, Renal secondary; move it off Renal to CHF."""
    filed = db.create_proposal("subject.move", {"subject_id": s["htn"].id,
                                                "new_parent_id": s["chf"].id,
                                                "from_parent_id": s["renal"].id})
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    return filed["proposal_id"]


def _chf_edge(db, s):
    return db.fetchone("SELECT id FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                       (s["chf"].id, s["htn"].id))["id"]


# -- the stored form -------------------------------------------------------------

def test_version_1_is_the_pre_1170_digest_byte_for_byte(db, s):
    """Kills any change to the version-1 branch of ``_node_state``: a
    digest stored before #1170 would stop matching, and Undo would go."""
    for sid in (s["htn"].id, s["cardio"].id, s["chf"].id):
        assert _under_version(1, lambda: _node_state(db, sid)) == _pre_1170_node_state(db, sid)
    assert _node_state(db, s["htn"].id) != _pre_1170_node_state(db, s["htn"].id)


def test_new_digests_are_stored_with_their_version(db, s):
    pid = _move_htn_off_renal(db, s)
    row = _row(db, pid)
    assert row["fingerprint"].startswith("v2:")
    assert row["applied_fingerprint"].startswith("v2:")


def test_a_stored_digest_is_read_with_its_version():
    assert proposal_ops.stored_version("abc") == (1, "abc")
    assert proposal_ops.stored_version("v2:abc") == (2, "abc")
    assert proposal_ops.state_matches(None, lambda: "abc") is False
    seen = []
    proposal_ops.state_matches("abc", lambda: seen.append(proposal_ops.digest_version()) or "")
    proposal_ops.state_matches("v2:abc", lambda: seen.append(proposal_ops.digest_version()) or "")
    assert seen == [1, 2]
    assert proposal_ops.digest_version() == proposal_ops.DIGEST_VERSION


# -- old-style digests keep working ------------------------------------------------

def test_an_old_style_applied_digest_still_allows_undo(db, s):
    """Kills comparing a bare (version-1) digest the new way: the change
    would read as edited since, and its Undo would be refused."""
    pid = _move_htn_off_renal(db, s)
    row = _row(db, pid)
    op = proposal_ops.get("subject.move")
    old = _under_version(1, lambda: op.applied_state(
        db, json.loads(row["payload_json"]), json.loads(row["result_json"])))
    assert "v2:" + old != row["applied_fingerprint"], "the two forms must differ here"
    db.execute("UPDATE assistant_proposals SET applied_fingerprint = ? WHERE id = ?", (old, pid))
    db.conn.commit()
    db.undo_assistant_proposal(pid)
    edges = {r["parent_id"]: r["is_primary"] for r in db.fetchall(
        "SELECT parent_id, is_primary FROM subject_edges WHERE child_id = ?", (s["htn"].id,))}
    assert edges == {s["cardio"].id: 1, s["renal"].id: 0}


def test_an_old_style_pending_fingerprint_still_applies(db, s):
    """Kills comparing a bare filed fingerprint the new way: every proposal
    waiting in a student's profile would go stale on update."""
    filed = db.create_proposal("subject.move", {"subject_id": s["htn"].id,
                                                "new_parent_id": s["chf"].id,
                                                "from_parent_id": s["renal"].id})
    op = proposal_ops.get("subject.move")
    payload = json.loads(_row(db, filed["proposal_id"])["payload_json"])
    old = _under_version(1, lambda: op.fingerprint(db, payload))
    db.execute("UPDATE assistant_proposals SET fingerprint = ? WHERE id = ?",
               (old, filed["proposal_id"]))
    db.conn.commit()
    db.apply_proposals([filed["proposal_id"]], surface="asked")
    assert _row(db, filed["proposal_id"])["status"] == "applied"


# -- new-style digests see edge values ----------------------------------------------

def test_subject_move_undo_is_refused_once_the_primary_flag_moves(db, s):
    """#1170's own case. Kills version 2 digesting edges the version-1 way:
    the move's undo would go ahead and leave HTN's main parent wrong."""
    pid = _move_htn_off_renal(db, s)
    before_v1 = _under_version(1, lambda: _node_state(db, s["htn"].id))
    db.set_primary_parent(s["htn"].id, s["chf"].id)
    assert _under_version(1, lambda: _node_state(db, s["htn"].id)) == before_v1, (
        "control: version 1 cannot see this change")
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(pid)
    assert db.fetchone("SELECT 1 FROM subject_edges WHERE parent_id = ? AND child_id = ?",
                       (s["chf"].id, s["htn"].id)) is not None


def test_subject_move_undo_is_refused_once_an_edge_weight_moves(db, s):
    """``update_edge_relative_weight`` writes no ``subject_nodes`` mirror,
    so version 1 could not see it at all."""
    pid = _move_htn_off_renal(db, s)
    before_v1 = _under_version(1, lambda: _node_state(db, s["htn"].id))
    db.update_edge_relative_weight(_chf_edge(db, s), 35.0)
    assert _under_version(1, lambda: _node_state(db, s["htn"].id)) == before_v1, (
        "control: version 1 cannot see this change")
    with pytest.raises(ProposalError, match="changed after it was made"):
        db.undo_assistant_proposal(pid)


def test_a_pending_move_goes_stale_once_the_primary_flag_moves(db, s):
    filed = db.create_proposal("subject.move", {"subject_id": s["htn"].id,
                                                "new_parent_id": s["chf"].id,
                                                "from_parent_id": s["renal"].id})
    db.set_primary_parent(s["htn"].id, s["renal"].id)
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([filed["proposal_id"]], surface="asked")
