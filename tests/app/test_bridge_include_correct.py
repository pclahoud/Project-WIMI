"""The bridge half of #831 Wave 1: every mistake slot passes the switch
through, and the per-view switch is stored and refused through two slots.

The domain policy is pinned surface by surface in
``tests/database/test_correct_policy_by_surface.py``; this file checks only
that a page's ``include_correct`` reaches it (an absent key counts mistakes)
and that the switch slots keep their contract.
"""
from __future__ import annotations

import json

import pytest

from app.bridge import DatabaseBridge
from app.bridge_helpers import include_correct_param
from tests.database.test_correct_policy_by_surface import (
    CARDIO, RENAL_ALL, RENAL_MISTAKES, build_seed,
)


@pytest.fixture
def seeded(tmp_path):
    s = build_seed(tmp_path / "bridge_correct.db", cross_dimensions=True)
    s["bridge"] = DatabaseBridge(user_db=s["db"])
    yield s
    s["db"].close()


def _call(bridge, slot, params):
    payload = json.loads(getattr(bridge, slot)(json.dumps(params)))
    assert payload["success"], payload
    return payload["data"]


def _both(s, slot, params, read):
    """(default, with the switch) through the bridge."""
    off = read(_call(s["bridge"], slot, dict(params)))
    on = read(_call(s["bridge"], slot, {**params, "include_correct": True}))
    return off, on


def test_the_param_reader_is_off_unless_asked():
    assert include_correct_param({}) is False
    assert include_correct_param({"include_correct": True}) is True
    assert include_correct_param({"includeCorrect": True}) is True
    # Only a real true turns it on: a string from a careless caller does not.
    assert include_correct_param({"include_correct": "false"}) is False
    assert include_correct_param(None) is False


@pytest.mark.parametrize("slot,params,read,expected", [
    ("getAnalyticsOverview", {}, lambda d: d["total_entries"],
     (CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL)),
    ("getSubjectAnalytics", {}, lambda d: {r["subject_name"]: r for r in d}
     ["CP Renal"]["mistake_count"], (RENAL_MISTAKES, RENAL_ALL)),
    ("getTopSystemAndTopic", {}, lambda d: d["top_topic"]["subject_name"],
     ("CP Cardio", "CP Renal")),
    ("getTagAnalytics", {}, lambda d: d["total_tagged"],
     (CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL)),
    ("getDifficultyDistribution", {}, lambda d: d["distribution"]["5"]["count"]
     if "5" in d["distribution"] else d["distribution"][5]["count"], (0, 3)),
    ("getSourceComparison", {}, lambda d: d["total_entries"],
     (CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL)),
    ("getSubjectHierarchyWithMistakes", {}, lambda d: d["distinct_entries"],
     (CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL)),
])
def test_exam_wide_slots_pass_the_switch(seeded, slot, params, read, expected):
    params = {"exam_context_id": seeded["exam_id"], **params}
    assert _both(seeded, slot, params, read) == expected


def test_deep_dive_and_difficulty_time_pass_the_switch(seeded):
    s = seeded
    dd = {"subject_id": s["renal_id"], "exam_context_id": s["exam_id"]}
    assert _both(s, "getSubjectDeepDive", dd, lambda d: d["total_mistakes"]) == (
        RENAL_MISTAKES, RENAL_ALL)
    assert _both(s, "getDifficultyTimeQuadrants", dd, lambda d: d["total"]) == (
        RENAL_MISTAKES, RENAL_ALL)


def test_weight_card_passes_the_switch_in_its_own_spelling(seeded):
    s = seeded
    read = lambda d: {x["subject_name"]: x for x in d["subjects"]}["CP Renal"]["mistake_count"]  # noqa: E731
    params = {"examContextId": s["exam_id"], "dimensionId": s["systems"]}
    off = read(_call(s["bridge"], "getSubjectExamWeightAnalysis", params))
    on = read(_call(s["bridge"], "getSubjectExamWeightAnalysis",
                    {**params, "includeCorrect": True}))
    assert (off, on) == (RENAL_MISTAKES, RENAL_ALL)


def test_dimension_slots_pass_the_switch(seeded):
    s = seeded
    perf = {"exam_context_id": s["exam_id"], "dimension_id": s["systems"]}
    assert _both(s, "getDimensionPerformance", perf,
                 lambda d: {n["name"]: n for n in d["nodes"]}["CP Renal"]["direct_entries"]
                 ) == (RENAL_MISTAKES, RENAL_ALL)
    cross = {"exam_context_id": s["exam_id"], "dimension_a_id": s["systems"],
             "dimension_b_id": s["disciplines"], "level_type_a": "Topic"}
    assert _both(s, "getCrossDimensionPerformance", cross,
                 lambda d: sum(c["count"] for c in d["matrix"]
                               if c["dim_a_hierarchy_id"] == s["renal_id"])
                 ) == (RENAL_MISTAKES, RENAL_ALL)
    cell = {"exam_context_id": s["exam_id"], "hierarchy_a_id": s["renal_id"],
            "dimension_a_id": s["systems"], "hierarchy_b_id": s["physio_id"],
            "dimension_b_id": s["disciplines"]}
    assert _both(s, "getIntersectionEntries", cell, len) == (RENAL_MISTAKES, RENAL_ALL)
    recs = {"exam_context_id": s["exam_id"], "dimension_a_id": s["systems"],
            "dimension_b_id": s["disciplines"], "level_type_a": "Topic"}
    assert _both(s, "getWeightedStudyRecommendations", recs,
                 lambda d: d[0]["dim_a_value"]) == ("CP Cardio", "CP Renal")


def test_related_subjects_takes_the_switch_in_both_arities(seeded):
    """Related Topics to Review (entry detail) gained its own switch (owner
    2026-11-19). The pre-#831 three-argument call still counts mistakes;
    the four-argument one carries the switch. Both are registered."""
    s = seeded
    bridge = s["bridge"]

    def renal(raw):
        payload = json.loads(raw)
        assert payload["success"], payload
        return {r["name"]: r for r in payload["data"]}["CP Renal"]["entry_count"]

    args = (s["cardio_id"], s["exam_id"], 10)
    assert renal(bridge.getRelatedSubjects(*args)) == RENAL_MISTAKES
    assert renal(bridge.getRelatedSubjects(*args, False)) == RENAL_MISTAKES
    assert renal(bridge.getRelatedSubjects(*args, True)) == RENAL_ALL
    sigs = getattr(type(bridge).getRelatedSubjects, "__pyqtSignature__", None)
    if sigs is not None:
        assert len(sigs) == 2, sigs
    saved = json.loads(bridge.setIncludeCorrectForView(
        "entry_detail.related_topics", True))
    assert saved["success"], saved


def test_the_switch_is_remembered_per_view(seeded):
    bridge = seeded["bridge"]
    first = json.loads(bridge.getIncludeCorrectByView())
    assert first["success"] and first["data"]["views"] == {}
    saved = json.loads(bridge.setIncludeCorrectForView("analytics.by_subject", True))
    assert saved["success"]
    assert saved["data"]["views"] == {"analytics.by_subject": True}
    again = json.loads(bridge.getIncludeCorrectByView())
    assert again["data"]["views"] == {"analytics.by_subject": True}
    bridge.setIncludeCorrectForView("analytics.by_subject", False)
    assert json.loads(bridge.getIncludeCorrectByView())["data"]["views"] == {
        "analytics.by_subject": False}


def test_an_unknown_view_is_refused_with_a_sentence(seeded):
    bridge = seeded["bridge"]
    payload = json.loads(bridge.setIncludeCorrectForView("analytics.nowhere", True))
    assert payload["success"] is False
    assert "analytics.nowhere" in payload["error"]
    assert json.loads(bridge.getIncludeCorrectByView())["data"]["views"] == {}


def test_the_switch_slots_need_a_profile():
    bridge = DatabaseBridge(user_db=None)
    assert json.loads(bridge.getIncludeCorrectByView())["success"] is False
    assert json.loads(bridge.setIncludeCorrectForView("deep_dive", True))["success"] is False
