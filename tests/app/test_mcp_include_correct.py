"""#831 Wave 1 over MCP: the mistake tools take ``include_correct`` and
count mistakes without it, and ``propose_entry`` can file a question the
student answered correctly.

The seed is ``seed_profile``'s three mistakes plus a **logged** session
holding two correct answers on the same subject, so every mistake tool
reads 3 by default and 5 with the switch.
"""
from __future__ import annotations

import asyncio
from datetime import date

import pytest

from database import MasterDatabase, UserDatabase
from mcp_server import build_server
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import call, seed_profile

pytestmark = pytest.mark.unit

#: The tools the plan names, each with the include_correct argument.
MISTAKE_TOOLS = (
    "get_analytics_overview", "get_subject_analytics", "get_tag_analytics",
    "get_subject_deep_dive", "get_weight_analysis", "get_study_recommendations",
    "get_difficulty_time_quadrants", "get_source_comparison",
)


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "cora")
    device_id = master.get_device_id()
    master.close()
    db = UserDatabase(profile.db_path, profile.user_id, profile.username,
                      device_id=device_id)
    try:
        db.update_device_settings(mcp_write_enabled=True)
        subject = db.fetchone("SELECT id FROM subject_nodes")["id"]
        logged = db.create_review_session(
            exam_context_id=profile.exam_id, total_questions=1, total_incorrect=0,
            session_name="cora logged", date_encountered=date.today(),
            totals_source="logged")
        for _ in range(2):
            e = db.create_question_entry(
                review_session_id=logged.id, user_answer="", correct_answer="",
                primary_subject_ids=[subject], is_correct=True)
            assert e.is_correct and not e.is_draft
    finally:
        db.close()
    return {"data": data, "profile": profile, "device_id": device_id,
            "subject": subject, "logged_id": logged.id}


def _server(folder):
    return build_server(stdio_context(folder["data"], dev_tools=True))


def _schemas(server):
    async def described():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(server) as client:
            return {t.name: t for t in (await client.list_tools()).tools}
    return asyncio.run(described())


def test_every_mistake_tool_takes_the_switch_off_by_default(folder):
    tools = _schemas(_server(folder))
    for name in MISTAKE_TOOLS:
        prop = tools[name].inputSchema["properties"].get("include_correct")
        assert prop is not None, name
        assert prop.get("default") is False, (name, prop)
        assert "include_correct adds questions logged as answered" in " ".join(
            tools[name].description.split()), name


@pytest.mark.parametrize("name,args,read", [
    ("get_analytics_overview", {}, lambda r: r["total_entries"]),
    ("get_source_comparison", {}, lambda r: r["total_entries"]),
    ("get_subject_analytics", {}, lambda r: r["items"][0]["mistake_count"]),
])
def test_a_mistake_tool_counts_mistakes_unless_asked(folder, name, args, read):
    server = _server(folder)
    args = {"exam_context_id": folder["profile"].exam_id, **args}
    off = read(call(server, name, args))
    on = read(call(server, name, {**args, "include_correct": True}))
    assert (off, on) == (3, 5)


def test_the_deep_dive_and_weight_tools_follow_the_switch(folder):
    server = _server(folder)
    exam = folder["profile"].exam_id
    dd = {"subject_id": folder["subject"], "exam_context_id": exam}
    assert call(server, "get_subject_deep_dive", dd)["total_mistakes"] == 3
    assert call(server, "get_subject_deep_dive",
                {**dd, "include_correct": True})["total_mistakes"] == 5
    off = call(server, "get_weight_analysis", {"exam_context_id": exam})
    on = call(server, "get_weight_analysis",
              {"exam_context_id": exam, "include_correct": True})
    assert (off["total_mistakes"], off["counts"]) == (3, "mistakes")
    assert (on["total_mistakes"], on["counts"]) == (5, "entries")


def test_propose_entry_files_a_correct_answer(folder):
    server = _server(folder)
    filed = call(server, "propose_entry", {
        "review_session_id": folder["logged_id"], "is_correct": True,
        "primary_subject_ids": [folder["subject"]]})
    assert filed["status"] == "pending", filed
    p = folder["profile"]
    db = UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])
    try:
        before = db.fetchone(
            "SELECT COUNT(*) AS n FROM question_entries WHERE is_correct = 1")["n"]
        db.apply_proposals([filed["proposal_id"]])
        after = db.fetchone(
            "SELECT COUNT(*) AS n FROM question_entries WHERE is_correct = 1")["n"]
        assert after == before + 1
    finally:
        db.close()


def test_propose_entry_is_a_mistake_without_the_flag(folder):
    """The default stays a mistake, so a caller from before #831 files
    exactly what it filed before."""
    server = _server(folder)
    filed = call(server, "propose_entry", {
        "review_session_id": folder["profile"].session_id,
        "user_answer": "A", "correct_answer": "C",
        "primary_subject_ids": [folder["subject"]]})
    assert filed["status"] == "pending", filed


def test_a_correct_answer_in_a_typed_session_is_refused(folder):
    reply = call(_server(folder), "propose_entry", {
        "review_session_id": folder["profile"].session_id, "is_correct": True,
        "primary_subject_ids": [folder["subject"]]})
    assert reply.get("code") == "proposal_refused", reply
