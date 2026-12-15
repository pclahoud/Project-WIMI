"""#1107: the assistant knows the session import and proposes it.

* One writer: ``import_session_questions`` is what the wizard's
  ``executeSessionImport`` slot and an accepted ``import.session`` proposal
  both call (#67's rule).
* The proposal's preview, its refusals, accept, and undo.
* ``get_session_import_format`` serves the guide one section at a time,
  each under the reply cap, and ``propose_session_import`` files ONE
  proposal, behind the write switch, with decision 14's words check.
* Both tools are on the panel's, the HTTP and the stdio servers.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import date
from pathlib import Path

import pytest

from database import MasterDatabase, UserDatabase, proposal_ops
from database.exceptions import ProposalError, ValidationError
from database.proposal_ops_content import STUDENT_WORDS_LABEL
from database.proposal_ops_session_import import MAX_QUESTIONS, OP_NAME
from database.session_import import TARGET_FIELDS
from mcp_server import build_server
from mcp_tools import _paging
from mcp_tools.context import ServerContext, stdio_context

from tests.app._mcp_seed import (
    call, call_text, calls, file_state, seed_profile, surface_in_memory,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

QUESTIONS = [
    {"question_id": "17", "user_answer": "Afterload", "correct_answer": "Preload",
     "reflection": "I confused preload with afterload.", "perceived_difficulty": 3},
    {"question_id": "18", "user_answer": "B", "correct_answer": "D",
     "explanation": "Thiazides are first line.", "time_spent_seconds": 95},
]


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "dana")
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username, device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True)
    finally:
        gui.close()
    proposal_ops.register_builtin_ops()
    return {"data": data, "profile": profile, "device_id": device_id}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _server(folder, messages=None):
    ctx = stdio_context(folder["data"], dev_tools=True)
    ctx.student_messages = messages
    return build_server(ctx)


def _sessions(gui):
    return gui.fetchone("SELECT COUNT(*) AS n FROM review_sessions")["n"]


# -- the shared writer -----------------------------------------------------------

def test_the_writer_makes_one_logged_session_of_drafted_mistakes(folder):
    gui = _gui(folder)
    try:
        out = gui.import_session_questions(
            folder["profile"].exam_id, QUESTIONS,
            [{"source": t, "target": t} for t in TARGET_FIELDS],
            session_name="Block 4", date_encountered="2026-11-20")
        session = gui.fetchone("SELECT * FROM review_sessions WHERE id = ?",
                               (out["session"].id,))
        assert session["totals_source"] == "logged"
        assert session["date_encountered"] == "2026-11-20"
        rows = gui.fetchall("SELECT * FROM question_entries WHERE review_session_id = ?"
                            " ORDER BY id", (out["session"].id,))
        assert [r["question_id"] for r in rows] == ["17", "18"]
        assert all(r["is_correct"] == 0 and r["is_draft"] for r in rows)
        assert rows[1]["time_spent_seconds"] == 95
        assert out["errors"] == []
    finally:
        gui.close()


def test_the_wizard_imports_the_rest_and_a_proposal_imports_nothing(folder):
    bad = QUESTIONS + [{"user_answer": "x", "perceived_difficulty": 9}]
    mappings = [{"source": t, "target": t} for t in TARGET_FIELDS]
    gui = _gui(folder)
    try:
        lenient = gui.import_session_questions(folder["profile"].exam_id, bad, mappings)
        assert len(lenient["entries"]) == 2
        assert lenient["errors"] and lenient["errors"][0].startswith("Question 3:")
        before = _sessions(gui)
        with pytest.raises(ValidationError, match="Question 3"):
            gui.import_session_questions(folder["profile"].exam_id, bad, mappings,
                                         all_or_nothing=True)
        assert _sessions(gui) == before
    finally:
        gui.close()


def test_the_wizards_slot_goes_through_the_shared_writer(folder, tmp_path, monkeypatch):
    """Mutation check: put a second writer back in executeSessionImport and
    the spy is never called."""
    from app.bridge import DatabaseBridge
    path = tmp_path / "block.json"
    path.write_text(json.dumps({"questions": QUESTIONS}), encoding="utf-8")
    gui = _gui(folder)
    calls = []
    real = gui.import_session_questions

    def spy(*a, **k):
        calls.append((a, k))
        return real(*a, **k)

    monkeypatch.setattr(gui, "import_session_questions", spy)
    try:
        bridge = DatabaseBridge(user_db=gui)
        reply = json.loads(bridge.executeSessionImport(json.dumps({
            "file_path": str(path), "exam_context_id": folder["profile"].exam_id,
            "field_mappings": [{"source": "user_answer", "target": "user_answer"}],
            "session_kind": "practice", "session_duration_minutes": 0})))
        assert reply["success"], reply
        assert reply["data"]["entries_created"] == 2
        assert len(calls) == 1
        assert calls[0][1]["session_duration_minutes"] == 0
    finally:
        gui.close()


def test_the_js_target_list_is_the_writers():
    js = (REPO / "src" / "web" / "js" / "session_import.js").read_text(encoding="utf-8")
    block = js[js.index("const TARGET_FIELDS"):js.index("];", js.index("const TARGET_FIELDS"))]
    values = [v for v in re.findall(r"value: '([^']+)'", block) if v != "(skip)"]
    assert tuple(values) == TARGET_FIELDS


def test_the_guide_names_every_entry_field_and_every_suggested_name():
    guide = (REPO / "docs" / "examples" / "session_import_format.md").read_text(encoding="utf-8")
    js = (REPO / "src" / "web" / "js" / "session_import.js").read_text(encoding="utf-8")
    auto = js[js.index("const AUTO_DETECT_MAP"):js.index("};", js.index("const AUTO_DETECT_MAP"))]
    for name in TARGET_FIELDS + tuple(re.findall(r"'([a-z_]+)':", auto)):
        assert f"`{name}`" in guide, name


# -- the operation ---------------------------------------------------------------

def _payload(folder, **over):
    payload = {"exam_context_id": folder["profile"].exam_id, "questions": QUESTIONS,
               "date_encountered": "2026-11-20", "session_name": "Block 4"}
    payload.update(over)
    return payload


def test_the_card_shows_every_question_and_what_each_entry_is(folder):
    gui = _gui(folder)
    try:
        prepared = gui.prepare_proposal(OP_NAME, _payload(folder, questions=QUESTIONS + [
            {"user_answer": "C", "images": [{"filename": "a.png"}]}]))
    finally:
        gui.close()
    fields = {f["key"]: f for f in prepared["preview"]["fields"]}
    assert "3 questions" in prepared["preview"]["sentence"]
    assert fields["q1_reflection"]["kind"] == "rich"
    assert fields["q2_explanation"]["value"] == "Thiazides are first line."
    assert "draft" in fields["every_entry"]["value"]
    assert "1 question name an image" in fields["images"]["value"]
    assert STUDENT_WORDS_LABEL in fields["q1_reflection"]["label"]
    assert fields["session_name"]["editable"] and fields["date_encountered"]["editable"]


@pytest.mark.parametrize("over, says", [
    ({"questions": []}, "non-empty questions"),
    ({"questions": [{"user_answer": "A"}] * (MAX_QUESTIONS + 1)}, "at most"),
    ({"questions": [{"unmapped": "x"}]}, "empty entry"),
    ({"questions": [{"user_answer": "A", "perceived_difficulty": 7}]}, "1 to 5"),
    ({"field_mappings": [{"source": "a", "target": "is_correct"}]}, "not an entry field"),
    ({"field_mappings": [{"source": "a", "target": "(skip)"}]}, "(skip)"),
    ({"date_encountered": "20 Nov"}, "YYYY-MM-DD"),
    ({"session_kind": "exam"}, "practice_exam"),
    ({"exam_context_id": 999}, "not found"),
    ({"is_correct": True}, "Unknown field"),
])
def test_what_the_proposal_refuses(folder, over, says):
    gui = _gui(folder)
    try:
        with pytest.raises(ProposalError, match=re.escape(says)):
            gui.prepare_proposal(OP_NAME, _payload(folder, **over))
    finally:
        gui.close()


def test_a_bank_not_listed_on_the_exam_is_refused(folder):
    gui = _gui(folder)
    try:
        bank = gui.create_question_source(source_name="Elsewhere", exam_ids=[])
        with pytest.raises(ProposalError, match="not listed"):
            gui.prepare_proposal(OP_NAME, _payload(folder, question_source_id=bank.id))
    finally:
        gui.close()


def test_accepting_goes_through_the_writer_and_undo_removes_it(folder, monkeypatch):
    gui = _gui(folder)
    calls = []
    real = gui.import_session_questions

    def spy(*a, **k):
        calls.append(k)
        return real(*a, **k)

    monkeypatch.setattr(gui, "import_session_questions", spy)
    try:
        before = _sessions(gui)
        made = gui.create_proposal(OP_NAME, _payload(folder))
        batch, pid = made["batch_id"], made["proposal_id"]
        gui.apply_proposals([pid], edits={pid: {"session_name": "Renamed"}})
        assert calls and calls[0]["all_or_nothing"] is True
        assert _sessions(gui) == before + 1
        row = gui.fetchone("SELECT session_name FROM review_sessions ORDER BY id DESC LIMIT 1")
        assert row["session_name"] == "Renamed"
        gui.undo_assistant_batch(batch)
        assert _sessions(gui) == before
    finally:
        gui.close()


def test_undo_leaves_alone_an_import_the_student_has_worked_on(folder):
    gui = _gui(folder)
    try:
        made = gui.create_proposal(OP_NAME, _payload(folder))
        batch, pid = made["batch_id"], made["proposal_id"]
        gui.apply_proposals([pid])
        entry = gui.fetchone("SELECT id FROM question_entries ORDER BY id DESC LIMIT 1")["id"]
        gui.update_question_entry(entry, reflection="My own words now.")
        with pytest.raises(ProposalError, match="changed again"):
            gui.undo_assistant_batch(batch)
        assert gui.fetchone("SELECT COUNT(*) AS n FROM question_entries WHERE id = ?",
                            (entry,))["n"] == 1
    finally:
        gui.close()


# -- the tools --------------------------------------------------------------------

def test_the_format_is_served_section_by_section_under_the_cap(folder):
    from mcp_tools.import_format import sections, session_guide_text
    server = _server(folder)
    index = call(server, "get_session_import_format")
    assert "A session import by an assistant" in index["sections"]
    assert set(index["start_with"]) <= set(index["sections"])
    for title, _ in sections(session_guide_text()):
        text = call_text(server, "get_session_import_format", {"section": title})
        assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES, title
        assert json.loads(text)["section"] == title
    unknown = call(server, "get_session_import_format", {"section": "Nope"})
    assert unknown["error"] == "unknown_section"


def test_the_served_guide_is_the_markdown_source():
    from mcp_tools.import_format import session_guide_text
    source = (REPO / "docs" / "examples" / "session_import_format.md").read_text(encoding="utf-8")
    assert session_guide_text() == source.rstrip("\n")


def _propose_args(folder, **over):
    args = {"exam_context_id": folder["profile"].exam_id,
            "file_json": {"session_name": "AMBOSS Block 12",
                          "date_scraped": "2026-11-20T18:04:00Z",
                          "questions": QUESTIONS}}
    args.update(over)
    return args


def _propose(server, args):
    """``propose_session_import`` the way a conversation calls it (#1193
    Wave 7): after reading ``get_session_import_format`` on the same MCP
    session."""
    _index, reply = calls(server, ("get_session_import_format", {}),
                          ("propose_session_import", args))
    return reply


def test_a_proposal_writes_only_the_proposal_tables(folder):
    gui = _gui(folder)
    try:
        before_sessions = _sessions(gui)
    finally:
        gui.close()
    filed = _propose(_server(folder), _propose_args(folder))
    assert filed["status"] == "pending", filed
    assert filed["summary"]["questions"] == 2
    gui = _gui(folder)
    try:
        assert _sessions(gui) == before_sessions
        row = gui.fetchone("SELECT payload_json FROM assistant_proposals WHERE id = ?",
                           (filed["proposal_id"],))
        payload = json.loads(row["payload_json"])
        assert payload["session_name"] == "AMBOSS Block 12"
        assert payload["date_encountered"] == "2026-11-20"
        assert payload["words"] == "unverified"
    finally:
        gui.close()


def test_with_the_switch_off_nothing_is_filed(folder):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=False)
    finally:
        gui.close()
    before = file_state(folder["profile"].db_path)
    reply = _propose(_server(folder), _propose_args(folder))
    assert reply["code"] == "writes_off"
    assert file_state(folder["profile"].db_path) == before


def test_in_the_panel_words_the_student_never_typed_are_refused(folder):
    server = _server(folder, messages=["Thiazides are first line."])
    reply = _propose(server, _propose_args(folder))
    assert reply["code"] == "not_the_students_words", reply
    assert "Question 1" in reply["error"] and "reflection" in reply["error"]


def test_in_the_panel_a_pasted_json_file_counts_as_the_students_words(folder):
    pasted = json.dumps({"questions": QUESTIONS + [
        {"user_answer": "A", "explanation": '<p class="x">Say "why"\nhere</p>'}]})
    server = _server(folder, messages=[pasted])
    filed = _propose(server, _propose_args(
        folder, file_json=pasted))
    assert filed["status"] == "pending", filed
    gui = _gui(folder)
    try:
        row = gui.fetchone("SELECT payload_json FROM assistant_proposals WHERE id = ?",
                           (filed["proposal_id"],))
        assert json.loads(row["payload_json"])["words"] == "checked"
    finally:
        gui.close()


def test_a_refusal_from_the_operation_is_a_sentence(folder):
    reply = _propose(_server(folder), _propose_args(
        folder, file_json={"questions": [{"user_answer": "A", "perceived_difficulty": 0}]}))
    assert reply.get("status") != "pending"
    assert "1 to 5" in json.dumps(reply)


def test_both_tools_are_on_every_transport(tmp_path):
    from app.assistant.client import panel_context

    def no_profile():
        raise AssertionError("listing tools must not open a profile")

    def names(ctx):
        return set(asyncio.run(surface_in_memory(build_server(ctx)))["tools"])

    wanted = {"get_session_import_format", "propose_session_import"}
    assert wanted <= names(stdio_context(tmp_path))
    assert wanted <= names(ServerContext(app_data_dir=tmp_path, profile_resolver=no_profile,
                                         transport="http"))
    assert wanted <= names(panel_context(app_data_dir=tmp_path, profile_resolver=no_profile,
                                         student_messages=[]))


# -- #1193 Wave 7: rules the tool enforces ------------------------------------------

def _proposal_count(folder):
    gui = _gui(folder)
    try:
        return gui.fetchone("SELECT COUNT(*) AS n FROM assistant_proposals")["n"]
    finally:
        gui.close()


def test_the_import_is_refused_until_this_conversation_reads_the_format(folder):
    from mcp_tools.propose_content import READ_FIRST_CODE
    server = _server(folder)
    refused, _index, filed = calls(
        server,
        ("propose_session_import", _propose_args(folder)),
        ("get_session_import_format", {}),
        ("propose_session_import", _propose_args(folder)))
    assert refused["code"] == READ_FIRST_CODE, refused
    assert "get_session_import_format" in refused["error"]
    assert filed["status"] == "pending", filed
    assert _proposal_count(folder) == 1


def test_reading_a_section_counts_and_another_conversation_does_not(folder):
    from mcp_tools.propose_content import READ_FIRST_CODE
    server = _server(folder)
    # Read in one conversation (MCP session), proposed in a new one.
    call(server, "get_session_import_format")
    refused = call(server, "propose_session_import", _propose_args(folder))
    assert refused["code"] == READ_FIRST_CODE, refused
    # An unknown section is not a read; a real one is.
    unknown, still = calls(server, ("get_session_import_format", {"section": "Nope"}),
                           ("propose_session_import", _propose_args(folder)))
    assert unknown["error"] == "unknown_section"
    assert still["code"] == READ_FIRST_CODE, still
    _section, filed = calls(
        server, ("get_session_import_format", {"section": "File structure"}),
        ("propose_session_import", _propose_args(folder)))
    assert filed["status"] == "pending", filed


def test_the_same_file_twice_in_one_conversation_is_refused(folder):
    """"Never import the same file again" is enforced while the first import
    stands; a different file, or the same one after an undo, goes in."""
    from mcp_tools.propose_content import SAME_FILE_CODE
    other = _propose_args(folder, file_json={"session_name": "Block 13",
                                             "questions": QUESTIONS[:1]})
    server = _server(folder)
    _index, first, again, renamed, different = calls(
        server,
        ("get_session_import_format", {}),
        ("propose_session_import", _propose_args(folder)),
        ("propose_session_import", _propose_args(folder)),
        ("propose_session_import", _propose_args(folder, session_name="Another name")),
        ("propose_session_import", other))
    assert first["status"] == "pending", first
    assert again["code"] == SAME_FILE_CODE, again
    assert again["proposal_id"] == first["proposal_id"]
    assert "propose_entry_change" in again["error"]
    assert "waiting for the student" in again["error"]
    assert renamed["code"] == SAME_FILE_CODE, renamed
    assert different["status"] == "pending", different
    assert _proposal_count(folder) == 2


def test_the_same_file_is_accepted_again_once_the_first_was_undone(folder):
    from mcp_tools.propose_content import SAME_FILE_CODE

    async def run():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(_server(folder)) as client:
            async def tool(name, args):
                result = await client.call_tool(name, args)
                return json.loads(result.content[0].text)
            await tool("get_session_import_format", {})
            first = await tool("propose_session_import", _propose_args(folder))
            gui = _gui(folder)
            try:
                gui.apply_proposals([first["proposal_id"]])
            finally:
                gui.close()
            applied = await tool("propose_session_import", _propose_args(folder))
            gui = _gui(folder)
            try:
                assert gui.undo_assistant_proposal(first["proposal_id"])["undone"]
            finally:
                gui.close()
            after_undo = await tool("propose_session_import", _propose_args(folder))
            return applied, after_undo

    applied, after_undo = asyncio.run(run())
    assert applied["code"] == SAME_FILE_CODE, applied
    assert "still in WIMI" in applied["error"]
    assert after_undo["status"] == "pending", after_undo
