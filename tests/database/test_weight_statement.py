"""The weight card's statement about where the mistakes sit (#146, option d).

Owner's decision, 2026-11-17: the card stops reporting a 0-100 efficiency
score and a rating, and says something concrete -- *"Your mistakes are
concentrated in 3 subjects worth 8% of the exam."* The quadrants stay.

Two halves. The pure function, ``build_weight_statement``, over realistic
blueprints and the degenerate cases; and the database layer's preparation of
its rows (``AdvancedAnalyticsMixin._weight_statement``), which is where the
distinct counting, the ancestor pruning, the §5.4 pin and the draft rule live.

Each rule this keeps has a test that fails without it:

* #64: a band reads as a band and nothing is divided by the blueprint total;
* #831: no sentence says accuracy, strong, weak, good or bad;
* #828: below ``min_mistakes_to_flag`` it concludes nothing;
* #12: drafts count;
* #6/#468: mistakes are counted distinct, a parent and its child are never
  both named, and an entry pinned to one parent does not reach the other.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from database.domains._weight_statement import (
    build_weight_statement,
    format_band,
    format_share,
    join_names,
)
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

REPO = Path(__file__).resolve().parents[2]

# ==================== blueprints ====================

#: A 15-row table shaped like USMLE Step 2 CK's "System" table as #146
#: measured it: bands of 1-14%, midpoints summing to ~118%, so the
#: blueprint is NOT 100% (#64) -- reconstructed, not copied.
STEP2_SHAPED = [
    ("Cardiovascular", 10, 14), ("Respiratory", 9, 13),
    ("Gastrointestinal", 8, 12), ("Renal & Urinary", 6, 10),
    ("Reproductive", 8, 12), ("Endocrine", 6, 10),
    ("Blood & Lymphoreticular", 4, 8), ("Nervous System", 8, 12),
    ("Musculoskeletal", 5, 9), ("Skin", 2, 5),
    ("Behavioral Health", 9, 13), ("Immune", 2, 4),
    ("Multisystem", 4, 8), ("Nutrition", 1, 4), ("Pregnancy", 5, 9),
]


def _outline_blueprint():
    """The synthetic outline fixture's 21 roots with banded weights.

    The fixture carries names, not weights; each root gets a 2-6% band so
    the blueprint totals 42-126%, deliberately nowhere near 100%."""
    data = json.loads((REPO / "tests/fixtures/exam_outline.json").read_text("utf-8"))
    return [(r["name"], 2 + i % 3, 4 + i % 3 + 1) for i, r in enumerate(data["roots"])]


class _Ids:
    def __init__(self):
        self.n = 0

    def take(self, k):
        out = set(range(self.n, self.n + k))
        self.n += k
        return out


def _rows(blueprint, counts):
    ids = _Ids()
    return [{"subject_id": i, "name": n, "low": lo, "high": hi,
             "entry_ids": ids.take(c)}
            for i, ((n, lo, hi), c) in enumerate(zip(blueprint, counts))]


def _text(result):
    return " ".join(result["sentences"])


# ==================== formatting ====================

def test_a_band_reads_as_a_band():
    assert format_band(6, 10) == "6–10%"
    assert format_band(8, 8) == "8%"
    assert format_band(7.5, 12.5) == "7.5–12.5%"
    assert format_band(0, 0) == "0%"


def test_a_share_is_never_zero_while_a_count_is_not():
    assert format_share(1, 400) == "under 1%"
    assert format_share(0, 400) == "0%"
    assert format_share(3, 4) == "75%"


def test_names_join_in_plain_english():
    assert join_names(["A"]) == "A"
    assert join_names(["A", "B"]) == "A and B"
    assert join_names(["A", "B", "C"]) == "A, B and C"


# ==================== the statement on realistic blueprints ====================

def test_mistakes_piled_in_light_subjects_are_named_with_their_band():
    """The owner's example, on the Step 2 shape: most mistakes in Skin and
    Immune, which the exam weights at 2-5% and 2-4%."""
    counts = [0] * 15
    counts[9], counts[11], counts[12] = 10, 8, 6   # Skin, Immune, Multisystem
    result = build_weight_statement(_rows(STEP2_SHAPED, counts), 24, 3)
    assert result["kind"] == "concentrated"
    assert result["sentences"][0] == (
        "18 of your 24 mistakes (75%) are in 2 subjects worth 4–9% of "
        "the exam: Skin and Immune.")
    assert result["sentences"][1] == (
        "That is a larger share of your mistakes than their weight in the exam.")
    # The heaviest subject with no mistakes is the gap the other way.
    assert result["sentences"][2] == (
        "Cardiovascular is worth 10–14% of the exam and holds none of "
        "your mistakes.")
    assert (result["weight_low"], result["weight_high"]) == (4.0, 9.0)


def test_one_subject_holding_most_mistakes_is_said_in_the_singular():
    counts = [0] * 15
    counts[0], counts[1] = 9, 3
    result = build_weight_statement(_rows(STEP2_SHAPED, counts), 12, 3)
    assert result["sentences"][0] == (
        "9 of your 12 mistakes (75%) are in one subject, Cardiovascular, "
        "worth 10–14% of the exam.")
    assert result["sentences"][1] == (
        "That is a larger share of your mistakes than its weight in the exam.")


def test_mistakes_spread_like_the_blueprint_are_called_spread():
    """Mistakes in proportion to the midpoints: no small set holds half."""
    counts = [round((lo + hi) / 2) for _, lo, hi in STEP2_SHAPED]
    total = sum(counts)
    result = build_weight_statement(_rows(STEP2_SHAPED, counts), total, 3)
    assert result["kind"] == "spread"
    assert result["sentences"][0].startswith("Your mistakes are spread out: it takes ")
    assert f"of the 15 subjects listed here to hold half of your {total}." in result["sentences"][0]
    assert result["subjects_to_half"] > 4


def test_the_outline_fixture_blueprint_reads_the_same_way():
    blueprint = _outline_blueprint()
    assert len(blueprint) == 21
    counts = [0] * 21
    counts[3], counts[7], counts[11] = 5, 4, 3
    counts[0] = 2
    result = build_weight_statement(_rows(blueprint, counts), 14, 3)
    assert result["kind"] == "concentrated"
    names = [s["name"] for s in result["subjects"]]
    assert names == [blueprint[3][0], blueprint[7][0]]
    assert result["mistakes_held"] == 9


def test_half_out_of_reach_says_where_the_rest_are():
    counts = [0] * 15
    counts[0], counts[1] = 2, 2
    result = build_weight_statement(_rows(STEP2_SHAPED, counts), 20, 3)
    assert result["kind"] == "below_half"
    assert result["sentences"][0] == (
        "Fewer than half of your 20 mistakes are in the subjects listed "
        "here: 4 are, and the rest are in subjects without an exam weight "
        "or outside this list.")


# ==================== degenerate cases ====================

def test_no_weighted_subjects():
    result = build_weight_statement([], 12, 3)
    assert result["kind"] == "no_weights"
    assert result["sentences"] == [
        "None of the subjects here has an exam weight, so there is nothing "
        "to set your mistakes against."]


def test_no_mistakes():
    result = build_weight_statement(_rows(STEP2_SHAPED, [0] * 15), 0, 3)
    assert result["kind"] == "no_mistakes"
    assert result["sentences"] == [
        "No mistakes are logged on this exam yet, so there is nothing to "
        "set against its weights."]


def test_mistakes_but_none_in_a_weighted_subject():
    result = build_weight_statement(_rows(STEP2_SHAPED, [0] * 15), 7, 3)
    assert result["kind"] == "none_weighted"
    assert result["sentences"] == [
        "None of your 7 mistakes is in a subject listed here, so there is "
        "nothing to set against their weights."]


@pytest.mark.parametrize("held, floor, expected", [
    (1, 3, "1 mistake is in the subjects listed here, fewer than the 3 set "
           "in Settings as enough to be a pattern, so this card draws no "
           "conclusion yet."),
    (4, 5, "4 mistakes are in the subjects listed here, fewer than the 5 "
           "set in Settings as enough to be a pattern, so this card draws no "
           "conclusion yet."),
])
def test_too_few_mistakes_draw_no_conclusion(held, floor, expected):
    """#828. And no subject is named, not even the gap."""
    counts = [0] * 15
    counts[0] = held
    result = build_weight_statement(_rows(STEP2_SHAPED, counts), held, floor)
    assert result["kind"] == "too_few"
    assert result["sentences"] == [expected]


def test_the_floor_is_the_exams_setting_not_a_constant():
    counts = [0] * 15
    counts[0] = 4
    rows = _rows(STEP2_SHAPED, counts)
    assert build_weight_statement(rows, 4, 4)["kind"] == "concentrated"
    assert build_weight_statement(rows, 4, 5)["kind"] == "too_few"


def test_a_single_weighted_subject():
    result = build_weight_statement(_rows([("Only", 100, 100)], [6]), 6, 3)
    assert result["sentences"][0] == (
        "6 of your 6 mistakes (100%) are in one subject, Only, worth 100% of "
        "the exam.")
    assert len(result["sentences"]) == 1, "inside its band: no comparison"


def test_one_entry_on_two_subjects_is_counted_once():
    """Distinct, never summed (#6): the same three entries on two subjects."""
    rows = [{"subject_id": 1, "name": "A", "low": 5, "high": 5, "entry_ids": {1, 2, 3}},
            {"subject_id": 2, "name": "B", "low": 5, "high": 5, "entry_ids": {1, 2, 3}},
            {"subject_id": 3, "name": "C", "low": 5, "high": 5, "entry_ids": {4}}]
    result = build_weight_statement(rows, 6, 3)
    assert result["weighted_mistakes"] == 4
    assert result["mistakes_held"] == 3
    assert [s["name"] for s in result["subjects"]] == ["A"], (
        "B adds nothing A does not already hold, so it must not be named")


# ==================== the rules, checked across every case ====================

def _every_case():
    out = []
    for counts in ([0] * 9 + [10, 0, 8, 6, 0, 0], [3] * 15, [0] * 15,
                   [1] + [0] * 14, [9, 3] + [0] * 13, [2, 2] + [0] * 13):
        for total in (sum(counts), sum(counts) * 3, 0):
            out.append(build_weight_statement(_rows(STEP2_SHAPED, counts), total, 3))
    out.append(build_weight_statement([], 0, 3))
    return out


def test_no_sentence_speaks_of_accuracy_or_judges_the_student():
    """#831: these are counts of mistakes. Nothing here may read as a
    verdict on how well the student knows a subject."""
    banned = re.compile(
        r"\b(accura\w*|correct|strong\w*|weak\w*|good|bad|excellent|poor|"
        r"efficien\w*|score\w*|rating)\b", re.I)
    for result in _every_case():
        for sentence in result["sentences"]:
            assert not banned.search(sentence), sentence


def test_one_to_three_sentences_with_no_capitals_styling():
    for result in _every_case():
        assert 1 <= len(result["sentences"]) <= 3, result
        for sentence in result["sentences"]:
            assert sentence == sentence.strip() and sentence.endswith(".")
            # No shouted words (#733); subject names are the student's own.
            assert not re.search(r"\b[A-Z]{4,}\b", sentence), sentence


def test_nothing_is_rescaled_by_the_blueprint_total():
    """#64. The same rows on a blueprint scaled to 100% would read
    differently if anything normalised; here the band is the rows' own sum."""
    counts = [0] * 15
    counts[9], counts[11] = 10, 8
    result = build_weight_statement(_rows(STEP2_SHAPED, counts), 36, 3)
    assert (result["weight_low"], result["weight_high"]) == (4.0, 9.0)
    assert "4–9%" in result["sentences"][0]


# ==================== the database layer ====================

@pytest.fixture
def db(tmp_path):
    master = MasterDatabase(data_dir=tmp_path)
    user = master.create_user(username="wsuser", display_name="WS", user_types=["student"])
    user_db = UserDatabase(db_path=master.ensure_user_database(user.id),
                           user_id=user.id, username=user.username)
    user_db._ensure_phase2_schema()
    yield user_db
    user_db.close()
    master.close()


def _subject(db, exam, name, low, high, parent_id=None, source="user_defined",
             level_type="System"):
    return db.create_subject_node_with_weight(
        exam_context=exam.exam_name, name=name, level_type=level_type,
        parent_id=parent_id, exam_weight_low=low, exam_weight_high=high,
        weight_source=source).id


def _entries(db, exam, subject_ids, n=1, draft=False):
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=n, total_incorrect=n,
        session_name="s", date_encountered=date.today())
    ids = []
    for i in range(n):
        if draft:
            entry = db.create_question_entry(session.id, "A", "B",
                                             primary_subject_ids=list(subject_ids))
        else:
            entry = db.create_question_entry(
                session.id, "A", "B", reflection="r", explanation="e",
                primary_subject_ids=list(subject_ids))
        ids.append(entry.id)
    return ids


def test_the_payload_carries_the_statement_and_no_score(db):
    exam = db.create_exam_context(exam_name="WS1")
    a = _subject(db, exam, "Alpha", 2, 4)
    _subject(db, exam, "Beta", 20, 30)
    _entries(db, exam, [a], n=4)
    result = db.get_subject_exam_weight_analysis(exam.id)
    assert not [k for k in result if "efficiency" in k], result.keys()
    assert result["weight_statement"]["sentences"] == [
        "4 of your 4 mistakes (100%) are in one subject, Alpha, worth "
        "2–4% of the exam.",
        "That is a larger share of your mistakes than its weight in the exam.",
        "Beta is worth 20–30% of the exam and holds none of your mistakes.",
    ]


def test_an_empty_exam_carries_a_statement_too(db):
    exam = db.create_exam_context(exam_name="WS2")
    result = db.get_subject_exam_weight_analysis(exam.id)
    assert result["weight_statement"]["kind"] == "no_weights"


def test_drafts_count(db):
    """#12. Three drafts are three mistakes."""
    exam = db.create_exam_context(exam_name="WS3")
    a = _subject(db, exam, "Alpha", 5, 10)
    _entries(db, exam, [a], n=3, draft=True)
    assert db.fetchone("SELECT COUNT(*) AS n FROM question_entries "
                       "WHERE is_draft")["n"] == 3, "the control: they are drafts"
    statement = db.get_subject_exam_weight_analysis(exam.id)["weight_statement"]
    assert statement["kind"] == "concentrated"
    assert statement["mistakes_held"] == 3


def test_a_parent_and_its_child_are_never_both_named(db):
    """Without a level the card lists every depth, and the parent's figure
    already includes its child's (#468). Only the parent is a candidate."""
    exam = db.create_exam_context(exam_name="WS4")
    parent = _subject(db, exam, "Parent", 20, 30)
    child = _subject(db, exam, "Child", 2, 4, parent_id=parent, level_type="Topic")
    _subject(db, exam, "Other", 10, 20)
    _entries(db, exam, [child], n=5)
    result = db.get_subject_exam_weight_analysis(exam.id)
    names_on_card = {s["subject_name"] for s in result["subjects"]}
    assert {"Parent", "Child"} <= names_on_card, "the control: both rows are listed"
    statement = result["weight_statement"]
    assert [s["name"] for s in statement["subjects"]] == ["Parent"]
    assert statement["subjects_compared"] == 2


def test_an_entry_on_two_subjects_is_one_mistake(db):
    exam = db.create_exam_context(exam_name="WS5")
    a = _subject(db, exam, "Alpha", 5, 10)
    b = _subject(db, exam, "Beta", 5, 10)
    _entries(db, exam, [a, b], n=4)
    statement = db.get_subject_exam_weight_analysis(exam.id)["weight_statement"]
    assert statement["weighted_mistakes"] == 4
    assert statement["mistakes_held"] == 4
    assert len(statement["subjects"]) == 1


def test_an_entry_pinned_to_one_parent_does_not_reach_the_other(db):
    """§5.4, the rollup's own rule: a shared child's entry pinned to P1
    reaches P1 only."""
    exam = db.create_exam_context(exam_name="WS6")
    p1 = _subject(db, exam, "P1", 10, 20)
    p2 = _subject(db, exam, "P2", 10, 20)
    shared = _subject(db, exam, "Shared", 0, 0, parent_id=p1, level_type="Topic")
    db.execute("UPDATE subject_nodes SET exam_weight_low = NULL, "
               "exam_weight_high = NULL WHERE id = ?", (shared,))
    db.conn.commit()
    db.add_edge(p2, shared)
    ids = _entries(db, exam, [shared], n=4)
    for eid in ids:
        db.execute("UPDATE entry_subject_mappings SET primary_parent_id = ? "
                   "WHERE question_entry_id = ?", (p1, eid))
    db.conn.commit()
    statement = db.get_subject_exam_weight_analysis(exam.id)["weight_statement"]
    assert [s["name"] for s in statement["subjects"]] == ["P1"]
    assert statement["widest_gap"]["name"] == "P2"
    assert statement["widest_gap"]["mistakes"] == 0


@pytest.mark.parametrize("source", ["official", "user_defined",
                                    "derived", "user_estimate"])
def test_provenance_does_not_change_a_word(db, source):
    """#133's rule, carried over: weight_source describes the measuring
    stick, so the statement about the student never reads it."""
    exam = db.create_exam_context(exam_name=f"WS7 {source}")
    a = _subject(db, exam, "Alpha", 5, 10, source=source)
    _subject(db, exam, "Beta", 20, 30, source=source)
    _entries(db, exam, [a], n=3)
    statement = db.get_subject_exam_weight_analysis(exam.id)["weight_statement"]
    assert statement["sentences"][0] == (
        "3 of your 3 mistakes (100%) are in one subject, Alpha, worth "
        "5–10% of the exam.")


def test_the_exams_minimum_is_read(db):
    exam = db.create_exam_context(exam_name="WS8")
    a = _subject(db, exam, "Alpha", 5, 10)
    _entries(db, exam, [a], n=4)
    assert db.get_subject_exam_weight_analysis(exam.id)["weight_statement"]["kind"] == "concentrated"
    db.update_exam_analytics_config(exam.id, {"min_mistakes_to_flag": 5})
    assert db.get_subject_exam_weight_analysis(exam.id)["weight_statement"]["kind"] == "too_few"


def test_the_retired_score_is_gone_from_the_database_layer():
    """#146: retired, not hidden. The functions, the trend stub and its
    bridge slot are deleted; a sweep that "restores" one fails here."""
    import database.domains.analytics_advanced as aa
    from database.domains.analytics_advanced import AdvancedAnalyticsMixin as M
    for name in ("_calculate_efficiency_score", "_get_efficiency_rating",
                 "_build_efficiency_band", "get_study_efficiency_trends"):
        assert not hasattr(M, name), name
    assert "efficiency_score'" not in Path(aa.__file__).read_text("utf-8")
    from app.bridge_domains.weights import WeightBridgeMixin
    assert not hasattr(WeightBridgeMixin, "getStudyEfficiencyTrends")
