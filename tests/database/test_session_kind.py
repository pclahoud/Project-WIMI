"""#998: a review session records whether it was practice or a practice exam.

Owner's decision (2026-11-17), one test or more per clause:

* two kinds, ``practice`` and ``practice_exam``; NULL is *unspecified*;
* a session is created with a kind and Edit Session sets or changes it,
  including on an unspecified session;
* the kind is filterable in the entry browser and in the analytics that
  honour the dashboard's filter;
* nothing analyses the kinds differently by default: unfiltered figures
  are identical whatever the kinds are (the parametrised "no filter" tests);
* drafts still count everywhere (#12): the filter narrows by session, never
  by draft state.

Run with: pytest tests/database/test_session_kind.py --no-cov -v
"""
from __future__ import annotations

from datetime import date

import pytest

from database import UserDatabase, proposal_ops
from database.exceptions import ProposalError, ReviewSessionError, ValidationError

pytestmark = pytest.mark.unit

KINDS = ("practice", "practice_exam", None)


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "k.db", 1, "kim")
    yield database
    database.close()


@pytest.fixture
def world(db):
    """One exam, one weighted subject, three sessions (one of each kind),
    and entries on the subject: 1 practice, 2 practice-exam (at least one a
    draft), 3 unspecified."""
    exam = db.create_exam_context(exam_name="Kind Exam", exam_description="")
    subject = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                     level_type="System", exam_weight_low=20,
                                     exam_weight_high=30)
    sessions = {}
    for kind, n in (("practice", 1), ("practice_exam", 2), (None, 3)):
        s = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                     total_incorrect=n, session_kind=kind,
                                     date_encountered=date.today())
        sessions[kind] = s
        for i in range(n):
            e = db.create_question_entry(s.id, "A", "B")
            db.execute("INSERT INTO entry_subject_mappings (question_entry_id,"
                       " subject_node_id, mapping_type) VALUES (?, ?, 'primary')",
                       (e.id, subject.id))
            db.execute("INSERT INTO entry_tags (question_entry_id, tag_id) VALUES (?, ?)",
                       (e.id, _tag_id(db, exam)))
            if kind == "practice_exam" and i == 0:
                db.execute("UPDATE question_entries SET is_draft = 1 WHERE id = ?", (e.id,))
    db.conn.commit()
    return {"exam": exam, "subject": subject, "sessions": sessions}


def _tag_id(db, exam):
    row = db.fetchone("SELECT id FROM tags WHERE IFNULL(is_group, 0) = 0 LIMIT 1")
    if row:
        return row["id"]
    db.seed_default_tags(exam.exam_name)
    return db.fetchone("SELECT id FROM tags WHERE IFNULL(is_group, 0) = 0 LIMIT 1")["id"]


# -- recording the kind ---------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
def test_a_session_is_created_with_its_kind(db, kind):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    s = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                 total_incorrect=1, session_kind=kind)
    assert s.session_kind == kind
    assert db.fetchone("SELECT session_kind FROM review_sessions WHERE id = ?",
                       (s.id,))["session_kind"] == kind


def test_a_caller_that_names_no_kind_records_unspecified_not_a_guess(db):
    """Owner's 3(b), and #286's storage shape: a bank whose source_type says
    'practice_tests' does not make the session a practice exam."""
    exam = db.create_exam_context(exam_name="E", exam_description="")
    bank = db.create_question_source("Full-length", source_type="practice_tests",
                                     exam_ids=[exam.id])
    s = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                 total_incorrect=1, question_source_id=bank.id)
    assert s.session_kind is None


@pytest.mark.parametrize("bad", ["exam", "Practice", "", "practice exam", 1])
def test_an_unknown_kind_is_refused_with_a_sentence(db, bad):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    with pytest.raises(ReviewSessionError, match="practice_exam"):
        db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                 total_incorrect=1, session_kind=bad)
    assert db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"] == 0


def test_edit_sets_the_kind_on_an_unspecified_session_and_changes_it(db):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    s = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                 total_incorrect=1)
    assert db.update_review_session(s.id, session_kind="practice_exam").session_kind == "practice_exam"
    assert db.update_review_session(s.id, session_kind="practice").session_kind == "practice"
    with pytest.raises(ReviewSessionError):
        db.update_review_session(s.id, session_kind="mock")
    assert db.get_review_session(s.id).session_kind == "practice"


def test_the_kind_is_on_every_session_read(db):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    db.create_review_session(exam_context_id=exam.id, total_questions=5,
                             total_incorrect=1, session_kind="practice_exam")
    assert [s.session_kind for s in db.get_review_sessions(exam.id)] == ["practice_exam"]


def test_starting_a_plan_carries_the_kind_chosen_on_the_form(db):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    plan = db.create_planned_session(date.today().isoformat(), exam_context_id=exam.id)
    out = db.start_planned_session(plan["id"], total_questions=40, total_incorrect=5,
                                   session_kind="practice_exam")
    assert out["review_session"].session_kind == "practice_exam"


# -- the entry browser's filter -------------------------------------------------

@pytest.mark.parametrize("kind, expected", [
    (None, 6), ("all", 6), ("practice", 1), ("practice_exam", 2), ("unspecified", 3),
])
def test_the_entry_browser_filters_by_kind(db, world, kind, expected):
    _, total = db.get_entries_paginated(exam_context_id=world["exam"].id,
                                        session_kind=kind)
    assert total == expected


def test_the_entry_browser_refuses_an_unknown_kind(db, world):
    with pytest.raises(ValidationError, match="unspecified"):
        db.get_entries_paginated(exam_context_id=world["exam"].id, session_kind="mock")


def test_the_filter_keeps_drafts(db, world):
    """#12: the practice-exam draft is still in the practice-exam figure."""
    expected = db.fetchone(
        "SELECT COUNT(*) AS n FROM question_entries WHERE is_draft = 1"
        " AND review_session_id = ?", (world["sessions"]["practice_exam"].id,))["n"]
    assert expected >= 1
    _, drafts = db.get_entries_paginated(exam_context_id=world["exam"].id,
                                         session_kind="practice_exam", is_draft=True)
    assert drafts == expected
    assert db.get_analytics_overview(world["exam"].id, session_kind="practice_exam")[
        "draft_entries"] == expected


# -- analytics ------------------------------------------------------------------

@pytest.mark.parametrize("kind, expected", [
    (None, 6), ("practice", 1), ("practice_exam", 2), ("unspecified", 3),
])
def test_the_overview_honours_the_filter(db, world, kind, expected):
    o = db.get_analytics_overview(world["exam"].id, session_kind=kind)
    assert o["total_entries"] == expected
    assert o["total_sessions"] == (3 if kind is None else 1)


@pytest.mark.parametrize("kind, expected", [
    (None, 6), ("practice", 1), ("practice_exam", 2), ("unspecified", 3),
])
def test_top_subjects_and_error_types_honour_the_filter(db, world, kind, expected):
    rows = db.get_subject_analytics(world["exam"].id, session_kind=kind)
    assert rows[0]["total_mistake_count"] == expected
    assert db.get_tag_analytics(world["exam"].id, session_kind=kind)["total_tagged"] == expected


@pytest.mark.parametrize("kind, expected", [
    (None, 6), ("practice", 1), ("practice_exam", 2), ("unspecified", 3),
])
def test_the_weight_card_honours_the_filter_and_keeps_every_weighted_row(
        db, world, kind, expected):
    w = db.get_subject_exam_weight_analysis(world["exam"].id, session_kind=kind)
    assert w["total_mistakes"] == expected
    assert [s["subject_name"] for s in w["subjects"]] == ["Cardio"]
    assert w["subjects"][0]["mistake_count"] == expected


def test_a_kind_with_no_sessions_still_lists_the_weighted_subject_at_zero(db, world):
    db.update_review_session(world["sessions"]["practice"].id, session_kind="practice_exam")
    w = db.get_subject_exam_weight_analysis(world["exam"].id, session_kind="practice")
    assert [s["mistake_count"] for s in w["subjects"]] == [0]


def test_the_dimension_sunburst_honours_the_filter(db):
    exam = db.create_exam_context(exam_name="Dim", exam_description="")
    dim_id = db.create_dimension(exam.id, "System", 1)
    node = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                  level_type="System", dimension_id=dim_id)
    for kind, n in (("practice", 2), ("practice_exam", 1)):
        s = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                     total_incorrect=n, session_kind=kind)
        for _ in range(n):
            e = db.create_question_entry(s.id, "A", "B")
            db.execute("INSERT INTO entry_subject_mappings (question_entry_id,"
                       " subject_node_id, mapping_type) VALUES (?, ?, 'primary')",
                       (e.id, node.id))
    db.conn.commit()

    def total(kind):
        return db.get_subject_hierarchy_with_mistakes_by_dimension(
            exam.id, dim_id, session_kind=kind)["value"]
    assert (total(None), total("practice"), total("practice_exam"), total("unspecified")) \
        == (3, 2, 1, 0)


# -- nothing is analysed differently by default ---------------------------------

def _unfiltered(db, exam_id):
    w = db.get_subject_exam_weight_analysis(exam_id)
    return (db.get_analytics_overview(exam_id),
            db.get_subject_analytics(exam_id),
            db.get_tag_analytics(exam_id),
            {k: w[k] for k in ("total_mistakes", "quadrant_analysis")},
            [(s["subject_id"], s["mistake_count"]) for s in w["subjects"]],
            db.get_entries_paginated(exam_context_id=exam_id)[1])


def test_unfiltered_analytics_do_not_change_with_the_kinds(db, world):
    """Owner: nothing analyses the two kinds differently by default. Every
    unfiltered figure is identical whether the sessions are all unspecified,
    all practice exams, or mixed, and 'all' is exactly no filter."""
    exam_id = world["exam"].id
    mixed = _unfiltered(db, exam_id)
    assert db.get_analytics_overview(exam_id, session_kind="all") == mixed[0]
    for s in world["sessions"].values():
        db.update_review_session(s.id, session_kind="practice_exam")
    assert _unfiltered(db, exam_id) == mixed
    db.execute("UPDATE review_sessions SET session_kind = NULL")
    db.conn.commit()
    assert _unfiltered(db, exam_id) == mixed


def test_the_filter_condition_is_one_definition():
    from database.domains.sessions import SessionsMixin
    cond = SessionsMixin().session_kind_condition
    assert cond(None) == (None, []) and cond("all") == (None, [])
    assert cond("unspecified") == ("rs.session_kind IS NULL", [])
    assert cond("practice_exam", alias="x") == ("x.session_kind = ?", ["practice_exam"])


# -- the assistant's session proposals -------------------------------------------

@pytest.fixture
def ops():
    proposal_ops.register_builtin_ops()


def test_a_proposed_session_carries_its_kind(db, ops):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    filed = db.create_proposal("sessions.create_review_session", {
        "exam_context_id": exam.id,
        "session_kind": "practice_exam"})
    assert "Practice exam" in str(filed["preview"]["fields"])
    db.apply_proposals([filed["proposal_id"]], surface="review")
    assert db.fetchone("SELECT session_kind FROM review_sessions")["session_kind"] == "practice_exam"


def test_a_proposed_session_without_a_kind_is_unspecified(db, ops):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    filed = db.create_proposal("sessions.create_review_session", {
        "exam_context_id": exam.id})
    db.apply_proposals([filed["proposal_id"]], surface="review")
    assert db.fetchone("SELECT session_kind FROM review_sessions")["session_kind"] is None


def test_a_proposed_bad_kind_is_refused(db, ops):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    with pytest.raises(ProposalError, match="practice_exam"):
        db.create_proposal("sessions.create_review_session", {
            "exam_context_id": exam.id,
            "session_kind": "mock"})


def test_a_proposed_kind_change_applies_and_undoes(db, ops):
    exam = db.create_exam_context(exam_name="E", exam_description="")
    s = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                 total_incorrect=1)
    filed = db.create_proposal("sessions.change_review_session",
                               {"session_id": s.id, "session_kind": "practice_exam"})
    assert "Unspecified" in str(filed["preview"]["fields"])
    db.apply_proposals([filed["proposal_id"]], surface="review")
    assert db.get_review_session(s.id).session_kind == "practice_exam"
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_review_session(s.id).session_kind is None
