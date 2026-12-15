"""#831 Wave 3 through the bridge: ``points_lost`` survives
``getSubjectExamWeightAnalysis``, and the weight card's remembered view is
stored and refused through its two slots."""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.bridge import DatabaseBridge
from database.domains.preferences import PREFERENCE_REFUSALS
from database.exceptions import ValidationError
from database.user_db import UserDatabase


@pytest.fixture
def ctx(tmp_path):
    db = UserDatabase(tmp_path / "w3.db", user_id=1, username="w3_user")
    exam = db.create_exam_context(exam_name="W3 Exam", exam_description="")
    sid = db.create_subject_node_with_weight(
        exam_context="W3 Exam", name="Cardio", level_type="System",
        exam_weight_low=10, exam_weight_high=14, weight_source="official").id
    s = db.create_review_session(exam_context_id=exam.id, total_questions=None,
                                 total_incorrect=None, totals_source="logged",
                                 date_encountered=date(2026, 11, 2))
    for _ in range(3):
        db.create_question_entry(review_session_id=s.id, user_answer="",
                                 correct_answer="", primary_subject_ids=[sid],
                                 is_correct=True)
    db.create_question_entry(review_session_id=s.id, user_answer="A", correct_answer="B",
                             reflection="r", explanation="e", primary_subject_ids=[sid])
    yield {"db": db, "exam": exam, "sid": sid, "bridge": DatabaseBridge(user_db=db)}
    db.close()


def _ok(raw):
    payload = json.loads(raw)
    assert payload["success"], payload
    return payload.get("data")


def test_points_lost_survives_the_bridge(ctx):
    data = _ok(ctx["bridge"].getSubjectExamWeightAnalysis(
        json.dumps({"exam_context_id": ctx["exam"].id})))
    pl = data["points_lost"]
    [row] = pl["rows"]
    assert (row["subject_id"], row["correct"], row["attempts"]) == (ctx["sid"], 3, 4)
    assert row["weight_source"] == "official"
    assert pl["basis"]["since"] == "2026-11-02"
    assert pl["basis"]["questions"] == 4


def test_the_view_is_unset_then_remembered(ctx):
    b = ctx["bridge"]
    assert _ok(b.getWeightCardView()) == {"view": None}
    assert _ok(b.setWeightCardView("by_mistakes")) == {"view": "by_mistakes"}
    assert _ok(b.getWeightCardView()) == {"view": "by_mistakes"}
    assert _ok(b.setWeightCardView("points_lost")) == {"view": "points_lost"}
    assert ctx["db"].get_weight_card_view() == "points_lost"


@pytest.mark.parametrize("bad", ["", "Points lost", "quadrants"])
def test_an_unknown_view_is_refused_with_a_sentence(ctx, bad):
    payload = json.loads(ctx["bridge"].setWeightCardView(bad))
    assert payload["success"] is False
    assert "points_lost" in payload["error"] and "by_mistakes" in payload["error"]
    assert ctx["db"].get_weight_card_view() is None


def test_a_value_no_wimi_wrote_reads_as_unset(ctx):
    db = ctx["db"]
    db.get_preferences()
    with db.transaction():
        db.execute("UPDATE user_preferences SET weight_card_view = 'sideways'")
    assert db.get_weight_card_view() is None


def test_a_flat_save_cannot_write_it(ctx):
    with pytest.raises(ValidationError):
        ctx["db"].update_preferences(weight_card_view="by_mistakes")
    assert "weight_card_view" in PREFERENCE_REFUSALS
