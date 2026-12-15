"""#831 Wave 0 through the bridge, a plugin, the session import and the MCP.

Every path that writes an entry keeps a logged session's totals right with
no code of its own, because the totals are counted when read; each path that
returns an entry or a session carries ``is_correct`` / ``totals_source``.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.bridge import DatabaseBridge
from app.plugin_api import PluginAPI
from database.user_db import UserDatabase

pytestmark = pytest.mark.unit


@pytest.fixture
def ctx(tmp_path):
    db = UserDatabase(tmp_path / "surfaces.db", user_id=1, username="sf_user")
    exam = db.create_exam_context(exam_name="SF Exam", exam_description="")
    subject = db.create_subject_node(exam_context="SF Exam", name="Renal",
                                     level_type="System")
    logged = db.create_review_session(exam_context_id=exam.id, total_questions=None,
                                      total_incorrect=None, totals_source="logged")
    bridge = DatabaseBridge(user_db=db)
    yield SimpleNamespace(db=db, exam=exam, subject=subject.id, logged=logged.id,
                          bridge=bridge, tmp=tmp_path)
    db.close()


def _ok(raw):
    payload = json.loads(raw)
    assert payload["success"], payload
    return payload.get("data")


def _session(c):
    return _ok(c.bridge.getReviewSession(c.logged))


def test_the_bridge_writes_and_the_totals_follow(ctx):
    made = _ok(ctx.bridge.createQuestionEntry(json.dumps({
        "review_session_id": ctx.logged, "user_answer": "", "correct_answer": "",
        "primary_subject_ids": [ctx.subject], "is_correct": True})))
    assert made["is_correct"] is True and made["is_draft"] is False
    s = _session(ctx)
    assert (s["total_questions"], s["total_incorrect"], s["totals_source"]) == (1, 0, "logged")

    _ok(ctx.bridge.updateQuestionEntry(made["id"], json.dumps({"is_correct": False})))
    s = _session(ctx)
    assert (s["total_questions"], s["total_incorrect"]) == (1, 1)

    _ok(ctx.bridge.deleteQuestionEntry(made["id"]))
    s = _session(ctx)
    assert (s["total_questions"], s["total_incorrect"]) == (0, 0)


def test_an_absent_is_correct_is_a_mistake_through_the_bridge(ctx):
    made = _ok(ctx.bridge.createQuestionEntry(json.dumps({
        "review_session_id": ctx.logged, "user_answer": "A", "correct_answer": "B"})))
    assert made["is_correct"] is False


def test_every_session_slot_carries_totals_source(ctx):
    listed = _ok(ctx.bridge.getReviewSessions(ctx.exam.id, True))
    assert [s["totals_source"] for s in listed] == ["logged"]
    created = _ok(ctx.bridge.createReviewSession(json.dumps({
        "exam_context_id": ctx.exam.id, "total_questions": 4, "total_incorrect": 1})))
    assert created["totals_source"] == "typed"
    updated = _ok(ctx.bridge.updateReviewSession(created["id"], json.dumps(
        {"session_name": "Renamed"})))
    assert updated["totals_source"] == "typed"


def test_typing_a_logged_sessions_totals_is_refused_through_the_bridge(ctx):
    payload = json.loads(ctx.bridge.updateReviewSession(
        ctx.logged, json.dumps({"total_incorrect": 3})))
    assert payload["success"] is False
    assert "delete an entry instead" in payload["error"]


def test_a_plugin_passes_is_correct_through(ctx):
    api = PluginAPI("p", ctx.db, ["read", "write:entries"])
    made = api.create_entry({"review_session_id": ctx.logged, "user_answer": "",
                             "correct_answer": "", "is_correct": True,
                             "primary_subject_ids": [ctx.subject]})
    assert made["is_correct"] is True
    api.update_entry(made["id"], {"is_correct": False})
    assert _session(ctx)["total_incorrect"] == 1


def test_the_session_import_makes_a_new_session_of_mistakes(ctx):
    """#831 Wave 2 (owner): the scraper import makes a NEW (logged) session,
    counted from what was imported; every row is a mistake."""
    path = ctx.tmp / "import.json"
    path.write_text(json.dumps({"questions": [
        {"user_answer": "A", "correct_answer": "B"},
        {"user_answer": "C", "correct_answer": "D"}]}), encoding="utf-8")
    result = _ok(ctx.bridge.executeSessionImport(json.dumps({
        "file_path": str(path), "exam_context_id": ctx.exam.id, "field_mappings": [
            {"source": "user_answer", "target": "user_answer"},
            {"source": "correct_answer", "target": "correct_answer"}]})))
    session = ctx.db.get_review_session(result["session_id"])
    assert session.totals_source == "logged"
    assert (session.total_questions, session.total_incorrect) == (2, 2)
    rows = ctx.db.fetchall("SELECT is_correct FROM question_entries"
                           " WHERE review_session_id = ?", (session.id,))
    assert [r["is_correct"] for r in rows] == [0, 0]


# ---------------------------------------------------------------- the MCP


def test_the_mcp_items_carry_the_fields(ctx):
    from mcp_tools.entries import entry_item
    from mcp_tools.sessions import session_item
    e = ctx.db.create_question_entry(review_session_id=ctx.logged, user_answer="",
                                     correct_answer="", is_correct=True,
                                     primary_subject_ids=[ctx.subject])
    assert entry_item(e)["is_correct"] is True
    item = session_item(ctx.db.get_review_session(ctx.logged))
    assert item["totals_source"] == "logged"
    assert (item["total_questions"], item["total_incorrect"]) == (1, 0)


def test_the_mcp_status_never_completes_a_logged_session_by_count():
    from mcp_tools.sessions import status_key
    s = SimpleNamespace(session_status="in_progress", total_incorrect=0,
                        entries_completed=0, totals_source="logged")
    # A typed session with 0 missed reads complete; a logged one does not.
    assert status_key(s) == "in_progress"
    s.total_incorrect, s.entries_completed = 3, 3
    assert status_key(s) == "in_progress"
    s.session_status = "completed"
    assert status_key(s) == "completed"
    s.session_status = "abandoned"
    assert status_key(s) == "abandoned"
    typed = SimpleNamespace(session_status="in_progress", total_incorrect=0,
                            entries_completed=0, totals_source="typed")
    assert status_key(typed) == "completed"
