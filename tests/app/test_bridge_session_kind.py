"""#998 at the bridge and over MCP: the kind goes in, comes back, and filters.

Bridge slots are called as plain methods (no QApplication); the MCP tools
through the SDK's in-memory client against a seeded profile.

Run with: pytest tests/app/test_bridge_session_kind.py --no-cov -v
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.bridge import DatabaseBridge
from database.master_db import MasterDatabase
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def env(tmp_path):
    master = MasterDatabase(data_dir=tmp_path / "m", error_logger=None)
    master.bootstrap_first_user(username="admin", display_name="Admin")
    db = UserDatabase(db_path=tmp_path / "u.db", user_id=1, username="t")
    exam = db.create_exam_context(exam_name="Kind Exam", exam_description="")
    bridge = DatabaseBridge(master_db=master, user_db=db)
    yield bridge, db, exam.id
    db.close()
    master.close()


def _ok(raw):
    payload = json.loads(raw)
    assert payload["success"], payload.get("error")
    return payload.get("data")


def _create(bridge, exam_id, **extra):
    return _ok(bridge.createReviewSession(json.dumps({
        "exam_context_id": exam_id, "total_questions": 10, "total_incorrect": 2,
        "date_encountered": date.today().isoformat(), **extra})))


def test_create_carries_the_kind_and_every_read_returns_it(env):
    bridge, db, exam_id = env
    made = _create(bridge, exam_id, session_kind="practice_exam")
    assert made["session_kind"] == "practice_exam"
    assert _ok(bridge.getReviewSession(made["id"]))["session_kind"] == "practice_exam"
    listed = _ok(bridge.getReviewSessions(exam_id, True))
    assert [s["session_kind"] for s in listed] == ["practice_exam"]


def test_a_create_without_a_kind_is_unspecified_and_says_so_as_null(env):
    bridge, db, exam_id = env
    made = _create(bridge, exam_id)
    assert "session_kind" in made and made["session_kind"] is None


def test_a_bad_kind_is_refused_and_writes_nothing(env):
    bridge, db, exam_id = env
    payload = json.loads(bridge.createReviewSession(json.dumps({
        "exam_context_id": exam_id, "total_questions": 10, "total_incorrect": 2,
        "session_kind": "mock"})))
    assert payload["success"] is False and "practice_exam" in payload["error"]
    assert db.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"] == 0


def test_edit_sets_the_kind_on_an_unspecified_session(env):
    bridge, db, exam_id = env
    made = _create(bridge, exam_id)
    out = _ok(bridge.updateReviewSession(made["id"], json.dumps({"session_kind": "practice"})))
    assert out["session_kind"] == "practice"


def test_starting_a_plan_carries_the_kind(env):
    bridge, db, exam_id = env
    plan = db.create_planned_session(date.today().isoformat(), exam_context_id=exam_id)
    out = _ok(bridge.startPlannedSession(plan["id"], json.dumps({
        "total_questions": 40, "total_incorrect": 4, "session_kind": "practice_exam"})))
    assert out["review_session"]["session_kind"] == "practice_exam"


def _seed_entries(db, exam_id):
    for kind, n in (("practice", 1), ("practice_exam", 2), (None, 3)):
        s = db.create_review_session(exam_context_id=exam_id, total_questions=10,
                                     total_incorrect=n, session_kind=kind)
        for _ in range(n):
            db.create_question_entry(s.id, "A", "B")


@pytest.mark.parametrize("kind, expected", [
    (None, 6), ("all", 6), ("practice", 1), ("practice_exam", 2), ("unspecified", 3)])
def test_the_entry_browser_slot_filters(env, kind, expected):
    bridge, db, exam_id = env
    _seed_entries(db, exam_id)
    params = {"exam_context_id": exam_id}
    if kind is not None:
        params["session_kind"] = kind
    assert _ok(bridge.getEntriesPaginated(json.dumps(params)))["total"] == expected


@pytest.mark.parametrize("kind, expected", [
    (None, 6), ("practice", 1), ("practice_exam", 2), ("unspecified", 3)])
def test_the_analytics_slots_filter(env, kind, expected):
    bridge, db, exam_id = env
    _seed_entries(db, exam_id)
    overview = _ok(bridge.getAnalyticsOverview(json.dumps(
        {"exam_context_id": exam_id, "session_kind": kind})))
    assert overview["total_entries"] == expected
    tree = _ok(bridge.getSubjectHierarchyWithMistakes(json.dumps(
        {"exam_context_id": exam_id, "session_kind": kind})))
    assert tree["distinct_entries"] == expected


def test_the_session_import_carries_the_kind(env, tmp_path):
    bridge, db, exam_id = env
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"questions": [{"user_answer": "A", "correct_answer": "B"}]}))
    out = _ok(bridge.executeSessionImport(json.dumps({
        "file_path": str(f), "exam_context_id": exam_id, "field_mappings": [],
        "session_kind": "practice_exam"})))
    assert db.get_review_session(out["session_id"]).session_kind == "practice_exam"


# -- MCP ------------------------------------------------------------------------

@pytest.fixture
def served(tmp_path):
    from mcp_server import build_server
    from mcp_tools.context import stdio_context
    from tests.app._mcp_seed import seed_profile
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "kai")
    device = master.get_device_id()
    master.close()
    db = UserDatabase(profile.db_path, profile.user_id, "kai", device_id=device)
    try:
        exam_id = profile.exam_id
        db.create_review_session(exam_context_id=exam_id, total_questions=5,
                                 total_incorrect=1, session_name="Mock 1",
                                 session_kind="practice_exam")
    finally:
        db.close()
    return build_server(stdio_context(data, dev_tools=False)), exam_id


def test_mcp_session_reads_carry_and_filter_by_kind(served):
    from tests.app._mcp_seed import call
    server, exam_id = served
    items = call(server, "list_sessions", {"exam_context_id": exam_id})["items"]
    kinds = {s["name"]: s["kind"] for s in items}
    assert kinds == {"Mock 1": "practice_exam", "kai session": None}
    only = call(server, "list_sessions", {"exam_context_id": exam_id,
                                          "kind": "unspecified"})["items"]
    assert [s["name"] for s in only] == ["kai session"]
    assert call(server, "list_sessions", {"kind": "mock"})["code"] == "bad_argument"


def test_mcp_analytics_and_entries_take_the_kind_filter(served):
    from tests.app._mcp_seed import call
    server, exam_id = served
    all_ = call(server, "get_analytics_overview", {"exam_context_id": exam_id})
    exams = call(server, "get_analytics_overview", {"exam_context_id": exam_id,
                                                    "session_kind": "practice_exam"})
    assert all_["total_entries"] == 3 and exams["total_entries"] == 0
    entries = call(server, "list_entries", {"exam_context_id": exam_id,
                                            "session_kind": "unspecified"})
    assert entries["total"] == 3
    assert call(server, "get_tag_analytics", {"session_kind": "mock"})["code"] == "bad_argument"
