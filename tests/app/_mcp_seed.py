"""Seed a WIMI data folder for the MCP server tests (#984 Wave 0).

Builds a real ``users.db`` and real profile databases through the public
database API, the way WIMI itself makes them, so the server reads files it
did not write and cannot cheat.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from database import MasterDatabase, UserDatabase


@dataclass
class SeededProfile:
    user_id: int
    username: str
    db_path: Path
    exam_id: int
    exam_name: str
    session_id: int
    entry_ids: list


def seed_profile(master: MasterDatabase, username: str, *, entries: int = 3,
                 theme_name: str = 'default') -> SeededProfile:
    user = master.create_user(username, username.title())
    path = master.ensure_user_database(user.id)
    db = UserDatabase(path, user.id, username, device_id=master.get_device_id())
    try:
        exam = db.create_exam_context(
            exam_name=f"{username} exam",
            exam_description="#984 Wave 0 seed",
            hierarchy_levels=["System", "Topic"],
        )
        subject = db.create_subject_node(
            exam_context=exam.exam_name, name=f"{username} cardio",
            level_type="Topic", exam_weight_low=10, exam_weight_high=10,
        )
        session = db.create_review_session(
            exam_context_id=exam.id, total_questions=40, total_incorrect=3,
            session_name=f"{username} session", date_encountered=date.today(),
        )
        ids = []
        with db.transaction():
            for i in range(entries):
                e = db.create_question_entry(
                    review_session_id=session.id,
                    question_id=f"{username}-Q{i:04d}",
                    user_answer="A", correct_answer="B",
                    perceived_difficulty=3,
                    reflection="I misread the stem.",
                    explanation="Preload versus afterload.",
                    primary_subject_ids=[subject.id],
                )
                ids.append(e.id)
        db.update_preferences(theme_name=theme_name)
        db.get_preferences()
    finally:
        db.close()
    return SeededProfile(user.id, username, path, exam.id, exam.exam_name,
                         session.id, ids)


def file_state(path: Path) -> tuple:
    """What a read must not change: the bytes, the mtime, and the
    ``schema_migrations`` rows, read on a fresh connection."""
    import sqlite3
    path = Path(path)
    conn = sqlite3.connect(path)
    try:
        migrations = conn.execute(
            "SELECT version, checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
    finally:
        conn.close()
    return (hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns, migrations)


def _client_info(client_name):
    if client_name is None:
        return {}
    from mcp import types
    return {"client_info": types.Implementation(name=client_name, version="1")}


async def call_in_memory(server, name: str, args: dict | None = None, *,
                         client_name: str | None = None):
    """Call one tool through the SDK's in-memory client; returns the JSON.
    ``client_name`` is the ``clientInfo.name`` the client sends (#1104)."""
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(
            server, **_client_info(client_name)) as client:
        result = await client.call_tool(name, args or {})
        return json.loads(result.content[0].text)


def call(server, name: str, args: dict | None = None, *,
         client_name: str | None = None):
    return asyncio.run(call_in_memory(server, name, args, client_name=client_name))


async def calls_in_memory(server, steps):
    """Several tool calls on ONE MCP session, as one conversation makes
    them (#1193 Wave 7: a tool may depend on an earlier call in the same
    session); returns each reply's JSON, in order."""
    from mcp.shared.memory import create_connected_server_and_client_session
    out = []
    async with create_connected_server_and_client_session(server) as client:
        for name, args in steps:
            result = await client.call_tool(name, args or {})
            out.append(json.loads(result.content[0].text))
    return out


def calls(server, *steps):
    """``calls(server, (name, args), ...)``: the replies, one session."""
    return asyncio.run(calls_in_memory(server, steps))


class PageStub:
    """A window whose question bank pane answers ``read_bank_page`` (#1198:
    a run's question must read the page before it changes anything). Give
    it as ``ServerContext.screen`` with ``bank_page_read_enabled`` on."""

    def __init__(self, text: str = "Question 1 of 40"):
        self.text = text
        self.reads = 0

    def read_bank_page(self, timeout=None):
        self.reads += 1
        return {"ok": True, "host": "bank.example", "title": "Block 3",
                "text": self.text}


#: The step that reads the page, for :func:`calls`.
READ_PAGE = ("read_bank_page", {})


async def call_text_in_memory(server, name: str, args: dict | None = None, *,
                              client_name: str | None = None) -> str:
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(
            server, **_client_info(client_name)) as client:
        result = await client.call_tool(name, args or {})
        return result.content[0].text


def call_text(server, name: str, args: dict | None = None) -> str:
    """The reply exactly as a client receives it, for measuring its size."""
    return asyncio.run(call_text_in_memory(server, name, args))


async def surface_in_memory(server) -> dict:
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(
            server) as client:
        return {
            'tools': sorted(t.name for t in (await client.list_tools()).tools),
            'resources': sorted(str(r.uri) for r in
                                (await client.list_resources()).resources),
            'prompts': sorted(p.name for p in
                              (await client.list_prompts()).prompts),
        }


@dataclass
class RichProfile:
    """What :func:`seed_rich_profile` made, by id, so a test can assert a
    known value rather than "something came back"."""
    base: SeededProfile
    system_id: int
    child_id: int
    child_edge_id: int
    source_id: int
    loose_source_id: int
    session_id: int
    entry_ids: list
    custom_tag_id: int
    entry_note_id: int
    free_note_id: int
    relation_id: int
    relation_type_id: int
    rejection_id: int
    goal_id: int
    planned_id: int
    template_id: int
    assessment_id: int
    second_exam_id: int
    axis_ids: tuple = ()
    axis_subject_ids: tuple = ()


def seed_rich_profile(master: MasterDatabase, username: str = "rhea") -> RichProfile:
    """One profile with something in every area Wave 2 reads (#984).

    Built through the public database API only. Every value a test asserts
    is set here with a literal, so a tool that returns the wrong row, or
    a row from the wrong area, fails on a name rather than on a count.
    """
    from database.domains._assessment_scoring import load_fixture

    base = seed_profile(master, username, entries=2)
    db = UserDatabase(base.db_path, base.user_id, username,
                      device_id=master.get_device_id())
    try:
        exam = base.exam_name
        system = db.create_subject_node(
            exam_context=exam, name="Cardiovascular", level_type="System",
            exam_weight_low=20, exam_weight_high=30)
        child = db.create_subject_node(
            exam_context=exam, name="Heart failure", level_type="Topic",
            parent_id=system.id, exam_weight_low=5, exam_weight_high=8)
        edge = db.get_edges_for_child(child.id)[0]
        db.update_edge_relative_weight(edge["edge_id"], 40.0, set_anchor=True,
                                       reason="seeded")

        db.seed_default_tags(exam)
        custom = db.create_tag(exam, "Seeded slip", description="seeded type")
        knowledge = next(t for t in db.get_tags_by_exam(exam)
                         if t.tag_name == "Knowledge Gap")

        bank = db.create_question_source(
            "UWorld", source_type="commercial_prep", exam_ids=[base.exam_id],
            url="https://example.invalid/uworld")
        loose = db.create_question_source("Loose bank")
        session = db.create_review_session(
            exam_context_id=base.exam_id, total_questions=20,
            total_incorrect=2, question_source_id=bank.id,
            session_name="Rich block 7", date_encountered=date.today())
        ids = []
        with db.transaction():
            for i, (subject, tags) in enumerate((
                    (child.id, [knowledge.id, custom.id]),
                    (system.id, [knowledge.id]))):
                e = db.create_question_entry(
                    review_session_id=session.id,
                    question_id=f"{username}-R{i:02d}",
                    user_answer="C", correct_answer="D",
                    perceived_difficulty=4, time_spent_seconds=90,
                    reflection="Confused systolic and diastolic failure.",
                    explanation="Ejection fraction is preserved in HFpEF.",
                    primary_subject_ids=[subject], tag_ids=tags)
                ids.append(e.id)
        # #888: the custom type stays on the entry after the exam drops it.
        db.remove_tag_from_exam(exam, custom.id)
        db.create_timer_round(session.id, 25)

        note = db.add_entry_note(ids[0], content_html="<p>Entry note</p>",
                                 linked_subject_ids=[child.id])
        free = db.add_free_note(content_html="<p>Free note on HF</p>",
                                linked_subject_ids=[child.id])

        rtype = next(t for t in db.get_relation_types(base.exam_id)
                     if not t.get("symmetric"))
        relation = db.create_subject_relation(
            system.id, child.id, "Cardiovascular disease causes HF.",
            relation_type_id=rtype["id"])
        rejection = db.record_relation_rejection(
            child.id, system.id, kind="not_related",
            relation_type_id=rtype["id"])

        db.set_weekly_goal(12, exam_context_id=base.exam_id)
        goal_id = db.get_user_goals(base.exam_id)[0]["goal_id"]
        template = db.create_session_template(
            "Morning block", exam_context_id=base.exam_id,
            default_questions=40)
        planned = db.create_planned_session(
            date.today(), exam_context_id=base.exam_id, title="Planned HF block",
            planned_questions=40, goal_id=goal_id)

        rec = db.start_assessment()
        values = {"nfc": 5, "lgo": 4, "importance": 5}
        for section in load_fixture("v1").sections:
            for item in section.items:
                db.submit_response(rec.id, item.item_code, values[section.name])
        db.finish_assessment(rec.id)

        second = db.create_exam_context(exam_name=f"{username} second exam",
                                        hierarchy_levels=["System"])
        # Two axes, so the cross-dimension recommendations have a cell.
        sys_axis = db.create_dimension(second.id, "System", 1)
        task_axis = db.create_dimension(second.id, "Task", 2)
        renal = db.create_subject_node(
            exam_context=second.exam_name, name="Renal", level_type="System",
            exam_weight_low=10, exam_weight_high=15, dimension_id=sys_axis)
        diagnosis = db.create_subject_node(
            exam_context=second.exam_name, name="Diagnosis", level_type="System",
            exam_weight_low=40, exam_weight_high=50, dimension_id=task_axis)
        axis_session = db.create_review_session(
            exam_context_id=second.id, total_questions=10, total_incorrect=2,
            session_name="Axis block", date_encountered=date.today())
        # A heatmap cell needs two entries before it is ranked.
        for n in (1, 2):
            db.create_question_entry(
                review_session_id=axis_session.id,
                question_id=f"{username}-AX{n}", user_answer="A",
                correct_answer="E", perceived_difficulty=5,
                primary_subject_ids=[renal.id, diagnosis.id])
    finally:
        db.close()
    return RichProfile(
        base=base, system_id=system.id, child_id=child.id,
        child_edge_id=edge["edge_id"], source_id=bank.id, loose_source_id=loose.id,
        session_id=session.id, entry_ids=ids, custom_tag_id=custom.id,
        entry_note_id=note.id, free_note_id=free.id,
        relation_id=relation["id"], relation_type_id=rtype["id"],
        rejection_id=rejection["id"], goal_id=goal_id,
        planned_id=planned["id"], template_id=template["id"],
        assessment_id=rec.id, second_exam_id=second.id,
        axis_ids=(sys_axis, task_axis), axis_subject_ids=(renal.id, diagnosis.id))
