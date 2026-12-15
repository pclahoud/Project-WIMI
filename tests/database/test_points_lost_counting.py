"""What the *Points lost* view counts (#831 Wave 3, ``_points_lost``).

One test per counting rule, each with a control showing the rule changes the
result, in the style of ``test_weight_statement.py``'s database half.
"""
from datetime import date

import pytest

from database.master_db import MasterDatabase
from database.user_db import UserDatabase

pytestmark = pytest.mark.database


@pytest.fixture
def db(tmp_path):
    master = MasterDatabase(data_dir=tmp_path)
    user = master.create_user(username="pluser", display_name="PL", user_types=["student"])
    user_db = UserDatabase(db_path=master.ensure_user_database(user.id),
                           user_id=user.id, username=user.username)
    user_db._ensure_phase2_schema()
    yield user_db
    user_db.close()
    master.close()


def _subject(db, exam, name, low, high, parent_id=None, level_type="System",
             dimension_id=None):
    node = db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name=name, level_type=level_type,
        parent_id=parent_id, exam_weight_low=low, exam_weight_high=high,
        weight_source="user_defined")
    if dimension_id is not None:
        db.execute("UPDATE subject_nodes SET dimension_id = ? WHERE id = ?",
                   (dimension_id, node.id))
        db.conn.commit()
    return node.id


def _unweight(db, sid):
    db.execute("UPDATE subject_nodes SET exam_weight_low = NULL, "
               "exam_weight_high = NULL WHERE id = ?", (sid,))
    db.conn.commit()


def _logged(db, exam, kind=None, on=None):
    kw = {'session_kind': kind} if kind else {}
    return db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        totals_source="logged", session_name="new",
        date_encountered=on or date.today(), **kw).id


def _typed(db, exam):
    return db.create_review_session(
        exam_context_id=exam.id, total_questions=10, total_incorrect=10,
        session_name="old", date_encountered=date.today()).id


def _add(db, session, subject_ids, right=0, wrong=0, draft=False, secondary=()):
    ids = []
    for _ in range(right):
        ids.append(db.create_question_entry(
            review_session_id=session, user_answer="", correct_answer="",
            primary_subject_ids=list(subject_ids),
            secondary_subject_ids=list(secondary), is_correct=True).id)
    for _ in range(wrong):
        kw = {} if draft else {'reflection': 'r', 'explanation': 'e'}
        ids.append(db.create_question_entry(
            review_session_id=session, user_answer="A", correct_answer="B",
            primary_subject_ids=list(subject_ids),
            secondary_subject_ids=list(secondary), **kw).id)
    return ids


def _pl(db, exam, **kw):
    return db.get_subject_exam_weight_analysis(exam.id, **kw)["points_lost"]


def _row(pl, sid):
    found = [r for r in pl["rows"] + pl["unranked"] if r["subject_id"] == sid]
    assert len(found) == 1, pl
    return found[0]


def test_the_payload_carries_points_lost_with_its_basis(db):
    exam = db.create_exam_context(exam_name="PL1")
    a = _subject(db, exam, "Alpha", 10, 14)
    s = _logged(db, exam, on=date(2026, 11, 1))
    _add(db, s, [a], right=4, wrong=6)
    pl = _pl(db, exam)
    assert (_row(pl, a)["correct"], _row(pl, a)["attempts"]) == (4, 10)
    assert pl["prior"] == {"correct": 4, "attempts": 10, "p0": 0.417}
    assert pl["basis"] == {"questions": 10, "correct": 4, "sessions": 1,
                           "since": "2026-11-01", "logged_only": True,
                           "logged_sessions_on_exam": 1}
    assert pl["m"] == 20 and pl["few_below"] == 5


def test_an_empty_exam_carries_points_lost_too(db):
    exam = db.create_exam_context(exam_name="PL2")
    pl = _pl(db, exam)
    assert pl["rows"] == [] and pl["unranked"] == []
    assert pl["basis"]["questions"] == 0 and pl["basis"]["logged_sessions_on_exam"] == 0


def test_typed_sessions_are_not_counted(db):
    """New sessions only (decision 5). The control: the typed entries are
    mistakes the By mistakes view does count."""
    exam = db.create_exam_context(exam_name="PL3")
    a = _subject(db, exam, "Alpha", 10, 14)
    _add(db, _typed(db, exam), [a], wrong=5)
    _add(db, _logged(db, exam), [a], right=2, wrong=1)
    result = db.get_subject_exam_weight_analysis(exam.id)
    assert result["subjects"][0]["mistake_count"] == 6, "the control"
    assert (_row(result["points_lost"], a)["correct"],
            _row(result["points_lost"], a)["attempts"]) == (2, 3)
    assert result["points_lost"]["basis"]["sessions"] == 1


def test_a_correct_entry_in_a_typed_session_is_not_counted(db):
    """Wave 0 refuses one through the API; written directly, it is still
    outside the pool, because the pool is the session's, not the entry's."""
    exam = db.create_exam_context(exam_name="PL4")
    a = _subject(db, exam, "Alpha", 10, 14)
    [eid] = _add(db, _typed(db, exam), [a], wrong=1)
    db.execute("UPDATE question_entries SET is_correct = 1 WHERE id = ?", (eid,))
    db.conn.commit()
    assert _row(_pl(db, exam), a)["attempts"] == 0


def test_a_secondary_tag_adds_no_attempt(db):
    exam = db.create_exam_context(exam_name="PL5")
    a = _subject(db, exam, "Alpha", 10, 14)
    b = _subject(db, exam, "Beta", 10, 14)
    _add(db, _logged(db, exam), [a], right=3, secondary=[b])
    pl = _pl(db, exam)
    assert _row(pl, a)["attempts"] == 3, "the control"
    assert _row(pl, b)["attempts"] == 0


def test_drafts_count_as_attempts(db):
    exam = db.create_exam_context(exam_name="PL6")
    a = _subject(db, exam, "Alpha", 10, 14)
    _add(db, _logged(db, exam), [a], wrong=3, draft=True)
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_entries WHERE is_draft")["n"] == 3
    assert _row(_pl(db, exam), a)["attempts"] == 3


def test_the_session_kind_filter_applies_to_counts_prior_and_basis(db):
    exam = db.create_exam_context(exam_name="PL7")
    a = _subject(db, exam, "Alpha", 10, 14)
    _add(db, _logged(db, exam, kind="practice"), [a], right=4)
    _add(db, _logged(db, exam, kind="practice_exam"), [a], wrong=6)
    everything = _pl(db, exam)
    assert _row(everything, a)["attempts"] == 10, "the control"
    practice = _pl(db, exam, session_kind="practice")
    assert (_row(practice, a)["correct"], _row(practice, a)["attempts"]) == (4, 4)
    assert practice["prior"]["attempts"] == 4
    assert practice["basis"]["sessions"] == 1
    assert practice["basis"]["logged_sessions_on_exam"] == 2


def test_an_entry_pinned_to_one_parent_does_not_reach_the_other(db):
    exam = db.create_exam_context(exam_name="PL8")
    p1 = _subject(db, exam, "P1", 10, 20)
    p2 = _subject(db, exam, "P2", 10, 20)
    shared = _subject(db, exam, "Shared", 1, 2, parent_id=p1, level_type="Topic")
    db.add_edge(p2, shared)
    ids = _add(db, _logged(db, exam), [shared], right=2, wrong=2)
    unpinned = _pl(db, exam)
    assert _row(unpinned, p2)["attempts"] == 4, "the control: unpinned reaches both"
    for eid in ids:
        db.execute("UPDATE entry_subject_mappings SET primary_parent_id = ? "
                   "WHERE question_entry_id = ?", (p1, eid))
    db.conn.commit()
    pinned = _pl(db, exam)
    assert _row(pinned, p1)["attempts"] == 4
    assert _row(pinned, p2)["attempts"] == 0


def test_an_entry_on_two_topics_counts_once_at_their_system(db):
    exam = db.create_exam_context(exam_name="PL9")
    system = _subject(db, exam, "System", 10, 20)
    t1 = _subject(db, exam, "T1", 2, 4, parent_id=system, level_type="Topic")
    t2 = _subject(db, exam, "T2", 2, 4, parent_id=system, level_type="Topic")
    _add(db, _logged(db, exam), [t1, t2], right=1, wrong=2)
    pl = _pl(db, exam)
    assert _row(pl, t1)["attempts"] == _row(pl, t2)["attempts"] == 3
    assert _row(pl, system)["attempts"] == 3
    assert pl["prior"]["attempts"] == 3


def test_archived_subjects_are_skipped(db):
    exam = db.create_exam_context(exam_name="PL10")
    a = _subject(db, exam, "Alpha", 10, 14)
    b = _subject(db, exam, "Beta", 10, 14)
    _add(db, _logged(db, exam), [b], right=3)
    _add(db, _logged(db, exam), [a], right=1)
    assert _pl(db, exam)["prior"]["attempts"] == 4, "the control"
    db.delete_subject_subtree(b)
    pl = _pl(db, exam)
    assert [r["subject_id"] for r in pl["rows"]] == [a]
    assert pl["prior"]["attempts"] == 1


def test_another_exams_entries_are_excluded(db):
    exam = db.create_exam_context(exam_name="PL11")
    other = db.create_exam_context(exam_name="PL11 other")
    a = _subject(db, exam, "Alpha", 10, 14)
    o = _subject(db, other, "Omega", 10, 14)
    _add(db, _logged(db, other), [o], wrong=5)
    _add(db, _logged(db, exam), [a], right=1)
    pl = _pl(db, exam)
    assert pl["prior"]["attempts"] == 1
    assert pl["basis"]["logged_sessions_on_exam"] == 1


def test_the_pickers_choose_rows_and_change_no_figure(db):
    """Exam-wide prior: a subject's p_hat is the same under any picker."""
    exam = db.create_exam_context(exam_name="PL12")
    d1 = db.create_dimension(exam.id, "System", 1)
    d2 = db.create_dimension(exam.id, "Task", 2)
    a = _subject(db, exam, "Cardio", 10, 14, dimension_id=d1)
    b = _subject(db, exam, "Diagnosis", 20, 30, dimension_id=d2)
    s = _logged(db, exam)
    _add(db, s, [a], right=3, wrong=1)
    _add(db, s, [b], wrong=4)
    whole = _pl(db, exam)
    one = _pl(db, exam, dimension_id=d1)
    assert [r["subject_id"] for r in one["rows"]] == [a]
    assert _row(one, a)["p_hat"] == _row(whole, a)["p_hat"]
    assert one["prior"] == whole["prior"]
    level = _pl(db, exam, dimension_id=d1, level_type="System")
    assert _row(level, a)["p_hat"] == _row(whole, a)["p_hat"]


def test_the_include_correct_switch_does_not_change_points_lost(db):
    exam = db.create_exam_context(exam_name="PL13")
    a = _subject(db, exam, "Alpha", 10, 14)
    _add(db, _logged(db, exam), [a], right=3, wrong=2)
    off = db.get_subject_exam_weight_analysis(exam.id)
    on = db.get_subject_exam_weight_analysis(exam.id, include_correct=True)
    assert off["subjects"][0]["mistake_count"] != on["subjects"][0]["mistake_count"], \
        "the control: the switch changes By mistakes"
    assert off["points_lost"] == on["points_lost"]


def test_an_unweighted_practiced_subject_is_unranked_unless_a_listed_row_is_above(db):
    exam = db.create_exam_context(exam_name="PL14")
    system = _subject(db, exam, "System", 10, 20)
    under = _subject(db, exam, "Under", 1, 1, parent_id=system, level_type="Topic")
    loose = _subject(db, exam, "Loose", 1, 1)
    idle = _subject(db, exam, "Idle", 1, 1)
    for sid in (under, loose, idle):
        _unweight(db, sid)
    s = _logged(db, exam)
    _add(db, s, [under], right=1)
    _add(db, s, [loose], wrong=2)
    pl = _pl(db, exam)
    assert [r["subject_id"] for r in pl["unranked"]] == [loose]
    assert pl["unranked"][0]["status"] == "no_weight"
    assert _row(pl, system)["attempts"] == 1, "Under's answer counts at System"
    assert idle not in {r["subject_id"] for r in pl["unranked"]}


def test_not_yet_practiced_and_few_questions_are_labeled(db):
    exam = db.create_exam_context(exam_name="PL15")
    a = _subject(db, exam, "Alpha", 10, 14)
    b = _subject(db, exam, "Beta", 10, 14)
    c = _subject(db, exam, "Gamma", 10, 14)
    s = _logged(db, exam)
    _add(db, s, [b], right=2, wrong=2)
    _add(db, s, [c], right=3, wrong=2)
    pl = _pl(db, exam)
    assert {r["subject_id"]: r["status"] for r in pl["rows"]} == {
        a: "not_practiced", b: "few_questions", c: "ranked"}


def test_by_mistakes_is_unchanged_with_only_typed_sessions(db):
    """Characterization: the By mistakes half of the payload does not move
    because points lost was added beside it."""
    exam = db.create_exam_context(exam_name="PL16")
    a = _subject(db, exam, "Alpha", 2, 4)
    _subject(db, exam, "Beta", 20, 30)
    _add(db, _typed(db, exam), [a], wrong=4)
    result = db.get_subject_exam_weight_analysis(exam.id)
    assert result["weight_statement"]["sentences"][0] == (
        "4 of your 4 mistakes (100%) are in one subject, Alpha, worth "
        "2–4% of the exam.")
    assert {s["subject_name"]: s["mistake_count"] for s in result["subjects"]} == {
        "Alpha": 4, "Beta": 0}
    assert result["points_lost"]["basis"]["questions"] == 0


def test_biggest_unknowns_follow_the_pickers_and_skip_unweighted(db):
    """The owner's selection on real counts: not practiced and few
    questions, by band, within the listed rows, never an unweighted one."""
    exam = db.create_exam_context(exam_name="PL17")
    d1 = db.create_dimension(exam.id, "System", 1)
    d2 = db.create_dimension(exam.id, "Task", 2)
    heavy = _subject(db, exam, "Heavy", 20, 30, dimension_id=d1)
    few = _subject(db, exam, "Few", 10, 14, dimension_id=d1)
    known = _subject(db, exam, "Known", 40, 50, dimension_id=d1)
    task = _subject(db, exam, "Task untouched", 30, 40, dimension_id=d2)
    loose = _subject(db, exam, "Loose", 1, 1, dimension_id=d1)
    _unweight(db, loose)
    s = _logged(db, exam)
    _add(db, s, [few], right=1, wrong=2)
    _add(db, s, [known], right=3, wrong=3)
    _add(db, s, [loose], wrong=1)
    whole = _pl(db, exam)
    assert [r["subject_id"] for r in whole["unknowns"]] == [task, heavy, few]
    assert whole["unknowns"][1]["weight_source"] == "user_defined"
    assert loose in {r["subject_id"] for r in whole["unranked"]}, "the control"
    one = _pl(db, exam, dimension_id=d1)
    assert [r["subject_id"] for r in one["unknowns"]] == [heavy, few]
    assert known not in {r["subject_id"] for r in whole["unknowns"]}
    assert _row(whole, known)["rank"] == 1, "the control: Known tops the list"


def test_an_empty_exam_has_no_unknowns(db):
    exam = db.create_exam_context(exam_name="PL18")
    assert _pl(db, exam)["unknowns"] == []
