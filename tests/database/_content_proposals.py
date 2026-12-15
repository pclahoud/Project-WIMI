"""Shared seed for the #984 Wave 4 proposal tests.

Builds a real profile through the public API: an exam with a listed error
type and an unlisted one, a small tree where ``HTN`` has TWO parents (so a
new entry on it needs a parent context, Stage 9 polish), a single-parent
``CHF``, and one review session.

The review-session operation an entry may depend on (decision 17) is Wave
3's real one; the stand-in that stood here while Wave 3 was on a parallel
branch is gone, because it carried the wrong name and hid that.
"""
from __future__ import annotations

from datetime import date


def seed(db):
    exam = db.create_exam_context(exam_name="Step 1", exam_description="",
                                  hierarchy_levels=["System", "Topic", "Subtopic"])
    cardio = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                    level_type="System", exam_weight_low=10,
                                    exam_weight_high=15)
    renal = db.create_subject_node(exam_context=exam.exam_name, name="Renal",
                                   level_type="System", exam_weight_low=5,
                                   exam_weight_high=10)
    htn = db.create_subject_node(exam_context=exam.exam_name, name="HTN",
                                 level_type="Topic", parent_id=cardio.id)
    db.add_edge(renal.id, htn.id)
    chf = db.create_subject_node(exam_context=exam.exam_name, name="CHF",
                                 level_type="Topic", parent_id=cardio.id)
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=40, total_incorrect=4,
        session_name="Block 1", date_encountered=date(2026, 11, 1))
    db.seed_default_tags(exam.exam_name)
    listed = db.get_tags_by_exam(exam.exam_name)
    groups = {r["id"] for r in db.fetchall("SELECT id FROM tags WHERE IFNULL(is_group,0)=1")}
    listed = [t for t in listed if t.id not in groups]
    other = db.create_exam_context(exam_name="Step 2", exam_description="",
                                   hierarchy_levels=["System"])
    unlisted = db.create_tag(other.exam_name, "Only on Step 2")
    return {"exam": exam, "cardio": cardio, "renal": renal, "htn": htn, "chf": chf,
            "session": session, "tag": listed[0], "unlisted": unlisted}
