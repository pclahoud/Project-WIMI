"""The correct-entry policy, pinned one surface at a time (#831).

The owner's decision, 2026-11-17 (#831 comments 14250-14263): WIMI now logs
questions answered correctly in a new session, and

    **every view that counts mistakes keeps counting mistakes by default,**
    with a remembered *Include correct answers* switch per view. Goals count
    finished mistakes only.

This file follows ``test_draft_policy_by_surface.py`` (#12): one test per
surface and per direction, never consolidated, because a single assertion
goes green again the moment one surface drifts, and a per-surface one names
the surface that broke.

Wave 0 landed every surface's two tests as strict xfails; Wave 1 fixed
them one surface at a time and removed the markers with the control that
read every surface unfiltered. Each switch test now reads both figures on
one seed, so a reader that cannot find its number cannot pass either way.
The goal tests are Wave 0's own.

The seed
--------
One exam, three dimensions (so the cross-dimension, intersection, interaction
and triple surfaces have a cell), one bank, one **logged** session (a typed
session refuses a correct entry):

* ``CP Cardio``: 2 incorrect entries, both complete.
* ``CP Renal``: 1 incorrect entry and 3 **correct** ones. Each correct entry
  has only its subjects, an error type, difficulty 5, a time spent and a
  pinned ``primary_parent_id``, so no surface can drop it for a reason other
  than ``is_correct``.

So Cardio leads by default (2 to 1) and Renal leads with the switch on (4 to
2), which is what tests the "top" surfaces. Every entry is also filed under
``CP Physiology`` (Disciplines) and ``CP Diagnosis`` (Tasks).

The completeness guard at the bottom,
``test_every_entry_count_states_its_correct_policy``, scans the counting
domains for SQL over ``question_entries`` and fails on any that neither
mentions ``is_correct`` nor sits on the allow-list with a reason. It is the
guard against "a surface that forgets", modelled on
``test_no_bare_commit_inside_a_transaction.py``.
"""
from __future__ import annotations

import ast
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from database.user_db import UserDatabase

RENAL_MISTAKES = 1
RENAL_ALL = 4
CARDIO = 2


# ---------------------------------------------------------------- fixture


def build_seed(path, cross_dimensions=False):
    db = UserDatabase(path, user_id=1, username="cp_user")
    exam = db.create_exam_context(
        exam_name="Correct Policy Exam",
        exam_description="#831: the correct-entry policy per surface",
        hierarchy_levels=["System", "Topic"],
    )
    systems = db.create_dimension(exam_id=exam.id, name="Systems",
                                  description="Body system", display_order=1)
    disciplines = tasks = None
    if cross_dimensions:
        disciplines = db.create_dimension(exam_id=exam.id, name="Disciplines",
                                          description="Discipline", display_order=2)
        tasks = db.create_dimension(exam_id=exam.id, name="Tasks",
                                    description="Physician task", display_order=3)

    def node(name, dim, parent=None, low=None, level="System"):
        return db.create_subject_node(
            exam_context=exam.exam_name, name=name, level_type=level,
            parent_id=parent, exam_weight_low=low, exam_weight_high=low,
            dimension_id=dim)

    root = node("CP Body Systems", systems, low=40)
    cardio = node("CP Cardio", systems, parent=root.id, low=20, level="Topic")
    renal = node("CP Renal", systems, parent=root.id, low=10, level="Topic")
    physio = node("CP Physiology", disciplines, low=50) if cross_dimensions else None
    diagnosis = node("CP Diagnosis", tasks, low=50) if cross_dimensions else None

    db.seed_default_tags(exam.exam_name)
    tag_id = db.fetchone(
        "SELECT t.id FROM tags t JOIN exam_error_types x ON x.tag_id = t.id "
        "WHERE x.exam_context_id = ? AND (t.is_group IS NULL OR t.is_group = 0) "
        "ORDER BY t.id LIMIT 1", (exam.id,))["id"]

    source = db.create_question_source(
        source_name="CP Question Bank", source_type="online_platform",
        exam_ids=[exam.id])
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=1, total_incorrect=0,
        question_source_id=source.id, session_name="CP session",
        date_encountered=date.today(), totals_source="logged")

    # Filed under a second and third axis only in the cross-dimension seed:
    # a node there carries every entry, so it would top every "top subject"
    # surface of the plain seed for a reason that has nothing to do with
    # is_correct.
    others = [physio.id, diagnosis.id] if cross_dimensions else []

    def mistake(subject, difficulty):
        return db.create_question_entry(
            review_session_id=session.id, user_answer="A", correct_answer="B",
            perceived_difficulty=difficulty, time_spent_seconds=90,
            reflection="I misread it.", explanation="The mechanism.",
            primary_subject_ids=[subject] + others, tag_ids=[tag_id])

    cardio_entries = [mistake(cardio.id, 3), mistake(cardio.id, 3)]
    renal_mistake = mistake(renal.id, 3)
    correct = []
    for _ in range(3):
        e = db.create_question_entry(
            review_session_id=session.id, user_answer="", correct_answer="",
            perceived_difficulty=5, time_spent_seconds=30,
            primary_subject_ids=[renal.id] + others, tag_ids=[tag_id],
            is_correct=True)
        db.set_entry_primary_parent(e.id, renal.id, root.id)
        correct.append(e)

    # Guard the seed: if a correct entry were a draft or lost its subject,
    # every "excludes correct" assertion would pass for the wrong reason.
    for e in correct:
        assert e.is_correct and not e.is_draft, e
    for e in cardio_entries + [renal_mistake]:
        assert not e.is_correct and not e.is_draft, e
    mapped = db.fetchone(
        "SELECT COUNT(*) AS n FROM entry_subject_mappings esm "
        "JOIN question_entries qe ON qe.id = esm.question_entry_id "
        "WHERE qe.is_correct = 1 AND esm.mapping_type = 'primary' "
        "AND esm.subject_node_id = ?", (renal.id,))
    assert mapped["n"] == 3, "the correct entries must carry Renal as primary"

    return {
        "db": db, "exam_id": exam.id, "exam_name": exam.exam_name,
        "systems": systems, "disciplines": disciplines, "tasks": tasks,
        "root_id": root.id, "cardio_id": cardio.id, "renal_id": renal.id,
        "physio_id": physio.id if physio else None,
        "diagnosis_id": diagnosis.id if diagnosis else None,
        "tag_id": tag_id, "source_id": source.id, "session_id": session.id,
    }


@pytest.fixture
def seed(tmp_path):
    s = build_seed(tmp_path / "correct_policy.db")
    yield s
    s["db"].close()


@pytest.fixture
def seed3(tmp_path):
    """The same entries, also filed under Disciplines and Tasks."""
    s = build_seed(tmp_path / "correct_policy_3d.db", cross_dimensions=True)
    yield s
    s["db"].close()


def _call(fn, include_correct, **kwargs):
    """``include_correct=None`` calls the surface as a page does today, with
    no switch argument: the default must be mistakes only."""
    if include_correct is not None:
        kwargs["include_correct"] = include_correct
    return fn(**kwargs)


def _find(node, node_id):
    if node.get("id") == node_id:
        return node
    for child in node.get("children", []) or []:
        hit = _find(child, node_id)
        if hit:
            return hit
    return None


# ------------------------------------------------- each surface's reading
#
# Each reader returns Renal's figure on that surface (or, for a "top"
# surface, the name it puts first). Default -> 1 (or Cardio); with the
# switch -> 4 (or Renal).


def overview(s, inc):
    return _call(s["db"].get_analytics_overview, inc,
                 exam_context_id=s["exam_id"])["total_entries"]


def subject_analytics(s, inc):
    rows = _call(s["db"].get_subject_analytics, inc, exam_context_id=s["exam_id"])
    return {r["subject_name"]: r for r in rows}["CP Renal"]["mistake_count"]


def top_system_and_topic(s, inc):
    out = _call(s["db"].get_top_system_and_topic, inc, exam_context_id=s["exam_id"])
    return out["top_topic"]["subject_name"]


def tag_analytics(s, inc):
    payload = _call(s["db"].get_tag_analytics, inc, exam_context_id=s["exam_id"])
    return payload["total_tagged"]


def difficulty_distribution(s, inc):
    payload = _call(s["db"].get_difficulty_distribution, inc,
                    exam_context_id=s["exam_id"])
    return payload["distribution"][5]["count"]


def subject_sunburst(s, inc):
    from app.bridge import DatabaseBridge
    bridge = DatabaseBridge(user_db=s["db"])
    kwargs = {} if inc is None else {"include_correct": inc}
    buckets = bridge._get_subject_mistake_buckets(s["exam_id"], **kwargs)
    return sum(buckets.get(s["renal_id"], {}).values())


def deep_dive(s, inc):
    return _call(s["db"].get_subject_deep_dive, inc, subject_id=s["renal_id"],
                 exam_context_id=s["exam_id"])["total_mistakes"]


def deep_dive_counted_sql(s, inc):
    kwargs = {} if inc is None else {"include_correct": inc}
    sql, params = s["db"]._deep_dive_counted_entries_sql(s["renal_id"], **kwargs)
    return s["db"].fetchone(f"SELECT COUNT(*) AS n FROM ({sql})", tuple(params))["n"]


def difficulty_time(s, inc):
    return _call(s["db"].get_difficulty_time_quadrants, inc,
                 exam_context_id=s["exam_id"], subject_id=s["renal_id"])["total"]


def source_comparison(s, inc):
    payload = _call(s["db"].get_source_comparison, inc, exam_context_id=s["exam_id"])
    return {x["source_name"]: x for x in payload["sources"]}["CP Question Bank"]["entry_count"]


def source_top_subject(s, inc):
    payload = _call(s["db"].get_source_comparison, inc, exam_context_id=s["exam_id"])
    return {x["source_name"]: x for x in payload["sources"]}["CP Question Bank"]["top_subject"]


def weight_analysis(s, inc):
    payload = _call(s["db"].get_subject_exam_weight_analysis, inc,
                    exam_context_id=s["exam_id"], dimension_id=s["systems"])
    return {x["subject_name"]: x for x in payload["subjects"]}["CP Renal"]["mistake_count"]


def quadrant_rollup(s, inc):
    kwargs = {} if inc is None else {"include_correct": inc}
    out = s["db"]._quadrant_rollup(s["exam_name"], s["exam_id"], **kwargs)
    return out["totals"].get(s["renal_id"], 0)


def dimension_performance(s, inc):
    payload = _call(s["db"].get_dimension_performance, inc,
                    exam_context_id=s["exam_id"], dimension_id=s["systems"])
    return {n["name"]: n for n in payload["nodes"]}["CP Renal"]["direct_entries"]


def dimension_sunburst(s, inc):
    tree = _call(s["db"].get_subject_hierarchy_with_mistakes_by_dimension, inc,
                 exam_context_id=s["exam_id"], dimension_id=s["systems"])
    return _find({"children": tree["children"]}, s["renal_id"])["direct_mistakes"]


def cross_dimension(s, inc):
    payload = _call(s["db"].get_cross_dimension_performance, inc,
                    exam_context_id=s["exam_id"], dimension_a_id=s["systems"],
                    dimension_b_id=s["disciplines"], level_type_a="Topic",
                    include_children=False)
    return sum(c["count"] for c in payload["matrix"]
               if c["dim_a_hierarchy_id"] == s["renal_id"])


def cross_dimension_with_children(s, inc):
    payload = _call(s["db"].get_cross_dimension_performance, inc,
                    exam_context_id=s["exam_id"], dimension_a_id=s["systems"],
                    dimension_b_id=s["disciplines"], level_type_a="Topic",
                    include_children=True)
    return sum(c["count"] for c in payload["matrix"]
               if c["dim_a_hierarchy_id"] == s["renal_id"])


def intersection_entries(s, inc):
    rows = _call(s["db"].get_intersection_entries, inc,
                 exam_context_id=s["exam_id"], hierarchy_a_id=s["renal_id"],
                 dimension_a_id=s["systems"], hierarchy_b_id=s["physio_id"],
                 dimension_b_id=s["disciplines"])
    return len(rows)


def interaction_effects(s, inc):
    rows = _call(s["db"].detect_interaction_effects, inc,
                 exam_context_id=s["exam_id"], dimension_a_id=s["systems"],
                 dimension_b_id=s["disciplines"], threshold=0.0)
    return {r["dim_a_hierarchy_id"]: r for r in rows}[s["renal_id"]]["actual"]


def study_recommendations(s, inc):
    rows = _call(s["db"].get_weighted_study_recommendations, inc,
                 exam_context_id=s["exam_id"], dimension_a_id=s["systems"],
                 dimension_b_id=s["disciplines"], level_type_a="Topic")
    return rows[0]["dim_a_value"]


def triple_dimension(s, inc):
    rows = _call(s["db"].get_triple_dimension_performance, inc,
                 exam_context_id=s["exam_id"], dim_a_id=s["systems"],
                 dim_b_id=s["disciplines"], dim_c_id=s["tasks"])
    return sum(r["count"] for r in rows if r["dim_a_hierarchy_id"] == s["renal_id"])


def mistake_type_by_dimension(s, inc):
    payload = _call(s["db"].get_mistake_type_by_dimension, inc,
                    exam_context_id=s["exam_id"], dimension_id=s["disciplines"])
    return sum(t["count"] for v in payload["values"]
               for t in v["mistake_types"].values())


def temporal_trends_by_dimension(s, inc):
    payload = _call(s["db"].get_temporal_trends_by_dimension, inc,
                    exam_context_id=s["exam_id"], dimension_id=s["systems"],
                    hierarchy_id=s["renal_id"])
    return payload["total"]


def related_subjects(s, inc):
    related = _call(s["db"].get_related_subjects, inc,
                    subject_id=s["cardio_id"], exam_context_id=s["exam_id"], limit=10)
    return {r["name"]: r for r in related}["CP Renal"]["entry_count"]


def patterns_and_insights(s, inc):
    rows = _call(s["db"].get_patterns_and_insights, inc, exam_context_id=s["exam_id"])
    totals = {r["data"]["subject_name"]: r["data"]["total_mistake_count"]
              for r in rows if isinstance(r.get("data"), dict)
              and "total_mistake_count" in r["data"]}
    return totals["CP Body Systems"]


#: (name, fixture, reader, default, with the switch). The wave0-1 appendix's
#: inventory 1-22; a helper that is only threaded (3, 15, 21) is read through
#: what it feeds, and a shared helper the page never calls directly (10, 14)
#: is read on its own as well, because the #898 parity tests need it to
#: agree with its caller. Related Topics (23) was fixed at mistakes only
#: until the owner gave it its own switch (2026-11-19).
SURFACES = [
    ("overview", "seed", overview, CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL),
    ("subject_analytics", "seed", subject_analytics, RENAL_MISTAKES, RENAL_ALL),
    ("top_system_and_topic", "seed", top_system_and_topic, "CP Cardio", "CP Renal"),
    ("tag_analytics", "seed", tag_analytics, CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL),
    ("difficulty_distribution", "seed", difficulty_distribution, 0, 3),
    ("patterns_and_insights", "seed", patterns_and_insights,
     CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL),
    ("subject_sunburst", "seed", subject_sunburst, RENAL_MISTAKES, RENAL_ALL),
    ("deep_dive", "seed", deep_dive, RENAL_MISTAKES, RENAL_ALL),
    ("deep_dive_counted_sql", "seed", deep_dive_counted_sql, RENAL_MISTAKES, RENAL_ALL),
    ("difficulty_time", "seed", difficulty_time, RENAL_MISTAKES, RENAL_ALL),
    ("source_comparison", "seed", source_comparison,
     CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL),
    ("source_top_subject", "seed", source_top_subject, "CP Cardio", "CP Renal"),
    ("weight_analysis", "seed", weight_analysis, RENAL_MISTAKES, RENAL_ALL),
    ("quadrant_rollup", "seed", quadrant_rollup, RENAL_MISTAKES, RENAL_ALL),
    ("dimension_performance", "seed", dimension_performance, RENAL_MISTAKES, RENAL_ALL),
    ("dimension_sunburst", "seed", dimension_sunburst, RENAL_MISTAKES, RENAL_ALL),
    ("cross_dimension", "seed3", cross_dimension, RENAL_MISTAKES, RENAL_ALL),
    ("cross_dimension_with_children", "seed3", cross_dimension_with_children,
     RENAL_MISTAKES, RENAL_ALL),
    ("intersection_entries", "seed3", intersection_entries, RENAL_MISTAKES, RENAL_ALL),
    ("interaction_effects", "seed3", interaction_effects, RENAL_MISTAKES, RENAL_ALL),
    ("study_recommendations", "seed3", study_recommendations, "CP Cardio", "CP Renal"),
    ("triple_dimension", "seed3", triple_dimension, RENAL_MISTAKES, RENAL_ALL),
    ("mistake_type_by_dimension", "seed3", mistake_type_by_dimension,
     CARDIO + RENAL_MISTAKES, CARDIO + RENAL_ALL),
    ("temporal_trends_by_dimension", "seed", temporal_trends_by_dimension,
     RENAL_MISTAKES, RENAL_ALL),
    ("related_subjects", "seed", related_subjects, RENAL_MISTAKES, RENAL_ALL),
]


def _ids(surfaces):
    return [s[0] for s in surfaces]



# ============================================================== surfaces


@pytest.mark.database
@pytest.mark.parametrize("name,fixture,reader,default,_with", SURFACES, ids=_ids(SURFACES))
def test_surface_counts_mistakes_only_by_default(request, name, fixture, reader,
                                                 default, _with):
    s = request.getfixturevalue(fixture)
    assert reader(s, None) == default, (
        f"{name} counted questions answered correctly as mistakes")


@pytest.mark.database
@pytest.mark.parametrize("name,fixture,reader,_default,with_switch", SURFACES,
                         ids=_ids(SURFACES))
def test_surface_includes_correct_when_asked(request, name, fixture, reader,
                                             _default, with_switch):
    s = request.getfixturevalue(fixture)
    assert reader(s, False) == _default, f"{name}: include_correct=False"
    assert reader(s, True) == with_switch, (
        f"{name} left out questions answered correctly with the switch on")


# ============================================================ goals (Wave 0)


def _week():
    today = date.today()
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=6)


@pytest.mark.database
def test_goal_count_excludes_correct_entries(seed):
    """Goals count finished mistakes only (owner, 2026-11-17)."""
    start, end = _week()
    assert seed["db"]._count_entries_in_period(start, end, seed["exam_id"]) == 3


@pytest.mark.database
def test_drafts_remaining_excludes_correct_entries(seed):
    """The drafts count stays the exact complement of the goal count: a
    correct entry with no subject is a draft, and it is not a draft
    *mistake*, so it is not "remaining" toward the goal either."""
    db = seed["db"]
    db.create_question_entry(review_session_id=seed["session_id"], user_answer="",
                             correct_answer="", is_correct=True)
    db.create_question_entry(review_session_id=seed["session_id"], user_answer="A",
                             correct_answer="B", primary_subject_ids=[seed["renal_id"]])
    start, end = _week()
    assert db._count_drafts_in_period(start, end, seed["exam_id"]) == 1
    db.set_weekly_goal(target_questions=20, exam_context_id=seed["exam_id"])
    goal = db.get_user_goals(exam_context_id=seed["exam_id"])[0]
    assert goal["current_value"] == 3
    assert goal["drafts_remaining"] == 1


# ===================================================== completeness guard

SRC = Path(__file__).resolve().parents[2] / "src"
SCANNED = [
    "database/domains/analytics.py",
    "database/domains/analytics_advanced.py",
    "database/domains/dimensions.py",
    "database/domains/entries.py",
    "database/domains/goals.py",
    "database/domains/calendar.py",
    "app/bridge_domains/_serializers.py",
]

FINDING = "finding, not counting (#13): retrieval lists every entry"
ACTIVITY = "activity (owner 2026-11-17): a correct answer is study, no switch"
NOT_COUNTING = "not a count of mistakes"

#: (file, function) -> reason. Every SQL literal over question_entries in a
#: scanned file either states its policy (``is_correct``,
#: ``correct_condition`` or a spliced ``{correct...}``) or its function is
#: here with a reason: these reads are not mistake surfaces. Wave 1 emptied
#: the list of mistake surfaces still to fix; an entry here that no longer
#: matches anything is caught by ``test_every_allow_list_entry_is_still_needed``.
NOT_MISTAKE_SURFACES = {
    ("analytics.py", "get_activity_over_time"): ACTIVITY,
    ("analytics_advanced.py", "_calculate_streak_info"): ACTIVITY,
    ("analytics_advanced.py", "get_activity_heatmap"): ACTIVITY,
    ("analytics_advanced.py", "get_performance_over_time"): ACTIVITY,
    ("calendar.py", "get_calendar_range"): ACTIVITY,
    ("entries.py", "count_entries_for_exam"): ACTIVITY + " (the exam card's N logged)",
    ("entries.py", "get_entries_paginated"): FINDING,
    ("entries.py", "get_entries_by_subject"): FINDING,
    ("entries.py", "get_entries_by_question_id"): FINDING,
    ("entries.py", "search_entries_fulltext"): FINDING,
    ("entries.py", "get_entry_statistics"): FINDING + "; Wave 2 adds the Result filter",
    ("entries.py", "count_assistant_review_entries"): (
        FINDING + ": #1117 Wave 3's entries an assistant made, to go through; "
        "a right answer from a block needs reviewing as much as a wrong one"),
    ("entries.py", "create_question_entry"): NOT_COUNTING + ": the next entry_order",
    ("entries.py", "delete_question_entry"): NOT_COUNTING + ": one entry's own row",
    ("entries.py", "get_question_entry"): NOT_COUNTING + ": one entry's own row",
    ("entries.py", "get_session_entries"): NOT_COUNTING + ": one session's entries, listed",
    ("entries.py", "get_entry_with_context"): NOT_COUNTING + ": one entry, totals via the helper",
    ("_serializers.py", "_serialize_entry_media"): NOT_COUNTING + ": an image's entries",
    ("analytics_advanced.py", "_points_lost"): (
        "Points lost (#831 Wave 3): counts right and wrong answers alike, from "
        "logged sessions only, by design; tested in test_points_lost_counting.py"),
}

ALLOWED_ALL = dict(NOT_MISTAKE_SURFACES)


def _sql_literals(path: Path):
    """(function, text) for every string literal (f-string parts joined)
    mentioning question_entries as a table, with the enclosing function."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []

    def text_of(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            parts = []
            for v in node.values:
                if isinstance(v, ast.Constant):
                    parts.append(str(v.value))
                else:
                    parts.append("{" + ast.unparse(v.value) + "}")
            return "".join(parts)
        return None

    def visit(node, func):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = node.name
        if isinstance(node, ast.JoinedStr):
            text = text_of(node)
            if text and _TABLE.search(text):
                found.append((func, text))
            return  # its parts are not separate literals
        if isinstance(node, ast.Constant):
            text = text_of(node)
            if text and _TABLE.search(text):
                found.append((func, text))
        for child in ast.iter_child_nodes(node):
            visit(child, func)

    visit(tree, None)
    return found


_TABLE = re.compile(r"\b(FROM|JOIN)\s+question_entries\b", re.IGNORECASE)
#: A literal states its policy when it names ``is_correct`` or
#: ``correct_condition``, or interpolates an expression naming ``correct``
#: (``{correct_and}``, ``{self.correct_and(include_correct)}``): the
#: spliced form a query built from a shared ``where_clause`` uses, so the
#: policy is still visible in the statement that counts.
_STATES = re.compile(r"is_correct|correct_condition|\{[^{}]*correct[^{}]*\}")


def _violations(allowed):
    bad = []
    for rel in SCANNED:
        path = SRC / rel
        for func, text in _sql_literals(path):
            if _STATES.search(text):
                continue
            if (path.name, func) in allowed:
                continue
            bad.append(f"{rel}:{func}")
    return sorted(set(bad))


def test_every_entry_count_states_its_correct_policy():
    """Every SQL literal reading question_entries in a counting module says
    what it does with a correct entry, or is allow-listed with a reason."""
    bad = _violations(ALLOWED_ALL)
    assert not bad, (
        "these read question_entries without saying what a correct entry is "
        "to them; filter with correct_condition()/is_correct or add them to "
        f"the allow-list with a reason: {bad}")


def test_the_guard_can_fail():
    """The control: with an empty allow-list the scan finds the activity,
    finding and not-counting reads, so a green guard is not a scan that read
    nothing."""
    bad = _violations({})
    assert "database/domains/entries.py:get_entries_paginated" in bad
    assert "database/domains/analytics.py:get_activity_over_time" in bad
    assert len(bad) >= len(NOT_MISTAKE_SURFACES)


def test_a_spliced_policy_is_read_as_one():
    """The spliced form counts as stating a policy, and an unrelated
    interpolation does not: the widened pattern is not a pass-everything."""
    assert _STATES.search("WHERE {where_clause}{correct_and}")
    assert _STATES.search("WHERE x{self.correct_and(include_correct)}")
    assert not _STATES.search("FROM question_entries qe WHERE {where_clause}")


def test_every_allow_list_entry_is_still_needed():
    """An entry that no longer matches anything would outlive its reason."""
    live = set()
    for rel in SCANNED:
        path = SRC / rel
        for func, text in _sql_literals(path):
            if not _STATES.search(text):
                live.add((path.name, func))
    stale = sorted(k for k in ALLOWED_ALL if k not in live)
    assert not stale, f"allow-list entries that match nothing now: {stale}"
