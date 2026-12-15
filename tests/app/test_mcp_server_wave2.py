"""#984 Wave 2: every area of a student's record is readable, and nothing
the owner has parked is.

One test per tool, each asserting a value the seed wrote with a literal
(``seed_rich_profile``), so a tool returning the wrong row or the wrong
area fails on a name rather than on a count. Then the rules every reply
must keep: no efficiency key at any depth (#146), a proportion right only
under ``get_weight_analysis``'s ``points_lost`` (#831 Wave 3; this read "no
accuracy (#831)" while #831 was parked),
under the reply cap, and no change to the profile file. Driven through the
SDK's in-memory client; the three-transport half is in
``test_mcp_server_transports.py``.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools import _common, _paging
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import (
    call, call_text, file_state, seed_rich_profile, surface_in_memory,
)

pytestmark = pytest.mark.unit

TODAY = date.today()


@pytest.fixture(scope="module")
def rich(tmp_path_factory):
    data = tmp_path_factory.mktemp("wave2") / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    r = seed_rich_profile(master)
    device = master.get_device_id()
    db = UserDatabase(r.base.db_path, r.base.user_id, "rhea", device_id=device)
    other = UserDatabase(r.base.db_path, r.base.user_id, "rhea",
                         device_id="another-computer")
    try:
        # A .wimi carries the sending machine's rows; this is one of them.
        # It is written FIRST, so a read that drops the device-id predicate
        # and takes the first row returns 9999 and fails the #126 test; in
        # the other order that regression passed.
        other.update_device_settings(mcp_server_port=9999)
        db.update_device_settings(
            mcp_server_port=8123,
            pane_last_url="https://bank.example/q?session_token=abc123")
    finally:
        other.close()
        db.close()
    master.close()
    return {"data": data, "r": r,
            "server": build_server(stdio_context(data, dev_tools=True))}


def _call(rich, name, args=None):
    return call(rich["server"], name, args)


def every_tool_call(r):
    """One call per tool, with arguments the rich seed makes valid."""
    b = r.base
    week = (TODAY + timedelta(days=6)).isoformat()
    return [
        ("get_current_profile", {}),
        ("list_users", {}),
        ("get_preferences", {}),
        ("get_device_settings", {}),
        ("get_settings_schema", {}),
        ("get_import_format", {}),
        ("get_session_import_format", {}),  # #1107
        ("list_exams", {}),
        ("get_exam_detail", {"exam_context_id": b.exam_id}),
        ("get_dimensions", {"exam_context_id": r.second_exam_id}),
        ("check_dimensions_enabled", {"exam_context_id": b.exam_id}),
        ("list_sources", {}),
        ("list_error_types", {"exam_context_id": b.exam_id}),
        ("list_sessions", {}),
        ("get_session_detail", {"session_id": r.session_id}),
        ("get_timer_rounds", {"session_id": r.session_id}),
        # #831 Wave 4: reads only; the block-results proposal is propose_content.
        ("prepare_block_results", {"review_session_id": r.session_id}),
        ("list_planned_sessions", {"start": TODAY.isoformat(), "end": week}),
        ("list_session_templates", {}),
        ("get_session_reminders", {}),
        ("list_entries", {"exam_context_id": b.exam_id}),
        ("search_entries", {"query": "systolic"}),
        ("get_entry_detail", {"entry_id": r.entry_ids[0]}),
        ("get_entry_notes", {"entry_id": r.entry_ids[0]}),
        ("list_free_notes", {}),
        ("get_notes_by_subjects", {"subject_ids": [r.child_id]}),
        ("get_subject_tree", {"exam_context_id": b.exam_id}),
        ("search_subjects", {"exam_context_id": b.exam_id, "query": "heart"}),
        ("get_subject_weights", {"exam_context_id": b.exam_id}),
        ("get_weight_history", {"subject_id": r.child_id}),
        ("get_subject_relations", {"subject_id": r.system_id}),
        ("list_relation_types", {"exam_context_id": b.exam_id}),
        ("list_relation_rejections", {}),
        ("get_analytics_overview", {"exam_context_id": b.exam_id}),
        ("get_subject_analytics", {"exam_context_id": b.exam_id}),
        ("get_tag_analytics", {"exam_context_id": b.exam_id}),
        ("get_study_streak", {"exam_context_id": b.exam_id}),
        ("get_subject_deep_dive", {"subject_id": r.child_id,
                                   "exam_context_id": b.exam_id}),
        ("get_weight_analysis", {"exam_context_id": b.exam_id}),
        ("get_study_recommendations", {"exam_context_id": r.second_exam_id}),
        ("get_activity_heatmap", {"exam_context_id": b.exam_id}),
        ("get_difficulty_time_quadrants", {"exam_context_id": b.exam_id}),
        ("get_source_comparison", {"exam_context_id": b.exam_id}),
        ("get_performance_over_time", {"exam_context_id": b.exam_id}),
        ("get_goals", {}),
        ("get_goal_history", {"exam_context_id": b.exam_id}),
        ("get_goal_plan_summary", {"goal_id": r.goal_id}),
        # #1089: the assistant's memories, read on every transport.
        ("list_memories", {}),
        # #1153 Wave 3: the images WIMI already has, by metadata.
        ("list_images", {}),
        ("get_assessment_summary", {}),
        ("get_assessment_history", {}),
        ("get_assessment_answers", {"assessment_id": r.assessment_id}),
        ("verify_mixin_decomposition", {}),
        ("get_database_stats", {}),
    ]


# -- The sweep: every tool, no writes, under the cap ---------------------------

#: Wave 1's proposal tools. They are not reads, so this sweep leaves them
#: out: test_mcp_server_wave0.py's no-write sweep calls each and expects its
#: refusal, and tests/app/test_mcp_proposals.py covers them with writing on.
PROPOSAL_TOOLS = {"get_proposal_status", "propose_test_operation",
                  # #984 Wave 3 (mcp_tools/propose_plans.py): they file
                  # proposals, and tests/app/test_mcp_propose_plans.py
                  # covers them.
                  "propose_planned_session", "propose_planned_session_change",
                  "propose_planned_session_removal", "propose_weekly_goal",
                  "propose_review_session", "propose_review_session_change",
                  "propose_exam", "propose_exam_change", "propose_question_source",
                  "propose_question_source_change", "propose_preferences",
                  "propose_error_type", "propose_error_type_group",
                  "propose_add_error_type_to_exam",
                  "propose_remove_error_type_from_exam"}
# #984 Wave 4: the proposing tools, swept by tests/app/test_mcp_propose_content.py.
from mcp_tools.propose_content import TOOL_NAMES as _WAVE4_TOOLS  # noqa: E402
PROPOSAL_TOOLS |= set(_WAVE4_TOOLS)
# #984 Wave 5: the screen tools move the window and are not reads; they
# need a window, so the read sweep's stdio server answers each with "screen
# control not available". tests/app/test_mcp_screens.py covers them.
from mcp_tools.screens import TOOL_NAMES as _WAVE5_TOOLS  # noqa: E402
PROPOSAL_TOOLS |= set(_WAVE5_TOOLS)
# #1153 Wave 3: the image tools that change something; tests/app/test_mcp_images.py.
from mcp_tools.images import WRITE_TOOL_NAMES as _IMAGE_WRITES  # noqa: E402
PROPOSAL_TOOLS |= set(_IMAGE_WRITES)
# #1203 Wave 2: the Anki reads need an Anki (the fake) and the student's
# own switch on, so this sweep's profile answers each with a refusal;
# tests/app/test_mcp_anki_reads.py sweeps every one of them on each
# transport against tests/_fake_ankiconnect.py, under the same cap.
from mcp_tools.anki import ANKI_READ_TOOLS as _ANKI_READS  # noqa: E402
PROPOSAL_TOOLS |= set(_ANKI_READS)
# #1203 Wave 3: the Anki change tools; tests/app/test_mcp_anki_changes.py.
from mcp_tools.propose_anki import ANKI_CHANGE_TOOLS as _ANKI_CHANGES  # noqa: E402
PROPOSAL_TOOLS |= set(_ANKI_CHANGES)
# #1203 Wave 5: deck options, scheduling, note types; tests/app/test_mcp_anki_options.py.
from mcp_tools.propose_anki_options import ANKI_OPTION_TOOLS as _ANKI_OPTIONS  # noqa: E402
PROPOSAL_TOOLS |= set(_ANKI_OPTIONS)
# #1203 Wave 4: notes, images and media in Anki; tests/app/test_mcp_anki_notes.py.
from mcp_tools.propose_anki_notes import NOTE_TOOLS as _ANKI_NOTE_CHANGES  # noqa: E402
PROPOSAL_TOOLS |= set(_ANKI_NOTE_CHANGES)


def test_the_sweep_names_every_tool(rich):
    names = asyncio.run(surface_in_memory(rich["server"]))["tools"]
    assert "get_proposal_status" in names  # the exclusion still means something
    reads = [n for n in names if n not in PROPOSAL_TOOLS]
    assert sorted(n for n, _ in every_tool_call(rich["r"])) == reads


def test_no_tool_errors_writes_or_exceeds_the_cap(rich):
    r = rich["r"]
    before = file_state(r.base.db_path)
    for name, args in every_tool_call(r):
        text = call_text(rich["server"], name, args)
        reply = json.loads(text)
        assert not (isinstance(reply, dict) and "error" in reply), (name, reply)
        assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES, name
        assert file_state(r.base.db_path) == before, f"{name} changed the file"


def _keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


#: Keys that carry a proportion right. ``points_lost`` names them ``p_hat``
#: and ``p0`` and never "accuracy", so the "accuracy" scan stays meaningful
#: for every tool, including that one.
_PROPORTION_KEYS = {"p_hat", "p0"}


def test_a_proportion_right_appears_only_under_points_lost(rich):
    """#831 Wave 3 RETIRED this test's old rule. It was
    ``test_no_reply_carries_an_accuracy``: "WIMI records only missed
    questions, so nothing here may report an accuracy". That held while
    #831 was parked. The owner decided it on 2026-11-17 (comments 14256,
    14263): new sessions record every question, and the weight card ranks
    subjects by points lost from a shrunk proportion right. So the rule is
    narrowed, not dropped: that proportion appears under
    ``get_weight_analysis``'s ``points_lost`` and nowhere else, and no key
    anywhere says "accuracy"."""
    seen_inside = set()
    for name, args in every_tool_call(rich["r"]):
        reply = _call(rich, name, args)
        assert not [k for k in _keys(reply) if "accuracy" in k.lower()], name
        if name == "get_weight_analysis":
            inside = reply.pop("points_lost")
            seen_inside |= {k for k in _keys(inside) if k in _PROPORTION_KEYS}
        found = [k for k in _keys(reply) if k in _PROPORTION_KEYS]
        assert not found, (name, found)
    # The positive control: the scan does find them where they belong.
    assert seen_inside == _PROPORTION_KEYS, seen_inside


# -- #146: no efficiency score, at any depth ------------------------------------

@pytest.mark.parametrize("name", ["get_weight_analysis", "get_study_recommendations",
                                  "get_subject_deep_dive", "get_preferences"])
def test_no_efficiency_key_at_any_depth(rich, name):
    args = dict(every_tool_call(rich["r"]))[name]
    reply = _call(rich, name, args)
    assert not [k for k in _keys(reply) if "efficiency" in k.lower()], reply


def test_the_efficiency_trend_is_not_exposed(rich):
    names = asyncio.run(surface_in_memory(rich["server"]))["tools"]
    assert not [n for n in names if "efficiency" in n]


def test_strip_efficiency_reaches_every_depth():
    value = {"a": {"efficiency_score": 1, "b": [{"Efficiency": 2, "c": 3}]},
             "efficiency_band": {}}
    assert _common.strip_efficiency(value) == {"a": {"b": [{"c": 3}]}}


# -- Profile and setup -----------------------------------------------------------

def test_get_current_profile(rich):
    assert _call(rich, "get_current_profile")["username"] == "rhea"


def test_list_users(rich):
    assert [u["username"] for u in _call(rich, "list_users")["items"]] == ["rhea"]


def test_get_preferences(rich):
    assert _call(rich, "get_preferences")["theme_name"] == "default"


def test_get_device_settings_reads_this_computer_and_withholds_secrets(rich):
    from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
    reply = _call(rich, "get_device_settings")
    assert reply["mcp_server_port"] == 8123, "the other computer's row was read"
    assert "pane_last_url" not in reply and "pane_last_url" in reply["withheld"]
    assert "abc123" not in json.dumps(reply)
    assert set(reply) - {"stored", "withheld"} <= set(DEVICE_LOCAL_SETTING_FIELDS)


def test_get_settings_schema(rich):
    from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
    fields = {f["name"]: f for f in _call(rich, "get_settings_schema")["fields"]}
    assert (fields["font_size_scale"]["min"],
            fields["font_size_scale"]["max"]) == (0.5, 3.0)
    # Retired with the local relations model (#1007 Wave 3); the m028 column
    # stays and is read by nothing, so it is not a setting any more.
    assert "relation_confidence_threshold" not in fields
    assert fields["ui_density"]["choices"] == ["compact", "comfortable", "spacious"]
    assert fields["theme_name"]["type"] == "str"
    assert not set(fields) & set(DEVICE_LOCAL_SETTING_FIELDS)
    assert not [n for n in fields if "efficiency" in n]


def test_list_exams(rich):
    names = [e["name"] for e in _call(rich, "list_exams")["items"]]
    assert sorted(names) == ["rhea exam", "rhea second exam"]


def test_get_exam_detail(rich):
    r = rich["r"]
    detail = _call(rich, "get_exam_detail", {"exam_context_id": r.base.exam_id})
    assert [lvl["name"] for lvl in detail["levels"]] == ["System", "Topic"]
    assert detail["source_ids"] == [r.source_id]
    assert detail["length"]["kind"] == "unknown"
    assert detail["analytics_config"]["min_mistakes_to_flag"] == 3
    assert _call(rich, "get_exam_detail", {"exam_context_id": 999})["code"] == "not_found"


def test_get_dimensions(rich):
    reply = _call(rich, "get_dimensions", {"exam_context_id": rich["r"].second_exam_id})
    assert [d["name"] for d in reply["items"]] == ["System", "Task"]


def test_check_dimensions_enabled(rich):
    r = rich["r"]
    assert _call(rich, "check_dimensions_enabled",
                 {"exam_context_id": r.base.exam_id})["uses_dimensions"] is False
    assert _call(rich, "check_dimensions_enabled",
                 {"exam_context_id": r.second_exam_id})["uses_dimensions"] is True


def test_list_sources_reads_the_junction_by_exam_id(rich):
    r = rich["r"]
    every = _call(rich, "list_sources")
    assert {s["name"] for s in every["items"]} == {"UWorld", "Loose bank"}
    on_exam = _call(rich, "list_sources", {"exam_context_id": r.base.exam_id})
    assert [(s["name"], s["exam_ids"]) for s in on_exam["items"]] == [
        ("UWorld", [r.base.exam_id])]


def test_list_error_types_marks_a_type_only_entries_carry(rich):
    """#888: an exam that stopped listing a type keeps it on its entries;
    the type is reported, listed: false."""
    r = rich["r"]
    types = {t["name"]: t for t in _call(
        rich, "list_error_types",
        {"exam_context_id": r.base.exam_id, "limit": 100})["items"]}
    assert types["Seeded slip"]["listed"] is False
    assert types["Seeded slip"]["entries_on_this_exam"] == 1
    assert types["Knowledge Gap"]["listed"] is True
    assert types["Knowledge Gap"]["entries_on_this_exam"] == 2
    assert types["Knowledge Gap"]["group"] == "Knowledge Issues"


# -- Sessions and calendar --------------------------------------------------------

def _session_names(rich, **args):
    return [s["name"] for s in _call(rich, "list_sessions", args)["items"]]


def test_list_sessions_filters_and_sorts_as_session_setup_does(rich):
    r = rich["r"]
    exam = {"exam_context_id": r.base.exam_id}
    assert _session_names(rich, status="completed", **exam) == ["Rich block 7"]
    assert _session_names(rich, status="in_progress", **exam) == ["rhea session"]
    assert _session_names(rich, source=str(r.source_id), **exam) == ["Rich block 7"]
    assert _session_names(rich, source="none", **exam) == ["rhea session"]
    assert _session_names(rich, query="BLOCK", **exam) == ["Rich block 7"]
    assert _session_names(rich, sort="mistakes-desc", **exam) == [
        "rhea session", "Rich block 7"]
    assert _session_names(rich, sort="name-asc", **exam) == [
        "rhea session", "Rich block 7"]
    assert _call(rich, "list_sessions", {"sort": "worst"})["code"] == "bad_argument"


def test_the_status_rule_takes_ninety_nine_and_a_half_percent_up():
    """session_setup.js rounds with Math.round, so 199 of 200 logged reads
    100% and Complete."""
    from types import SimpleNamespace
    from mcp_tools.sessions import status_key
    s = SimpleNamespace(session_status="in_progress", total_incorrect=200,
                        entries_completed=199)
    assert status_key(s) == "completed"
    s.entries_completed = 198
    assert status_key(s) == "in_progress"


def test_get_session_detail(rich):
    detail = _call(rich, "get_session_detail", {"session_id": rich["r"].session_id})
    assert detail["source_name"] == "UWorld"
    assert [t["duration_minutes"] for t in detail["timer_rounds"]] == [25]
    assert detail["planned_session_id"] is None


def test_get_timer_rounds(rich):
    reply = _call(rich, "get_timer_rounds", {"session_id": rich["r"].session_id})
    assert [t["duration_minutes"] for t in reply["items"]] == [25]


def test_list_planned_sessions(rich):
    end = (TODAY + timedelta(days=6)).isoformat()
    reply = _call(rich, "list_planned_sessions",
                  {"start": TODAY.isoformat(), "end": end})
    assert [p["title"] for p in reply["items"]] == ["Planned HF block"]
    assert reply["range"] == {"start": TODAY.isoformat(), "end": end}
    too_long = _call(rich, "list_planned_sessions", {
        "start": TODAY.isoformat(),
        "end": (TODAY + timedelta(days=92)).isoformat()})
    assert too_long["code"] == "bad_argument"


def test_list_session_templates(rich):
    reply = _call(rich, "list_session_templates")
    assert [(t["name"], t["default_questions"]) for t in reply["items"]] == [
        ("Morning block", 40)]


def test_get_session_reminders(rich):
    reply = _call(rich, "get_session_reminders")
    assert [p["id"] for p in reply["due_today"]] == [rich["r"].planned_id]


# -- Entries and notes --------------------------------------------------------------

def _qids(reply):
    return sorted(e["question_id"] for e in reply["items"])


def test_list_entries_takes_the_browser_filters(rich):
    r = rich["r"]
    assert _qids(_call(rich, "list_entries", {"tag_ids": [r.custom_tag_id]})) == ["rhea-R00"]
    assert _qids(_call(rich, "list_entries", {"subject_ids": [r.child_id]})) == ["rhea-R00"]
    assert _qids(_call(rich, "list_entries", {
        "subject_ids": [r.system_id], "include_child_subjects": True})) == [
        "rhea-R00", "rhea-R01"]
    assert _call(rich, "list_entries", {
        "date_from": (TODAY + timedelta(days=1)).isoformat()})["total"] == 0
    assert _call(rich, "list_entries", {"date_from": "yesterday"})["code"] == "bad_argument"


def test_search_entries(rich):
    reply = _call(rich, "search_entries", {"query": "systolic"})
    assert _qids(reply) == ["rhea-R00", "rhea-R01"] and reply["total"] == 2


def test_get_entry_detail(rich):
    reply = _call(rich, "get_entry_detail", {"entry_id": rich["r"].entry_ids[0]})
    assert reply["entry"]["question_id"] == "rhea-R00"


def test_get_entry_notes(rich):
    reply = _call(rich, "get_entry_notes", {"entry_id": rich["r"].entry_ids[0]})
    assert [n["content_html"] for n in reply["items"]] == ["<p>Entry note</p>"]


def test_list_free_notes(rich):
    reply = _call(rich, "list_free_notes")
    assert [(n["id"], n["entry_id"]) for n in reply["items"]] == [
        (rich["r"].free_note_id, None)]


def test_get_notes_by_subjects(rich):
    r = rich["r"]
    reply = _call(rich, "get_notes_by_subjects", {"subject_ids": [r.child_id]})
    assert sorted(n["id"] for n in reply["items"]) == sorted(
        [r.entry_note_id, r.free_note_id])
    # Strict (#465): nothing is tagged with the parent itself.
    assert _call(rich, "get_notes_by_subjects",
                 {"subject_ids": [r.system_id]})["total"] == 0


# -- Subjects, weights and relations ------------------------------------------------

def test_get_subject_tree(rich):
    r = rich["r"]
    full = _call(rich, "get_subject_tree", {"exam_context_id": r.base.exam_id})
    cardio = next(n for n in full["items"] if n["name"] == "Cardiovascular")
    assert [c["name"] for c in cardio["children"]] == ["Heart failure"]
    shallow = _call(rich, "get_subject_tree",
                    {"exam_context_id": r.base.exam_id, "max_depth": 1})
    cardio = next(n for n in shallow["items"] if n["name"] == "Cardiovascular")
    assert cardio["child_count"] == 1 and "children" not in cardio
    axis = _call(rich, "get_subject_tree", {
        "exam_context_id": r.second_exam_id, "dimension_id": r.axis_ids[1]})
    assert [n["name"] for n in axis["items"]] == ["Diagnosis"]


def test_search_subjects(rich):
    reply = _call(rich, "search_subjects",
                  {"exam_context_id": rich["r"].base.exam_id, "query": "heart"})
    assert [s["name"] for s in reply["items"]] == ["Heart failure"]


def test_get_subject_weights(rich):
    r = rich["r"]
    edges = _call(rich, "get_subject_weights", {
        "exam_context_id": r.base.exam_id, "subject_id": r.child_id})["items"]
    assert [(e["parent_name"], e["relative_weight"], e["is_anchor"]) for e in edges] == [
        ("Cardiovascular", 40.0, True)]
    tree = _call(rich, "get_subject_weights", {"exam_context_id": r.base.exam_id})
    cardio = next(n for n in tree["items"] if n["name"] == "Cardiovascular")
    assert (cardio["weight"]["absolute_low"], cardio["weight"]["absolute_high"]) == (20.0, 30.0)


def test_get_weight_history(rich):
    reply = _call(rich, "get_weight_history", {"subject_id": rich["r"].child_id})
    assert [(w["weight"], w["reason"]) for w in reply["items"]] == [(40.0, "seeded")]


def test_get_subject_relations(rich):
    reply = _call(rich, "get_subject_relations", {"subject_id": rich["r"].system_id})
    assert [(x["other_subject_name"], x["reason"]) for x in reply["relations"]] == [
        ("Heart failure", "Cardiovascular disease causes HF.")]


def test_list_relation_types(rich):
    labels = [t["label"] for t in _call(rich, "list_relation_types", {
        "exam_context_id": rich["r"].base.exam_id})["items"]]
    assert labels[0] == "causes" and "confused with" in labels


def test_list_relation_rejections(rich):
    reply = _call(rich, "list_relation_rejections")
    assert [(x["id"], x["kind"]) for x in reply["items"]] == [
        (rich["r"].rejection_id, "not_related")]


# -- Analytics ------------------------------------------------------------------------

def test_get_analytics_overview(rich):
    reply = _call(rich, "get_analytics_overview",
                  {"exam_context_id": rich["r"].base.exam_id})
    assert reply["total_entries"] == 4 and reply["total_sessions"] == 2


def test_get_subject_analytics(rich):
    reply = _call(rich, "get_subject_analytics",
                  {"exam_context_id": rich["r"].base.exam_id})
    assert "Heart failure" in json.dumps(reply)


def test_get_tag_analytics(rich):
    reply = _call(rich, "get_tag_analytics", {"exam_context_id": rich["r"].base.exam_id})
    assert reply["total_tagged"] == 2
    assert reply["top_tags"][0]["name"] == "Knowledge Gap"


def test_get_study_streak(rich):
    reply = _call(rich, "get_study_streak", {"exam_context_id": rich["r"].base.exam_id})
    assert reply["current_streak"] == 1 and reply["last_entry_date"] == TODAY.isoformat()


def test_get_subject_deep_dive(rich):
    r = rich["r"]
    reply = _call(rich, "get_subject_deep_dive",
                  {"subject_id": r.child_id, "exam_context_id": r.base.exam_id})
    assert reply["subject_name"] == "Heart failure" and reply["total_mistakes"] == 1


def test_get_weight_analysis(rich):
    reply = _call(rich, "get_weight_analysis",
                  {"exam_context_id": rich["r"].base.exam_id})
    cardio = next(s for s in reply["subjects"]["items"]
                  if s["subject_name"] == "Cardiovascular")
    assert cardio["mistake_count"] == 2 and cardio["exam_weight_low"] == 20.0
    assert cardio["subject_id"] in reply["quadrants"]["well_maintained"]
    assert reply["counts"] == "mistakes"


def test_get_weight_analysis_carries_points_lost_paged(rich):
    """#831 Wave 3: the Points lost view, with its rows paged like subjects.
    The rich seed's sessions are all typed, so nothing is counted and every
    weighted subject is ranked as not yet practiced."""
    args = {"exam_context_id": rich["r"].base.exam_id}
    reply = _call(rich, "get_weight_analysis", args)
    pl = reply["points_lost"]
    assert set(pl["rows"]) >= {"items", "total", "offset", "limit", "next_offset"}
    assert pl["rows"]["total"] == reply["subjects"]["total"]
    assert {r["status"] for r in pl["rows"]["items"]} == {"not_practiced"}
    assert pl["basis"]["questions"] == 0 and pl["prior"]["p0"] == 0.5
    assert pl["counts"] == "logged answers, right and wrong"
    one = _call(rich, "get_weight_analysis", {**args, "limit": 1})
    assert len(one["points_lost"]["rows"]["items"]) == 1
    assert one["points_lost"]["rows"]["items"][0] == pl["rows"]["items"][0]


def test_get_study_recommendations(rich):
    reply = _call(rich, "get_study_recommendations",
                  {"exam_context_id": rich["r"].second_exam_id})
    assert [(x["combination"], x["count"]) for x in reply["items"]] == [
        ("Renal × Diagnosis", 2)]


def test_get_activity_heatmap(rich):
    reply = _call(rich, "get_activity_heatmap",
                  {"exam_context_id": rich["r"].base.exam_id, "weeks": 2})
    today = [d for d in reply["days"] if d["date"] == TODAY.isoformat()]
    assert [d["count"] for d in today] == [4]
    assert _call(rich, "get_activity_heatmap", {"weeks": 0})["code"] == "bad_argument"


def test_get_difficulty_time_quadrants(rich):
    reply = _call(rich, "get_difficulty_time_quadrants",
                  {"exam_context_id": rich["r"].base.exam_id})
    assert reply["total"] == 4


def test_get_source_comparison(rich):
    reply = _call(rich, "get_source_comparison",
                  {"exam_context_id": rich["r"].base.exam_id})
    uworld = next(s for s in reply["sources"] if s["source_name"] == "UWorld")
    assert uworld["entry_count"] == 2


def test_get_performance_over_time(rich):
    reply = _call(rich, "get_performance_over_time",
                  {"exam_context_id": rich["r"].base.exam_id})
    assert sum(p["entry_count"] for p in reply["items"]) == 4


# -- Plans and goals --------------------------------------------------------------------

def test_get_goals(rich):
    goal = _call(rich, "get_goals")["items"][0]
    assert (goal["target_value"], goal["current_value"]) == (12, 4)


def test_get_goal_history(rich):
    reply = _call(rich, "get_goal_history", {"exam_context_id": rich["r"].base.exam_id})
    assert (reply["items"][0]["target"], reply["items"][0]["achieved"]) == (12, 4)


def test_get_goal_plan_summary(rich):
    reply = _call(rich, "get_goal_plan_summary", {"goal_id": rich["r"].goal_id})
    assert reply["planned_questions_remaining"] == 40
    assert _call(rich, "get_goal_plan_summary", {"goal_id": 999})["code"] == "not_found"


# -- Self-assessment (answer 9) ------------------------------------------------------------

def test_get_assessment_summary(rich):
    reply = _call(rich, "get_assessment_summary")
    assert reply["latest"]["scores"]["nfc_total"] == 5.0
    assert reply["completed_count"] == 1 and reply["in_progress"] is False


def test_get_assessment_history(rich):
    items = _call(rich, "get_assessment_history")["items"]
    assert [(a["id"], a["scores"]["lgo_learning"]) for a in items] == [
        (rich["r"].assessment_id, 4.0)]


def test_get_assessment_answers(rich):
    reply = _call(rich, "get_assessment_answers",
                  {"assessment_id": rich["r"].assessment_id, "limit": 100})
    assert reply["total"] == 34 + 13 + 8
    first = reply["items"][0]
    assert (first["item_code"], first["answer"], first["answer_label"]) == (
        "nfc_01", 5, "Neither agreement nor disagreement")
    assert first["prompt"].startswith("I really enjoy")
    assert _call(rich, "get_assessment_answers",
                 {"assessment_id": 999})["code"] == "not_found"


# -- Developer tools ---------------------------------------------------------------------------

def test_verify_mixin_decomposition(rich):
    assert _call(rich, "verify_mixin_decomposition")["all_ok"] is True


def test_get_database_stats(rich):
    assert _call(rich, "get_database_stats")["tables"]["question_entries"] == 6


# -- Resources and prompts ----------------------------------------------------------------------

async def _resources_and_prompts(server, exam_id):
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(server) as client:
        out = {}
        for uri in ("wimi://profile", "wimi://exams",
                    f"wimi://exam/{exam_id}/subjects",
                    f"wimi://exam/{exam_id}/error-types"):
            result = await client.read_resource(uri)
            out[uri] = json.loads(result.contents[0].text)
        out["templates"] = sorted(
            t.uriTemplate for t in (await client.list_resource_templates()).resourceTemplates)
        out["prompts"] = {}
        for p in (await client.list_prompts()).prompts:
            args = {"subject_id": "3"} if p.name == "explain_a_weak_subject" else {}
            got = await client.get_prompt(p.name, args)
            out["prompts"][p.name] = got.messages[0].content.text
        out["tools"] = {t.name for t in (await client.list_tools()).tools}
        return out


def test_resources_read_the_served_profile(rich):
    r = rich["r"]
    got = asyncio.run(_resources_and_prompts(rich["server"], r.base.exam_id))
    assert got["wimi://profile"]["username"] == "rhea"
    assert {e["name"] for e in got["wimi://exams"]["exams"]} == {
        "rhea exam", "rhea second exam"}
    assert "Cardiovascular" in [n["name"] for n in
                                got[f"wimi://exam/{r.base.exam_id}/subjects"]["subjects"]]
    types = {t["name"]: t["listed"] for t in
             got[f"wimi://exam/{r.base.exam_id}/error-types"]["error_types"]}
    assert types["Seeded slip"] is False
    assert got["templates"] == ["wimi://exam/{exam_id}/error-types",
                                "wimi://exam/{exam_id}/subjects"]


def test_each_prompt_names_only_tools_that_exist_and_says_what_is_read(rich):
    import re
    got = asyncio.run(_resources_and_prompts(rich["server"], rich["r"].base.exam_id))
    assert set(got["prompts"]) == {"review_my_week", "plan_next_week",
                                   "explain_a_weak_subject"}
    for name, text in got["prompts"].items():
        named = set(re.findall(r"\b((?:get|list|search)_[a-z_]+)\b", text))
        assert named, name
        assert named <= got["tools"], (name, named - got["tools"])
        assert "What you will see" in text, name
        assert "read-only" in text or "only reads" in text, name


def test_the_instructions_no_longer_say_testing(rich):
    import mcp_server
    assert "testing" not in mcp_server.INSTRUCTIONS.lower()
    # #984 Wave 4 ships proposing tools, so the server is no longer
    # "read-only"; the instructions say what is true instead (T4.7).
    assert "read-only" not in mcp_server.INSTRUCTIONS
    # #1117 Wave 2 moved these from "PROPOSES" and "accepts it in WIMI": a
    # change is now made at once where WIMI is open and a removal asks first,
    # so the instructions say that, and still say where stdio's changes wait.
    text = " ".join(mcp_server.INSTRUCTIONS.split())
    assert "PROPOSES" not in text
    assert "WIMI makes each change at once" in text
    assert "asks the student first" in text
    assert "never make it a second time" in text
    assert "wait as \"pending\" on WIMI's Assistant changes page" in text  # #1117 Wave 5


# -- The reply cap holds for dict replies too ---------------------------------------------------

def test_fit_shortens_the_longest_list_and_says_so():
    value = {"name": "x", "recent": [{"t": "y" * 1500} for _ in range(60)],
             "small": [1, 2]}
    out = _common.fit(value)
    assert _paging.reply_bytes(out) <= _paging.MAX_REPLY_BYTES
    assert out["omitted"]["recent"]["total"] == 60
    assert out["omitted"]["recent"]["shown"] == len(out["recent"]) < 60
    assert out["small"] == [1, 2]


def test_a_dict_reply_over_the_cap_is_fitted_by_call(rich, monkeypatch):
    """A deep dive with hundreds of long reflections still fits: call()
    fits every dict reply, not only the tools that remembered to."""
    from mcp_tools.context import stdio_context as ctx_for
    ctx = ctx_for(rich["data"], dev_tools=False)
    big = {"rows": [{"text": "z" * 3000} for _ in range(200)]}
    text = _common.call(ctx, lambda db: big)
    assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES
    assert json.loads(text)["omitted"]["rows"]["total"] == 200


# -- Packaging -------------------------------------------------------------------------------------

@pytest.mark.parametrize("spec", ["wimi.spec", "wimi_macos.spec"])
def test_every_tool_module_is_a_hidden_import_of_the_build(spec):
    """build_server imports the area modules by name, and PyInstaller's
    analysis follows that, but the specs list the MCP modules explicitly
    (the stdio server starts from a sys.argv peek before any GUI import).
    A module missing here would be a tool area missing from a frozen
    build, which no checkout test can see."""
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    text = (repo / spec).read_text(encoding="utf-8")
    modules = sorted(p.stem for p in (repo / "src" / "mcp_tools").glob("*.py")
                     if p.stem != "__init__")
    missing = [m for m in modules if f"'mcp_tools.{m}'" not in text]
    assert not missing, missing


@pytest.mark.parametrize("spec", ["wimi.spec", "wimi_macos.spec"])
def test_the_level_operations_are_a_hidden_import_of_the_build(spec):
    """#1159 Wave 4, plan risk 10: ``proposal_ops_levels`` is imported only
    from inside ``content_operations``, so each spec names it. Without it a
    frozen build could have the level tools and no operations behind them."""
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    text = (repo / spec).read_text(encoding="utf-8")
    assert "'database.proposal_ops_levels'" in text
    assert (repo / "src" / "database" / "proposal_ops_levels.py").is_file()


# -- A second, small profile: an assessment still being taken, numbered blocks --

@pytest.fixture(scope="module")
def ivy(tmp_path_factory):
    from tests.app._mcp_seed import seed_profile
    data = tmp_path_factory.mktemp("ivy") / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    b = seed_profile(master, "ivy")
    db = UserDatabase(b.db_path, b.user_id, "ivy", device_id=master.get_device_id())
    try:
        rec = db.start_assessment()
        db.submit_response(rec.id, "nfc_01", 5)
        for name in ("UWorld Block 10", "UWorld Block 2", "uworld block 3"):
            db.create_review_session(
                exam_context_id=b.exam_id, total_questions=40, total_incorrect=1,
                session_name=name, date_encountered=TODAY)
    finally:
        db.close()
        master.close()
    return {"server": build_server(stdio_context(data, dev_tools=True)),
            "base": b, "in_flight_id": rec.id}


def test_an_assessment_being_taken_is_not_readable(ivy):
    """Answer 9: its answers may still change, so they are refused."""
    reply = call(ivy["server"], "get_assessment_answers",
                 {"assessment_id": ivy["in_flight_id"]})
    assert reply["code"] == "not_found", reply
    summary = call(ivy["server"], "get_assessment_summary")
    assert summary["in_progress"] is True and summary["completed_count"] == 0


def test_name_order_puts_block_2_before_block_10(ivy):
    """session_setup.js compares names with localeCompare(numeric: true)."""
    reply = call(ivy["server"], "list_sessions", {
        "exam_context_id": ivy["base"].exam_id, "sort": "name-asc"})
    assert [s["name"] for s in reply["items"]] == [
        "ivy session", "UWorld Block 2", "uworld block 3", "UWorld Block 10"]
