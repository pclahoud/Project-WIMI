"""#984 Wave 3: the calendar, goal, session, exam, bank, settings and
error-type operations.

Each decision in ``database/proposal_ops_plans.py``'s docstring is a test
here. The parity tests are the point of T3.2-T3.4: a value the domain's own
create refuses is refused by a proposal too, because both call one public
validator.
"""
from __future__ import annotations

import dataclasses
import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from database import UserDatabase, proposal_ops
from database.domains.preferences import (
    PREFERENCE_PROPOSABLE_FIELDS, PREFERENCE_REFUSALS)
from database.exceptions import (
    PlannedSessionError, ProposalError, ReviewSessionError, ValidationError)
from database.models import UserPreferences
from database.proposal_ops_plans import (
    CALENDAR_OPS, PLAN_OPERATIONS, PREFERENCE_LABELS, describe_rule)
from database.url_rules import checked_bank_url

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _ops():
    proposal_ops.register_builtin_ops()


@pytest.fixture
def db(tmp_path):
    database = UserDatabase(tmp_path / "p.db", 1, "pat")
    yield database
    database.close()


@pytest.fixture
def exam(db):
    return db.create_exam_context("Step 1")


def _count(db, table, where="1=1", params=()):
    return db.fetchone(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", params)["n"]


def _accept(db, filed, surface="review"):
    return db.apply_proposals([filed["proposal_id"]], surface=surface)


def _monday_ahead(days=7):
    d = date.today() + timedelta(days=days)
    return d - timedelta(days=d.weekday())


# -- the registry ------------------------------------------------------------

def test_register_builtin_ops_registers_every_wave_3_operation():
    names = set(proposal_ops.names())
    assert {op.name for op in PLAN_OPERATIONS} <= names
    assert not [op for op in PLAN_OPERATIONS if op.test_only]
    assert set(CALENDAR_OPS) == {"plans.create_planned_session",
                                 "plans.change_planned_session",
                                 "plans.remove_planned_session"}


def test_register_builtin_ops_is_idempotent():
    proposal_ops.register_builtin_ops()
    proposal_ops.register_builtin_ops()


def test_no_session_delete_and_no_error_type_delete_for_good():
    """No review-session delete (it deletes the entries) and no #888 4b
    delete-for-good: neither is an operation, and no tool names one.

    Question 5 allows no hard delete with ONE exception, decision 15: the
    AI may delete a note (Wave 4's ``note.delete``, undone by recreating it
    and its attachments). That one is named exactly, so any other delete
    still fails here."""
    names = proposal_ops.names()
    # #1203 Wave 3: anki.delete_deck deletes in the student's Anki, not in
    # WIMI, and is the owner's (Q1 on #1203, "Allow, ask first"); it asks
    # first every time. The WIMI-side rule above is unchanged.
    # #1203 Wave 5: so are anki.delete_note_type (Q6, "removals included")
    # and every other Anki delete; each asks first every time.
    names = [n for n in names if not n.startswith("anki.")]
    assert [n for n in names if "delete" in n] in ([], ["note.delete"])
    tools = (REPO / "src/mcp_tools/propose_plans.py").read_text(encoding="utf-8")
    assert "delete_review_session" not in tools and "delete_tag" not in tools
    assert "seed_default_tags" not in tools
    ops = (REPO / "src/database/proposal_ops_plans.py").read_text(encoding="utf-8")
    assert "seed_default_tags(" not in ops


# -- the calendar ------------------------------------------------------------

def test_no_planned_sessions_row_until_accept(db, exam):
    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": date.today().isoformat(), "exam_context_id": exam.id})
    assert _count(db, "planned_sessions") == 0
    _accept(db, filed, surface="calendar")
    assert _count(db, "planned_sessions") == 1


def test_a_calendar_proposal_is_accepted_only_in_the_calendar(db, exam):
    """Decision 10, enforced by the store and not only by the page."""
    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": date.today().isoformat(), "exam_context_id": exam.id})
    with pytest.raises(ProposalError, match="accepted in the Calendar"):
        _accept(db, filed)
    assert _count(db, "planned_sessions") == 0
    rest = db.accept_rest_of_batch(filed["batch_id"])
    assert rest["applied"] == [] and [e["id"] for e in rest["elsewhere"]] == [filed["proposal_id"]]
    assert rest["elsewhere"][0]["surface"] == "calendar"
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["review_surface"] == "calendar"
    assert card["review_in"]["href"].startswith("calendar.html?date=")


@pytest.mark.parametrize("bad, message", [
    ({"planned_start_time": "25:00"}, "24-hour"),
    ({"planned_duration_minutes": 0}, "1440"),
    ({"planned_duration_minutes": 2000}, "1440"),
    ({"recurrence_rule": "FREQ=DAILY"}, "WEEKLY"),
    ({"question_source_id": "BANK"}, "not listed on this exam"),
])
def test_a_bad_plan_is_refused_by_create_and_by_propose(db, exam, bad, message):
    """T3.2 parity: create_planned_session and the proposal share
    normalise_planned_fields."""
    bank = db.create_question_source("Elsewhere", exam_ids=[])
    fields = {k: (bank.id if v == "BANK" else v) for k, v in bad.items()}
    day = date.today().isoformat()
    with pytest.raises(PlannedSessionError, match=message):
        db.create_planned_session(day, exam_context_id=exam.id, **fields)
    with pytest.raises(ProposalError, match=message):
        db.create_proposal("plans.create_planned_session",
                           {"planned_date": day, "exam_context_id": exam.id, **fields})


def test_the_range_carries_every_occurrence_of_a_proposed_series(db, exam):
    start = _monday_ahead()
    filed = db.create_proposal("plans.create_planned_session", {
        "planned_date": start.isoformat(), "exam_context_id": exam.id,
        "recurrence_rule": "FREQ=WEEKLY;BYDAY=MO,TH"})
    rng = db.get_calendar_range(start, start + timedelta(days=13))
    assert rng["planned"] == []
    [p] = rng["proposals"]
    assert p["id"] == filed["proposal_id"]
    assert [g["date"] for g in p["ghosts"]] == [
        (start + timedelta(days=n)).isoformat() for n in (0, 3, 7, 10)]
    assert p["rule_text"].startswith("Every week on Monday and Thursday")
    assert "Repeats" in [f["label"] for f in p["fields"]]
    other = db.create_exam_context("Shelf")
    assert db.get_calendar_range(start, start + timedelta(days=13),
                                 exam_context_id=other.id)["proposals"] == []


def test_a_proposed_move_is_drawn_on_both_days(db, exam):
    day = _monday_ahead()
    plan = db.create_planned_session(day, exam_context_id=exam.id)
    moved = day + timedelta(days=2)
    db.create_proposal("plans.change_planned_session",
                       {"planned_id": plan["id"], "planned_date": moved.isoformat()})
    [p] = db.get_calendar_range(day, day + timedelta(days=6))["proposals"]
    assert [(g["date"], g["role"]) for g in p["ghosts"]] == [
        (day.isoformat(), "from"), (moved.isoformat(), "to")]


def test_changing_one_occurrence_materialises_it_and_undo_restores_it(db, exam):
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id, title="Qs",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO")
    second = (start + timedelta(days=7)).isoformat()
    filed = db.create_proposal("plans.change_planned_session", {
        "series_id": series["id"], "occurrence_date": second, "title": "Cardio block"})
    _accept(db, filed, surface="calendar")
    child = db.fetchone("SELECT * FROM planned_sessions WHERE recurrence_parent_id = ?",
                        (series["id"],))
    assert child["title"] == "Cardio block" and child["planned_date"] == second
    db.undo_assistant_batch(filed["batch_id"])
    # The row accepting made is gone, so the day follows its series again:
    # a later rename of the series reaches it (#984 review of PR #1002).
    assert db.get_planned_session(child["id"]) is None
    db.update_planned_session(series["id"], title="Renamed")
    day = date.fromisoformat(second)
    [occ] = db.get_calendar_range(day, day)["planned"]
    assert occ["title"] == "Renamed"


def test_removing_a_series_with_a_started_occurrence_ends_it(db, exam):
    """Owner's answer 4(b): ended the day before the next unstarted date,
    never deleted, so the started occurrence keeps its plan row."""
    start = date.today() - timedelta(days=14)
    series = db.create_planned_session(start, exam_context_id=exam.id,
                                       recurrence_rule=f"FREQ=WEEKLY;BYDAY={'MO TU WE TH FR SA SU'.split()[start.weekday()]}")
    db.start_planned_session(series["id"], total_questions=10, total_incorrect=3,
                             occurrence_date=start)
    filed = db.create_proposal("plans.remove_planned_session", {"planned_id": series["id"]})
    assert "ended rather than deleted" in filed["preview"]["sentence"]
    _accept(db, filed, surface="calendar")
    row = db.get_planned_session(series["id"])
    assert row is not None
    assert f"UNTIL={(start + timedelta(days=6)).strftime('%Y%m%d')}" in row["recurrence_rule"]
    assert _count(db, "planned_sessions", "status = 'started'") == 1
    assert _count(db, "review_sessions") == 1
    db.undo_assistant_batch(filed["batch_id"])
    assert "UNTIL" not in db.get_planned_session(series["id"])["recurrence_rule"]


def test_removing_a_series_with_nothing_started_deletes_it_and_undo_rebuilds_it(db, exam):
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id, title="Qs",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO;COUNT=4")
    skipped = db.materialise_occurrence(series["id"], start + timedelta(days=7))
    db.set_planned_session_status(skipped["id"], "skipped")
    filed = db.create_proposal("plans.remove_planned_session", {"planned_id": series["id"]})
    assert "whole weekly series" in filed["preview"]["sentence"]
    _accept(db, filed, surface="calendar")
    assert _count(db, "planned_sessions") == 0
    db.undo_assistant_batch(filed["batch_id"])
    rebuilt = db.fetchone("SELECT * FROM planned_sessions WHERE recurrence_rule IS NOT NULL")
    assert rebuilt["recurrence_rule"] == "FREQ=WEEKLY;BYDAY=MO;COUNT=4"
    assert db.fetchone("SELECT status FROM planned_sessions WHERE recurrence_parent_id = ?",
                       (rebuilt["id"],))["status"] == "skipped"


def test_removing_one_occurrence_cancels_it_and_the_series_continues(db, exam):
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id,
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO")
    filed = db.create_proposal("plans.remove_planned_session", {
        "series_id": series["id"], "occurrence_date": start.isoformat()})
    assert "The weekly series continues" in filed["preview"]["sentence"]
    _accept(db, filed, surface="calendar")
    statuses = [p["status"] for p in db.get_calendar_range(
        start, start + timedelta(days=7))["planned"]]
    assert statuses == ["cancelled", "planned"]


def test_a_started_plan_cannot_be_proposed_away(db, exam):
    plan = db.create_planned_session(date.today(), exam_context_id=exam.id)
    db.start_planned_session(plan["id"], total_questions=5, total_incorrect=1)
    with pytest.raises(ProposalError, match="started"):
        db.create_proposal("plans.remove_planned_session", {"planned_id": plan["id"]})


def test_a_plan_changed_since_it_was_proposed_goes_stale(db, exam):
    plan = db.create_planned_session(_monday_ahead(), exam_context_id=exam.id)
    filed = db.create_proposal("plans.change_planned_session",
                               {"planned_id": plan["id"], "title": "Renamed"})
    db.update_planned_session(plan["id"], notes="edited by hand")
    with pytest.raises(ProposalError, match="out of date"):
        _accept(db, filed, surface="calendar")


def test_describe_rule_writes_the_rule_out():
    assert describe_rule("FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;COUNT=3", "2026-11-17") == (
        "Every 2 weeks on Tuesday, from Tuesday 17 November 2026, 3 times")


# -- the weekly goal (T3.1) --------------------------------------------------

def test_an_outer_rollback_leaves_no_goal(db, exam):
    """Mutation check: restore set_weekly_goal's bare self.conn.commit() and
    the goal survives the rollback."""
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.set_weekly_goal(20, exam.id)
            raise RuntimeError("the batch failed after the goal")
    assert _count(db, "user_goals") == 0
    assert _count(db, "goal_periods") == 0


def test_a_goal_on_another_profiles_exam_is_refused(db, tmp_path):
    other = UserDatabase(tmp_path / "q.db", 2, "quin")
    try:
        theirs = other.create_exam_context("Theirs")
    finally:
        other.close()
    db.execute("INSERT INTO exam_contexts (id, user_id, exam_name) VALUES (?, 2, 'Theirs')",
               (theirs.id + 50,))
    with pytest.raises(ValidationError, match="not one of this profile's exams"):
        db.set_weekly_goal(10, theirs.id + 50)
    with pytest.raises(ProposalError, match="not one of this profile's exams"):
        db.create_proposal("goals.set_weekly_goal", {"target": 10,
                                                     "exam_context_id": theirs.id + 50})


def test_a_proposed_goal_applies_and_undo_clears_a_new_one(db, exam):
    filed = db.create_proposal("goals.set_weekly_goal", {"target": 30, "exam_context_id": exam.id})
    _accept(db, filed)
    assert db.get_weekly_goal(exam.id)["target_value"] == 30
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_weekly_goal(exam.id) is None


def test_undo_of_a_changed_goal_puts_the_old_target_back(db, exam):
    db.set_weekly_goal(10, exam.id)
    filed = db.create_proposal("goals.set_weekly_goal", {"target": 25, "exam_context_id": exam.id})
    fields = {f["key"]: f["value"] for f in filed["preview"]["fields"]}
    assert fields["current"] == 10 and fields["target"] == 25
    assert "entries logged this week" in fields["progress"]
    _accept(db, filed)
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_weekly_goal(exam.id)["target_value"] == 10


# -- review sessions (T3.3) ---------------------------------------------------

@pytest.mark.parametrize("bad, message", [
    ({"total_questions": 10, "total_incorrect": 11}, "more than the 10 questions"),
    ({"total_questions": 0, "total_incorrect": 0}, "at least one question"),
])
def test_a_bad_typed_session_is_refused_by_create(db, exam, bad, message):
    with pytest.raises(ReviewSessionError, match=message):
        db.create_review_session(exam_context_id=exam.id, **bad)


def test_a_bad_session_length_is_refused_by_create_and_by_propose(db, exam):
    with pytest.raises(ReviewSessionError, match="1440"):
        db.create_review_session(exam_context_id=exam.id, total_questions=None,
                                 total_incorrect=None, totals_source="logged",
                                 session_duration_minutes=0)
    with pytest.raises(ProposalError, match="1440"):
        db.create_proposal("sessions.create_review_session",
                           {"exam_context_id": exam.id, "session_duration_minutes": 0})


@pytest.mark.parametrize("totals", [
    {"total_questions": 40, "total_incorrect": 12}, {"total_incorrect": 3}])
def test_a_proposed_session_takes_no_totals(db, exam, totals):
    """#831 Wave 2 (owner): the assistant's new session is counted from its
    entries, so totals are refused with a sentence, not "Unknown field"."""
    with pytest.raises(ProposalError, match="counts its questions from the entries"):
        db.create_proposal("sessions.create_review_session",
                           {"exam_context_id": exam.id, **totals})


def test_a_proposed_session_is_a_new_logged_one(db, exam):
    filed = db.create_proposal("sessions.create_review_session",
                               {"exam_context_id": exam.id})
    assert "counts its questions from the entries" in filed["preview"]["sentence"]
    keys = {f["key"] for f in filed["preview"]["fields"]}
    assert not keys & {"total_questions", "total_incorrect"}
    _accept(db, filed)
    session = db.get_review_sessions(exam_context_id=exam.id)[0]
    assert session.totals_source == "logged"
    assert (session.total_questions, session.total_incorrect) == (0, 0)


def test_a_proposed_session_holds_the_bank_to_the_exam(db, exam):
    bank = db.create_question_source("Elsewhere", exam_ids=[])
    with pytest.raises(ProposalError, match="not listed on Step 1"):
        db.create_proposal("sessions.create_review_session", {
            "exam_context_id": exam.id, "question_source_id": bank.id})


def test_a_proposed_session_is_dated_today_locally_and_undo_removes_it(db, exam):
    filed = db.create_proposal("sessions.create_review_session", {
        "exam_context_id": exam.id})
    assert date.today().isoformat() in json.dumps(filed["preview"]["fields"])
    _accept(db, filed)
    assert _count(db, "review_sessions") == 1
    db.undo_assistant_batch(filed["batch_id"])
    assert _count(db, "review_sessions") == 0


def test_undo_leaves_a_session_that_has_entries_since(db, exam):
    filed = db.create_proposal("sessions.create_review_session", {
        "exam_context_id": exam.id})
    _accept(db, filed)
    session_id = db.fetchone("SELECT id FROM review_sessions")["id"]
    db.execute("INSERT INTO question_entries (review_session_id, entry_order, user_answer, correct_answer)"
               " VALUES (?, 1, 'A', 'B')", (session_id,))
    db.conn.commit()
    with pytest.raises(ProposalError, match="changed again after it was accepted"):
        db.undo_assistant_batch(filed["batch_id"])
    assert _count(db, "review_sessions") == 1


def test_a_session_change_cannot_go_below_the_entries_logged(db, exam):
    session = db.create_review_session(exam_context_id=exam.id, total_questions=10,
                                       total_incorrect=4)
    db.update_review_session(session.id, entries_completed=3)
    with pytest.raises(ProposalError, match="3 entries are already logged"):
        db.create_proposal("sessions.change_review_session",
                           {"session_id": session.id, "total_incorrect": 2})
    filed = db.create_proposal("sessions.change_review_session",
                               {"session_id": session.id, "session_name": "Block 4"})
    _accept(db, filed)
    assert db.get_review_session(session.id).session_name == "Block 4"


# -- exams (T3.4) -------------------------------------------------------------

def test_create_exam_whole_is_one_transaction(db, monkeypatch):
    """A failure after the exam row rolls the exam back with it."""
    def boom(*a, **k):
        raise RuntimeError("the second dimension failed")
    calls = {"n": 0}
    real = db.create_dimension

    def second_fails(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            boom()
        return real(*a, **k)
    monkeypatch.setattr(db, "create_dimension", second_fails)
    with pytest.raises(RuntimeError):
        db.create_exam_whole("Step 2", dimensions=[{"name": "System"}, {"name": "Task"}])
    assert db.get_exam_context_by_name("Step 2") is None
    assert _count(db, "exam_dimensions") == 0


def test_a_proposed_exam_is_made_whole_and_undone(db):
    filed = db.create_proposal("exams.create_exam", {
        "exam_name": "Step 2", "color_hex": "#AABBCC", "exam_date": "2027-03-01",
        "length": {"kind": "fixed", "min": 318, "max": 318, "typical": 318},
        "dimensions": [{"name": "System"}, {"name": "Task"}]})
    _accept(db, filed)
    made = db.get_exam_context_by_name("Step 2")
    assert made.color_hex == "#aabbcc"
    assert db.get_exam_length(made.id)["kind"] == "fixed"
    assert [d["name"] for d in db.get_exam_dimensions(made.id)] == ["System", "Task"]
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_exam_context_by_name("Step 2") is None


@pytest.mark.parametrize("payload, message", [
    ({"exam_name": "Step 1"}, "already called"),
    ({"exam_name": "X", "color_hex": "red"}, "#rrggbb"),
    ({"exam_name": "X", "length": {"kind": "fixed", "min": 1, "max": 2, "typical": 1}},
     "min == max == typical"),
    ({"exam_name": "X", "dimensions": [{"name": "A"}, {"name": "a"}]}, "both be called"),
])
def test_a_bad_exam_is_refused_by_create_and_by_propose(db, exam, payload, message):
    with pytest.raises(ValidationError, match=message):
        db.create_exam_whole(payload["exam_name"],
                             **{k: v for k, v in payload.items() if k != "exam_name"})
    with pytest.raises(ProposalError, match=message):
        db.create_proposal("exams.create_exam", payload)


def test_an_exam_change_applies_through_save_exam_edit_and_undoes(db, exam):
    filed = db.create_proposal("exams.change_exam", {
        "exam_context_id": exam.id, "exam_date": "2027-01-05", "color_hex": "#112233"})
    _accept(db, filed)
    changed = db.get_exam_context_config(exam.id)
    assert str(changed.exam_date)[:10] == "2027-01-05" and changed.color_hex == "#112233"
    db.undo_assistant_batch(filed["batch_id"])
    back = db.get_exam_context_config(exam.id)
    assert back.exam_date is None and back.color_hex is None


# -- question banks (T3.6) ----------------------------------------------------

@pytest.mark.parametrize("url", [
    "javascript:alert(1)", " JaVaScRiPt:alert(1)", "java\tscript:alert(1)",
    "file:///etc/passwd", "FILE://c:/x", "data:text/html,<b>x</b>", "vbscript:x",
])
def test_a_non_web_address_is_refused(db, exam, url):
    with pytest.raises(ProposalError, match="web address"):
        db.create_proposal("sources.create_question_source",
                           {"source_name": "U", "url": url, "exam_ids": [exam.id]})
    with pytest.raises(ValueError):
        checked_bank_url(url)


def test_an_address_is_normalised_to_https(db, exam):
    assert checked_bank_url("uworld.com/qbank") == "https://uworld.com/qbank"
    assert checked_bank_url("http://x.example") == "http://x.example"
    filed = db.create_proposal("sources.create_question_source",
                               {"source_name": "UWorld", "url": "uworld.com", "exam_ids": [exam.id]})
    _accept(db, filed)
    bank = db.fetchone("SELECT * FROM question_sources WHERE source_name = 'UWorld'")
    assert bank["url"] == "https://uworld.com"
    assert db.source_is_on_exam(bank["id"], exam.id)
    db.undo_assistant_batch(filed["batch_id"])
    assert not db.fetchone("SELECT is_active FROM question_sources WHERE id = ?",
                           (bank["id"],))["is_active"]
    assert not db.source_is_on_exam(bank["id"], exam.id)


def test_a_bank_change_to_a_bad_address_is_refused(db, exam):
    bank = db.create_question_source("UWorld", exam_ids=[exam.id])
    with pytest.raises(ProposalError, match="web address"):
        db.create_proposal("sources.change_question_source",
                           {"source_id": bank.id, "url": "javascript:x"})


# -- preferences (T3.5) -------------------------------------------------------

@pytest.mark.parametrize("key, value, message", [
    ("no_such_setting", 1, "no setting called"),
    ("tour_seen_steps", "[]", "record WIMI keeps"),
    ("mcp_server_port", 9000, "belongs to this computer"),
    ("mcp_write_enabled", True, "yours to switch"),
    ("efficiency_show_confidence_band", True, "was retired"),
    ("pane_zoom_pct", 120, "belongs to this computer"),
    ("anthropic_api_key", "sk-x", "not a setting an assistant can propose"),
    ("user_id", 9, "not a setting an assistant can propose"),
])
def test_a_preference_that_is_not_proposable_is_refused(db, key, value, message):
    with pytest.raises(ProposalError, match=message):
        db.create_proposal("settings.update_preferences", {key: value})


def test_a_refused_key_slipped_into_a_filed_proposal_is_refused_at_apply(db):
    """T3.5 at apply: update_preferences puts each kwarg's NAME into its SQL,
    so the apply checks again. Mutation check: drop the check in
    _prefs_apply and the injected column is written."""
    filed = db.create_proposal("settings.update_preferences", {"theme_name": "midnight"})
    tampered = {"theme_name": "midnight", "tour_seen_steps": "[\"x:y\"]"}
    # The fingerprint is recomputed for the tampered payload, so the accept
    # reaches apply rather than stopping at "out of date": a stale refusal
    # would pass this test for the wrong reason (it did, once).
    op = proposal_ops.get("settings.update_preferences")
    db.execute("UPDATE assistant_proposals SET payload_json = ?, fingerprint = ? WHERE id = ?",
               (json.dumps(tampered), op.fingerprint(db, tampered), filed["proposal_id"]))
    db.conn.commit()
    with pytest.raises(ProposalError, match="could not be applied"):
        _accept(db, filed)
    assert db.get_preferences().theme_name != "midnight"
    assert db.get_tour_seen_steps() == []


def test_a_preference_proposal_applies_and_undoes(db):
    filed = db.create_proposal("settings.update_preferences",
                               {"theme_name": "midnight", "show_animations": False,
                                "entry_review_items_per_page": 50})
    _accept(db, filed)
    prefs = db.get_preferences()
    assert (prefs.theme_name, prefs.show_animations, prefs.entry_review_items_per_page) == (
        "midnight", False, 50)
    db.undo_assistant_batch(filed["batch_id"])
    assert db.get_preferences().theme_name != "midnight"


def test_a_preference_out_of_range_is_refused_by_the_save_and_the_proposal(db):
    with pytest.raises(ValidationError, match="between 10 and 100"):
        db.update_preferences(entry_review_items_per_page=500)
    with pytest.raises(ProposalError, match="between 10 and 100"):
        db.create_proposal("settings.update_preferences", {"entry_review_items_per_page": 500})


def _page_fields():
    html = (REPO / "src/web/html/settings.html").read_text(encoding="utf-8")
    js = (REPO / "src/web/js/settings.js").read_text(encoding="utf-8")
    return (set(re.findall(r'data-field="([^"]+)"', html))
            | set(re.findall(r'data-field="([^"]+)"', js))
            | set(re.findall(r"dataset\.field\s*=\s*'([^']+)'", js)))


def test_the_proposable_set_is_the_page_minus_the_refusals():
    """Every user-level control on the Settings page is either proposable or
    refused with a reason, so a new control is a decision, not an accident."""
    from database.device_local import DEVICE_LOCAL_SETTING_FIELDS
    prefs = {f.name for f in dataclasses.fields(UserPreferences)}
    page = (_page_fields() & prefs) - set(DEVICE_LOCAL_SETTING_FIELDS)
    assert len(page) >= 30, "the page reader found too little"
    assert page - PREFERENCE_PROPOSABLE_FIELDS <= set(PREFERENCE_REFUSALS), (
        page - PREFERENCE_PROPOSABLE_FIELDS - set(PREFERENCE_REFUSALS))
    assert PREFERENCE_PROPOSABLE_FIELDS - page == {"font_size_scale"}
    assert not PREFERENCE_PROPOSABLE_FIELDS & set(DEVICE_LOCAL_SETTING_FIELDS)
    assert "tour_seen_steps" not in PREFERENCE_PROPOSABLE_FIELDS
    assert not [f for f in PREFERENCE_PROPOSABLE_FIELDS if "efficiency" in f]
    assert set(PREFERENCE_LABELS) == PREFERENCE_PROPOSABLE_FIELDS


# -- error types (#888) -------------------------------------------------------

def test_a_name_the_library_has_is_listed_and_never_copied(db, exam):
    db.create_tag(exam.exam_name, "Overthinking", description="Talked myself out of it")
    shelf = db.create_exam_context("Shelf")
    filed = db.create_proposal("error_types.create_error_type",
                               {"exam_context_id": shelf.id, "name": "Overthinking"})
    assert "not copied" in filed["preview"]["sentence"]
    _accept(db, filed)
    assert _count(db, "tags", "tag_name = 'Overthinking'") == 1
    tag_id = db.fetchone("SELECT id FROM tags WHERE tag_name = 'Overthinking'")["id"]
    assert db._is_listed(shelf.id, tag_id) and db._is_listed(exam.id, tag_id)
    db.undo_assistant_batch(filed["batch_id"])
    assert not db._is_listed(shelf.id, tag_id) and db._is_listed(exam.id, tag_id)


def test_a_new_type_goes_on_its_own_exam_only(db, exam):
    shelf = db.create_exam_context("Shelf")
    filed = db.create_proposal("error_types.create_error_type",
                               {"exam_context_id": exam.id, "name": "Buzzword Trap",
                                "description": "Matched a keyword"})
    _accept(db, filed)
    tag_id = db.fetchone("SELECT id FROM tags WHERE tag_name = 'Buzzword Trap'")["id"]
    assert db._is_listed(exam.id, tag_id) and not db._is_listed(shelf.id, tag_id)
    db.undo_assistant_batch(filed["batch_id"])
    assert _count(db, "tags", "tag_name = 'Buzzword Trap'") == 0


def _entry_tagged(db, exam, tag_id):
    session = db.create_review_session(exam_context_id=exam.id, total_questions=5,
                                       total_incorrect=1)
    cur = db.execute("INSERT INTO question_entries (review_session_id, entry_order, user_answer, correct_answer)"
                     " VALUES (?, 1, 'A', 'B')", (session.id,))
    db.execute("INSERT INTO entry_tags (question_entry_id, tag_id) VALUES (?, ?)",
               (cur.lastrowid, tag_id))
    db.conn.commit()


def test_remove_from_this_exam_keeps_entry_tags(db, exam):
    tag = db.create_tag(exam.exam_name, "Overthinking")
    _entry_tagged(db, exam, tag.id)
    filed = db.create_proposal("error_types.remove_from_exam",
                               {"exam_context_id": exam.id, "tag_id": tag.id})
    assert "1 of this exam's entries keep it" in filed["preview"]["sentence"]
    _accept(db, filed)
    assert not db._is_listed(exam.id, tag.id)
    assert _count(db, "entry_tags", "tag_id = ?", (tag.id,)) == 1
    assert _count(db, "tags", "id = ?", (tag.id,)) == 1
    db.undo_assistant_batch(filed["batch_id"])
    assert db._is_listed(exam.id, tag.id)


def test_add_to_exam_lists_a_library_type(db, exam):
    tag = db.create_tag(exam.exam_name, "Overthinking")
    shelf = db.create_exam_context("Shelf")
    filed = db.create_proposal("error_types.add_to_exam",
                               {"exam_context_id": shelf.id, "tag_id": tag.id})
    _accept(db, filed)
    assert db._is_listed(shelf.id, tag.id)
    db.undo_assistant_batch(filed["batch_id"])
    assert not db._is_listed(shelf.id, tag.id) and db._is_listed(exam.id, tag.id)


def test_no_proposal_seeds_the_default_types(db, exam):
    """#888: an exam whose list is empty stays empty; a proposal lists only
    what it names."""
    filed = db.create_proposal("error_types.create_error_type",
                               {"exam_context_id": exam.id, "name": "Only this"})
    _accept(db, filed)
    assert _count(db, "exam_error_types", "exam_context_id = ?", (exam.id,)) == 1


def test_undo_of_a_created_type_leaves_it_once_an_entry_carries_it(db, exam):
    filed = db.create_proposal("error_types.create_error_type",
                               {"exam_context_id": exam.id, "name": "Rushed"})
    _accept(db, filed)
    tag_id = db.fetchone("SELECT id FROM tags WHERE tag_name = 'Rushed'")["id"]
    _entry_tagged(db, exam, tag_id)
    with pytest.raises(ProposalError, match="changed again"):
        db.undo_assistant_batch(filed["batch_id"])
    assert _count(db, "entry_tags", "tag_id = ?", (tag_id,)) == 1


# -- PR #1002 review ---------------------------------------------------------

def _weekday_code(d):
    return "MO TU WE TH FR SA SU".split()[d.weekday()]


def test_a_series_with_a_started_occurrence_cannot_change_its_days(db, exam):
    """A child row is matched to its series by day; a new rule would hide
    the started occurrence from the calendar (owner answer 4(b))."""
    start = date.today() - timedelta(days=7)
    series = db.create_planned_session(start, exam_context_id=exam.id,
                                       recurrence_rule=f"FREQ=WEEKLY;BYDAY={_weekday_code(start)}")
    db.start_planned_session(series["id"], total_questions=10, total_incorrect=3,
                             occurrence_date=start)
    other = _weekday_code(start + timedelta(days=1))
    with pytest.raises(ProposalError, match="End the series and plan a new one"):
        db.create_proposal("plans.change_planned_session", {
            "planned_id": series["id"], "recurrence_rule": f"FREQ=WEEKLY;BYDAY={other}"})
    with pytest.raises(ProposalError, match="End the series and plan a new one"):
        db.create_proposal("plans.change_planned_session", {
            "planned_id": series["id"],
            "planned_date": (start + timedelta(days=1)).isoformat()})
    # A field that moves no day is still proposable.
    db.create_proposal("plans.change_planned_session",
                       {"planned_id": series["id"], "title": "Renamed"})


def test_a_series_with_no_rows_of_its_own_may_change_its_days(db, exam):
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id,
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO")
    filed = db.create_proposal("plans.change_planned_session", {
        "planned_id": series["id"], "recurrence_rule": "FREQ=WEEKLY;BYDAY=TU"})
    _accept(db, filed, surface="calendar")
    assert db.get_planned_session(series["id"])["recurrence_rule"] == "FREQ=WEEKLY;BYDAY=TU"


@pytest.mark.parametrize("by", ["series", "row"])
def test_an_occurrence_cannot_be_proposed_onto_another_day(db, exam, by):
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id,
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO")
    second = start + timedelta(days=7)
    target = {"series_id": series["id"], "occurrence_date": second.isoformat()}
    if by == "row":
        target = {"planned_id": db.materialise_occurrence(series["id"], second)["id"]}
    with pytest.raises(ProposalError, match="stays on its own day"):
        db.create_proposal("plans.change_planned_session", dict(
            target, planned_date=(second + timedelta(days=1)).isoformat()))
    filed = db.create_proposal("plans.change_planned_session", dict(target, title="Kept"))
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["id"] == filed["proposal_id"]


def test_a_series_with_a_moved_occurrence_is_not_proposed_away(db, exam):
    """Undo re-materialises each occurrence on its day; one moved off the
    rule's days would make the undo raise, so the removal is refused.

    The Calendar's Edit refuses that move since #1044, so the state is built
    directly: a database edited before the fix can still hold such a row."""
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id,
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=WE")
    wed = start + timedelta(days=2)
    child = db.materialise_occurrence(series["id"], wed)
    with db.transaction():
        db.execute("UPDATE planned_sessions SET planned_date = ? WHERE id = ?",
                   ((wed + timedelta(days=1)).isoformat(), child["id"]))
    with pytest.raises(ProposalError, match="Remove it in the Calendar"):
        db.create_proposal("plans.remove_planned_session", {"planned_id": series["id"]})


def test_undo_of_removing_a_generated_occurrence_deletes_the_row_it_made(db, exam):
    start = _monday_ahead()
    series = db.create_planned_session(start, exam_context_id=exam.id, title="Qs",
                                       recurrence_rule="FREQ=WEEKLY;BYDAY=MO")
    filed = db.create_proposal("plans.remove_planned_session", {
        "series_id": series["id"], "occurrence_date": start.isoformat()})
    _accept(db, filed, surface="calendar")
    assert _count(db, "planned_sessions", "recurrence_parent_id = ?", (series["id"],)) == 1
    db.undo_assistant_batch(filed["batch_id"])
    assert _count(db, "planned_sessions", "recurrence_parent_id = ?", (series["id"],)) == 0


def test_undo_of_a_created_exam_leaves_it_once_a_goal_or_template_names_it(db):
    db.set_weekly_goal(20)
    filed = db.create_proposal("exams.create_exam", {"exam_name": "Step 2"})
    _accept(db, filed)
    step2 = db.get_exam_context_by_name("Step 2")
    db.set_weekly_goal(7, step2.id)
    db.create_session_template("Mornings", exam_context_id=step2.id)
    with pytest.raises(ProposalError, match="changed again"):
        db.undo_assistant_batch(filed["batch_id"])
    assert db.get_exam_context_by_name("Step 2") is not None
    assert _count(db, "user_goals", "is_active = 1 AND exam_context_id IS NULL") == 1
    assert _count(db, "session_templates") == 1


def _names(db, exam_id):
    return sorted(r["tag_name"] for r in db.fetchall(
        "SELECT t.tag_name FROM exam_error_types e JOIN tags t ON t.id = e.tag_id"
        " WHERE e.exam_context_id = ?", (exam_id,)))


def test_undo_of_removing_a_group_restores_the_list_exactly(db, exam):
    group = db.create_tag_group(exam.exam_name, "Grp")
    a = db.create_hierarchical_tag(exam.exam_name, "A", group.id)
    b = db.create_hierarchical_tag(exam.exam_name, "B", group.id)
    db.remove_tag_from_exam(exam.exam_name, a.id)
    db.remove_tag_from_exam(exam.exam_name, b.id)
    assert _names(db, exam.id) == ["Grp"]
    filed = db.create_proposal("error_types.remove_from_exam",
                               {"exam_context_id": exam.id, "tag_id": group.id})
    _accept(db, filed)
    assert _names(db, exam.id) == []
    db.undo_assistant_batch(filed["batch_id"])
    assert _names(db, exam.id) == ["Grp"]


def test_undo_of_a_new_type_in_an_unlisted_group_takes_the_group_off_too(db, exam):
    group = db.create_tag_group(exam.exam_name, "Grp")
    step2 = db.create_exam_context("Step 2")
    assert _names(db, step2.id) == []
    filed = db.create_proposal("error_types.create_error_type", {
        "exam_context_id": step2.id, "name": "C", "group_id": group.id})
    _accept(db, filed)
    assert _names(db, step2.id) == ["C", "Grp"]
    db.undo_assistant_batch(filed["batch_id"])
    assert _names(db, step2.id) == []
    assert _names(db, exam.id) == ["Grp"]


@pytest.mark.parametrize("changes, message", [
    ({"entry_review_default_sort_direction": "asc"}, "sort field"),
    ({"entry_review_default_sort_field": "nonsense"}, "must be one of"),
    ({"entry_review_default_sort_field": "difficulty"}, "must be one of"),
    ({"calendar_default_view": "day"}, "must be one of"),
    ({"theme_name": "neon"}, "must be one of"),
    ({"font_family": "comic"}, "must be one of"),
])
def test_a_value_no_settings_select_offers_is_refused(db, changes, message):
    with pytest.raises(ValidationError, match=message):
        db.validate_preference_changes(changes)


def test_the_sort_proposal_takes_the_joined_value_the_browser_reads(db):
    assert db.validate_preference_changes(
        {"entry_review_default_sort_field": "difficulty_asc"}) == {
        "entry_review_default_sort_field": "difficulty_asc"}


def test_a_calendar_proposal_whose_plan_is_gone_can_only_be_rejected(db, exam):
    plan = db.create_planned_session(_monday_ahead(), exam_context_id=exam.id)
    filed = db.create_proposal("plans.change_planned_session",
                               {"planned_id": plan["id"], "title": "Renamed"})
    db.delete_planned_session(plan["id"])
    card = db.list_assistant_batches()[0]["proposals"][0]
    assert card["target_gone"] is True and "only be rejected" in card["sentence"]
    with pytest.raises(ProposalError, match="only be rejected") as exc:
        _accept(db, filed)
    assert "Open the Calendar" not in str(exc.value)
