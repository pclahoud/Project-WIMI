"""The assistant's proposal store (#984 Wave 1): atomic accept, staleness,
undo that skips and names what was edited since, dependencies, and the
registry's two guards.

Every operation here is a TEST operation (database.proposal_test_ops):
Wave 1 ships none a student can create. Each applies through an existing
public mixin method, as a real one must.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError, ValidationError
from database.proposal_ops import Op, digest
from database.proposal_test_ops import register_test_ops, unregister_test_ops

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def test_ops():
    register_test_ops()
    yield
    unregister_test_ops()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


def _sources(db, name):
    return db.fetchall(
        "SELECT * FROM question_sources WHERE source_name = ?", (name,))


def _status(db, proposal_id):
    return db.fetchone("SELECT status, error FROM assistant_proposals"
                       " WHERE id = ?", (proposal_id,))


def test_filing_writes_no_domain_row(db):
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    assert _sources(db, "UWorld") == []
    assert db.count_pending_proposals() == 1
    assert filed["preview"]["sentence"] == "Add a question bank called UWorld."


def test_a_proposal_the_operation_refuses_is_never_filed(db):
    with pytest.raises(ProposalError, match="http"):
        db.create_proposal("test.create_source",
                           {"name": "X", "url": "javascript:alert(1)"})
    assert db.count_pending_proposals() == 0


def test_an_unknown_operation_is_refused_with_a_sentence(db):
    with pytest.raises(ProposalError, match="no operation called"):
        db.create_proposal("delete.everything", {})


def test_accepting_applies_through_the_public_method(db):
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    db.apply_proposals([filed["proposal_id"]])
    assert len(_sources(db, "UWorld")) == 1
    assert _status(db, filed["proposal_id"])["status"] == "applied"


def test_two_operations_the_second_raising_leave_nothing_half_applied(db):
    """Mutation check: drop the outer transaction in apply_proposals and the
    first source survives the second's failure."""
    first = db.create_proposal("test.create_source", {"name": "UWorld"})
    second = db.create_proposal("test.fail", {}, batch_id=first["batch_id"])
    with pytest.raises(ProposalError, match="could not be applied") as exc:
        db.apply_proposals([first["proposal_id"], second["proposal_id"]])
    assert exc.value.proposal_ids == [second["proposal_id"]]
    assert _sources(db, "UWorld") == []
    assert _status(db, first["proposal_id"])["status"] == "pending"
    failed = _status(db, second["proposal_id"])
    assert failed["status"] == "failed" and "on purpose" in failed["error"]


def test_a_fingerprint_changed_between_proposing_and_applying_is_stale(db):
    """Mutation check: drop the fingerprint check inside apply_proposals and
    the student's own later edit is overwritten."""
    source = db.create_question_source("UWorld", url="https://a.example")
    filed = db.create_proposal("test.set_source_url",
                               {"source_id": source.id, "url": "https://b.example"})
    db.update_question_source(source.id, url="https://mine.example")
    with pytest.raises(ProposalError, match="out of date") as exc:
        db.apply_proposals([filed["proposal_id"]])
    assert exc.value.proposal_ids == [filed["proposal_id"]]
    assert db.get_question_source(source.id).url == "https://mine.example"
    assert _status(db, filed["proposal_id"])["status"] == "stale"


def test_a_stale_proposal_aborts_the_whole_call(db):
    source = db.create_question_source("UWorld", url="https://a.example")
    ok = db.create_proposal("test.create_source", {"name": "Amboss"})
    stale = db.create_proposal("test.set_source_url",
                               {"source_id": source.id, "url": "https://b.example"},
                               batch_id=ok["batch_id"])
    db.update_question_source(source.id, url="https://mine.example")
    with pytest.raises(ProposalError):
        db.apply_proposals([ok["proposal_id"], stale["proposal_id"]])
    assert _sources(db, "Amboss") == []
    assert _status(db, ok["proposal_id"])["status"] == "pending"


def test_undo_reverses_in_one_transaction(db):
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    db.apply_proposals([filed["proposal_id"]])
    result = db.undo_assistant_batch(filed["batch_id"])
    assert result["undone"] == [filed["proposal_id"]]
    assert result["message"] == "Undid 1 change."
    assert not _sources(db, "UWorld")[0]["is_active"]
    assert db.get_assistant_batch(filed["batch_id"])["undone_at"]


def test_undo_skips_and_names_an_item_edited_after_apply(db):
    """Owner's answer 7. Mutation check: drop the applied_fingerprint guard
    and the edited bank is deleted under the student."""
    a = db.create_proposal("test.create_source", {"name": "UWorld"})
    b = db.create_proposal("test.create_source", {"name": "Amboss"},
                           batch_id=a["batch_id"])
    db.apply_proposals([a["proposal_id"], b["proposal_id"]])
    amboss = _sources(db, "Amboss")[0]
    db.update_question_source(amboss["id"], url="https://edited.example")

    result = db.undo_assistant_batch(a["batch_id"])
    assert result["undone"] == [a["proposal_id"]]
    assert [s["id"] for s in result["skipped"]] == [b["proposal_id"]]
    assert "Amboss" in result["message"] and "1 was left" in result["message"]
    assert not _sources(db, "UWorld")[0]["is_active"]
    assert _sources(db, "Amboss")[0]["is_active"]
    assert _status(db, b["proposal_id"])["status"] == "applied"


def test_undo_refuses_when_everything_was_edited_since(db):
    a = db.create_proposal("test.create_source", {"name": "UWorld"})
    db.apply_proposals([a["proposal_id"]])
    db.update_question_source(_sources(db, "UWorld")[0]["id"], url="https://x.example")
    with pytest.raises(ProposalError, match="Nothing was undone.*UWorld"):
        db.undo_assistant_batch(a["batch_id"])
    assert db.get_assistant_batch(a["batch_id"])["undone_at"] is None


def test_undo_with_nothing_accepted_says_so(db):
    a = db.create_proposal("test.create_source", {"name": "UWorld"})
    with pytest.raises(ProposalError, match="nothing to undo"):
        db.undo_assistant_batch(a["batch_id"])


def test_a_subject_archive_is_undone_through_restore(db, monkeypatch):
    exam = db.create_exam_context(exam_name="Step 1")
    node = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                  level_type="System")
    filed = db.create_proposal("test.archive_subject", {"node_id": node.id})
    db.apply_proposals([filed["proposal_id"]])
    assert db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                       (node.id,))["status"] != "active"

    calls = []
    real = db.restore_subject_delete_batch
    monkeypatch.setattr(db, "restore_subject_delete_batch",
                        lambda batch_id, **kw: calls.append(batch_id) or real(batch_id, **kw))
    db.undo_assistant_batch(filed["batch_id"])
    assert len(calls) == 1
    assert db.fetchone("SELECT status FROM subject_nodes WHERE id = ?",
                       (node.id,))["status"] == "active"


def test_editable_fields_are_taken_and_validated_again(db):
    filed = db.create_proposal("test.create_source",
                               {"name": "UWorld", "url": "https://u.example"})
    with pytest.raises(ProposalError, match="http"):
        db.apply_proposals([filed["proposal_id"]],
                           {filed["proposal_id"]: {"url": "ftp://nope"}})
    assert _status(db, filed["proposal_id"])["status"] == "pending"
    db.apply_proposals([filed["proposal_id"]],
                       {filed["proposal_id"]: {"name": "UWorld Step 1"}})
    assert len(_sources(db, "UWorld Step 1")) == 1


def test_a_field_the_card_does_not_offer_cannot_be_edited(db):
    source = db.create_question_source("UWorld", url="https://a.example")
    other = db.create_question_source("Amboss", url="https://b.example")
    filed = db.create_proposal("test.set_source_url",
                               {"source_id": source.id, "url": "https://c.example"})
    db.apply_proposals([filed["proposal_id"]],
                       {filed["proposal_id"]: {"source_id": other.id}})
    assert db.get_question_source(source.id).url == "https://c.example"
    assert db.get_question_source(other.id).url == "https://b.example"


# -- Dependencies (decision 17) -------------------------------------------------

@pytest.fixture
def recording_op():
    order = []
    op = Op(name="test.record", target_kind="nothing", title="Record",
            validate=lambda db, p: dict(p),
            describe=lambda db, p: {"sentence": f"Record {p['n']}.", "fields": []},
            fingerprint=lambda db, p: digest("record"),
            capture=lambda db, p: None,
            apply=lambda db, p, dep: order.append((p["n"], dep)) or {"n": p["n"]},
            applied_state=lambda db, p, r: digest("record"),
            inverse=lambda db, b, r: None, test_only=True,
            marks=lambda db, p, r: [])
    proposal_ops.register(op)
    yield order
    proposal_ops.unregister(op.name)


def test_a_dependent_waits_for_its_dependency(db, recording_op):
    first = db.create_proposal("test.record", {"n": 1})
    second = db.create_proposal("test.record", {"n": 2}, batch_id=first["batch_id"],
                                depends_on_proposal_id=first["proposal_id"])
    with pytest.raises(ProposalError, match="Accept proposal 1"):
        db.apply_proposals([second["proposal_id"]])
    # Chosen together in the wrong order, the dependency still goes first,
    # and its result reaches the dependent.
    db.apply_proposals([second["proposal_id"], first["proposal_id"]])
    assert recording_op == [(1, None), (2, {"n": 1})]


def test_accept_the_rest_applies_in_dependency_order(db, recording_op):
    """Mutation check: ignore depends_on_proposal_id when ordering."""
    first = db.create_proposal("test.record", {"n": 1})
    second = db.create_proposal("test.record", {"n": 2}, batch_id=first["batch_id"],
                                depends_on_proposal_id=first["proposal_id"])
    result = db.accept_rest_of_batch(first["batch_id"])
    assert result["applied"] == [first["proposal_id"], second["proposal_id"]]
    assert [n for n, _ in recording_op] == [1, 2]


def test_rejecting_a_dependency_fails_its_dependents_and_names_it(db, recording_op):
    first = db.create_proposal("test.record", {"n": 1})
    second = db.create_proposal("test.record", {"n": 2}, batch_id=first["batch_id"],
                                depends_on_proposal_id=first["proposal_id"])
    third = db.create_proposal("test.record", {"n": 3}, batch_id=first["batch_id"],
                               depends_on_proposal_id=second["proposal_id"])
    result = db.reject_proposal(first["proposal_id"], "  not this week  ")
    assert result["failed"] == [second["proposal_id"], third["proposal_id"]]
    status = db.get_proposal_status(first["batch_id"])
    by_id = {p["id"]: p for p in status["proposals"]}
    assert by_id[first["proposal_id"]]["reject_note"] == "not this week"
    assert by_id[second["proposal_id"]]["status"] == "failed"
    assert "proposal 1 (Record 1)" in by_id[second["proposal_id"]]["error"]
    assert recording_op == []


def test_a_dependency_must_be_in_the_same_batch(db, recording_op):
    first = db.create_proposal("test.record", {"n": 1})
    with pytest.raises(ProposalError, match="own batch"):
        db.create_proposal("test.record", {"n": 2},
                           depends_on_proposal_id=first["proposal_id"])


def test_accept_the_rest_leaves_out_and_names_what_is_stale(db, recording_op):
    source = db.create_question_source("UWorld", url="https://a.example")
    stale = db.create_proposal("test.set_source_url",
                               {"source_id": source.id, "url": "https://b.example"})
    waits = db.create_proposal("test.record", {"n": 1}, batch_id=stale["batch_id"],
                               depends_on_proposal_id=stale["proposal_id"])
    fine = db.create_proposal("test.create_source", {"name": "Amboss"},
                              batch_id=stale["batch_id"])
    db.update_question_source(source.id, url="https://mine.example")
    result = db.accept_rest_of_batch(stale["batch_id"])
    assert result["applied"] == [fine["proposal_id"]]
    assert [s["id"] for s in result["stale"]] == [stale["proposal_id"]]
    assert [s["id"] for s in result["failed"]] == [waits["proposal_id"]]
    assert result["waiting"] == []
    waits_row = _status(db, waits["proposal_id"])
    assert waits_row["status"] == "failed"
    assert "is out of date" in waits_row["error"]
    assert db.get_question_source(source.id).url == "https://mine.example"


def _stuck_batch(db, make_dependency):
    """A dependency, B depending on it, and C depending on nothing."""
    dep = make_dependency()
    b = db.create_proposal("test.create_source", {"name": "Depends"},
                           batch_id=dep["batch_id"],
                           depends_on_proposal_id=dep["proposal_id"])
    c = db.create_proposal("test.create_source", {"name": "Independent"},
                           batch_id=dep["batch_id"])
    return dep, b, c


def test_a_stale_dependency_fails_its_dependents_and_spares_the_rest(db):
    """#1000 review: only rejection cascaded, so B stayed pending behind a
    proposal nobody could accept and Accept-the-rest refused C too.
    Mutation check: drop the cascade from _mark_stale."""
    source = db.create_question_source("Bank", url="https://a.example")
    dep, b, c = _stuck_batch(db, lambda: db.create_proposal(
        "test.set_source_url", {"source_id": source.id, "url": "https://b.example"}))
    db.update_question_source(source.id, url="https://mine.example")
    with pytest.raises(ProposalError, match="out of date"):
        db.apply_proposals([dep["proposal_id"]])
    b_row = _status(db, b["proposal_id"])
    assert b_row["status"] == "failed"
    assert "Change the address of Bank" in b_row["error"]
    assert "is out of date" in b_row["error"]
    result = db.accept_rest_of_batch(dep["batch_id"])
    assert result["applied"] == [c["proposal_id"]]
    assert len(_sources(db, "Independent")) == 1
    assert _sources(db, "Depends") == []


def test_a_failed_dependency_fails_its_dependents_and_spares_the_rest(db):
    """Mutation check: drop the cascade from apply_proposals' failure path."""
    dep, b, c = _stuck_batch(db, lambda: db.create_proposal("test.fail", {}))
    with pytest.raises(ProposalError, match="could not be applied"):
        db.apply_proposals([dep["proposal_id"]])
    b_row = _status(db, b["proposal_id"])
    assert b_row["status"] == "failed" and "could not be applied" in b_row["error"]
    assert _status(db, c["proposal_id"])["status"] == "pending"
    result = db.accept_rest_of_batch(dep["batch_id"])
    assert result["applied"] == [c["proposal_id"]]


def test_an_undone_dependency_fails_its_pending_dependents(db, recording_op):
    first = db.create_proposal("test.record", {"n": 1})
    second = db.create_proposal("test.record", {"n": 2}, batch_id=first["batch_id"],
                                depends_on_proposal_id=first["proposal_id"])
    db.apply_proposals([first["proposal_id"]])
    db.undo_assistant_batch(first["batch_id"])
    row = _status(db, second["proposal_id"])
    assert row["status"] == "failed" and "was undone" in row["error"]


def test_a_dependency_that_can_never_be_accepted_is_not_named_as_the_next_step(db):
    """A row left pending behind a stale dependency before the cascade
    existed: accepting it says to reject it, never "accept N first" (#174),
    and Accept-the-rest still applies what does not depend on it."""
    source = db.create_question_source("Bank", url="https://a.example")
    dep, b, c = _stuck_batch(db, lambda: db.create_proposal(
        "test.set_source_url", {"source_id": source.id, "url": "https://b.example"}))
    with db.transaction():  # the state as an older build left it
        db.execute("UPDATE assistant_proposals SET status = 'stale' WHERE id = ?",
                   (dep["proposal_id"],))
    with pytest.raises(ProposalError, match="Reject it instead") as exc:
        db.apply_proposals([b["proposal_id"]])
    assert "first" not in str(exc.value)
    result = db.accept_rest_of_batch(dep["batch_id"])
    assert result["applied"] == [c["proposal_id"]]
    assert [w["id"] for w in result["waiting"]] == [b["proposal_id"]]


def test_accept_the_rest_survives_a_proposal_going_stale_part_way(db):
    """Two changes to one bank in one batch: both match before anything is
    applied, the second goes out of date once the first lands. Accept the
    rest applies the first and names the second instead of applying
    nothing. Mutation check: re-raise every ProposalError in the retry."""
    source = db.create_question_source("Bank", url="https://a.example")
    first = db.create_proposal("test.set_source_url",
                               {"source_id": source.id, "url": "https://b.example"})
    second = db.create_proposal("test.set_source_url",
                                {"source_id": source.id, "url": "https://c.example"},
                                batch_id=first["batch_id"])
    result = db.accept_rest_of_batch(first["batch_id"])
    assert result["applied"] == [first["proposal_id"]]
    assert [s["id"] for s in result["stale"]] == [second["proposal_id"]]
    assert db.get_question_source(source.id).url == "https://b.example"


def test_an_edited_dependency_hands_over_its_result_in_a_later_call(db, recording_op):
    """#1000 review: an edited card stores {'result', 'proposed_payload'};
    a dependent accepted in a later call was handed that wrapper instead of
    the result it gets when both are accepted together."""
    first = db.create_proposal("test.create_source", {"name": "A"})
    second = db.create_proposal("test.record", {"n": 2}, batch_id=first["batch_id"],
                                depends_on_proposal_id=first["proposal_id"])
    db.apply_proposals([first["proposal_id"]], {first["proposal_id"]: {"name": "A2"}})
    db.apply_proposals([second["proposal_id"]])
    source_id = _sources(db, "A2")[0]["id"]
    assert recording_op == [(2, {"source_id": source_id})]
    status = db.get_proposal_status(first["batch_id"])
    assert status["proposals"][0]["result"] == {"source_id": source_id}


def test_a_card_carries_its_dependency_status_and_sentence(db, recording_op):
    first = db.create_proposal("test.record", {"n": 1})
    db.create_proposal("test.record", {"n": 2}, batch_id=first["batch_id"],
                       depends_on_proposal_id=first["proposal_id"])
    cards = db.list_assistant_batches()[0]["proposals"]
    assert cards[0]["depends_on"] is None
    assert cards[1]["depends_on"] == {"id": first["proposal_id"], "status": "pending",
                                      "title": "Record", "sentence": "Record 1."}
    db.apply_proposals([first["proposal_id"]])
    assert db.list_assistant_batches()[0]["proposals"][1]["depends_on"]["status"] == "applied"


def test_an_operation_this_wimi_does_not_know_can_be_rejected_not_accepted(db):
    filed = db.create_proposal("test.create_source", {"name": "UWorld"})
    unregister_test_ops()
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["known"] is False
    with pytest.raises(ProposalError, match="only be rejected"):
        db.apply_proposals([filed["proposal_id"]])
    db.reject_proposal(filed["proposal_id"])


def test_nothing_expires(db):
    """Owner's answer 8: no timer, no number nobody has."""
    source = inspect.getsource(__import__("database.domains.proposals",
                                          fromlist=["x"]))
    for word in ("expire", "timedelta", "julianday", "datetime('now'"):
        assert word not in source.lower().replace("nothing expires", "")


# -- The registry's two guards ----------------------------------------------------

def test_an_operation_without_an_inverse_is_refused():
    with pytest.raises(ValueError, match="inverse"):
        proposal_ops.register(Op(
            name="test.no_undo", target_kind="x", title="x",
            validate=lambda db, p: p, describe=lambda db, p: {},
            fingerprint=lambda db, p: "", capture=lambda db, p: None,
            apply=lambda db, p, d: None, applied_state=lambda db, p, r: "",
            inverse=None))
    assert "test.no_undo" not in proposal_ops.names()


#: #146 (no efficiency score) is retired, and nothing the assistant can
#: propose may bring it back. #831 is no longer parked: the owner decided it
#: on 2026-11-17, and Wave 3 shows a proportion right on the weight card's
#: Points lost view, read-only analytics, which no proposal writes. So
#: "accuracy" stays forbidden here for a narrower reason than before: no
#: operation computes, stores or proposes one. (This comment read "#831 (no
#: accuracy from question-bank results) ... parked for the owner" until
#: Wave 3.)
FORBIDDEN = ("efficiency", "accuracy", "get_study_efficiency_trends",
             "_calculate_efficiency_score", "weight_locked",
             "update_subject_node_weight")


def test_no_operation_touches_the_parked_decisions():
    proposal_ops.register_builtin_ops()  # sweep the real operations too
    files = [REPO / "src/database/proposal_ops.py",
             REPO / "src/database/proposal_test_ops.py",
             REPO / "src/database/domains/proposals.py",
             REPO / "src/mcp_tools/proposals.py",
             # #984 Waves 3 and 4: every operation module and both tool modules
             *sorted((REPO / "src/database").glob("proposal_ops_*.py")),
             REPO / "src/mcp_tools/propose_plans.py",
             REPO / "src/mcp_tools/propose_content.py"]
    texts = {f.name: f.read_text(encoding="utf-8") for f in files}
    for name in proposal_ops.names():
        op = proposal_ops.get(name)
        for attr in ("validate", "describe", "fingerprint", "capture",
                     "apply", "applied_state", "inverse"):
            try:
                texts[f"{name}.{attr}"] = inspect.getsource(getattr(op, attr))
            except (OSError, TypeError):
                pass
    assert _parked_hits(texts) == [], _parked_hits(texts)


def _parked_hits(texts):
    return [(where, word) for where, text in texts.items()
            for word in FORBIDDEN if word in text.lower()]


def test_the_allowlist_sweep_can_fire():
    """Control: the matcher above catches an apply reaching the score."""
    apply = "def apply(db, p, d):\n    return db._calculate_efficiency_score(p)"
    assert _parked_hits({"op.apply": apply})


def test_test_operations_are_marked_and_none_ship_registered():
    """Wave 1 shipped nothing a student can create; since Waves 3 and 4 the
    student-facing operations come only from register_builtin_ops(). With
    the test operations removed, nothing test-only is left registered."""
    from database.proposal_test_ops import TEST_OPERATIONS
    unregister_test_ops()
    proposal_ops.register_builtin_ops()
    names = proposal_ops.names()
    assert names, "register_builtin_ops registered nothing"
    assert not [n for n in names if proposal_ops.get(n).test_only]
    assert not [n for n in names if n.startswith("test.")]
    assert not {op.name for op in TEST_OPERATIONS} & set(names)


def test_a_history_card_says_when_and_whether_it_can_be_undone(db):
    """#1117 Wave 5: the Assistant changes page is a history. Each card
    carries ``applied_at`` and ``undone_at``, and ``can_undo`` is true only
    for an applied change still as the assistant left it, so the page offers
    a change's own Undo only when it can work (#174). Mutation check: make
    ``can_undo`` ignore the fingerprint and the edited bank's card offers it."""
    a = db.create_proposal("test.create_source", {"name": "UWorld"})
    b = db.create_proposal("test.create_source", {"name": "Amboss"},
                           batch_id=a["batch_id"])
    pending = db.create_proposal("test.create_source", {"name": "Kaplan"},
                                 batch_id=a["batch_id"])
    db.apply_proposals([a["proposal_id"], b["proposal_id"]])
    db.update_question_source(_sources(db, "Amboss")[0]["id"], url="https://edited.example")

    def cards():
        [batch] = db.list_assistant_batches()
        return {p["id"]: p for p in batch["proposals"]}

    now = cards()
    assert now[a["proposal_id"]]["can_undo"] is True
    assert now[a["proposal_id"]]["applied_at"]
    assert now[a["proposal_id"]]["undone_at"] is None
    assert now[b["proposal_id"]]["can_undo"] is False      # edited since
    assert now[pending["proposal_id"]]["can_undo"] is False
    assert now[pending["proposal_id"]]["applied_at"] is None

    db.undo_assistant_proposal(a["proposal_id"])
    undone = cards()[a["proposal_id"]]
    assert undone["status"] == "undone"
    assert undone["can_undo"] is False and undone["undone_at"]
