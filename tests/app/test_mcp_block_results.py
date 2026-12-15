"""#831 Wave 4: block results through the MCP tools.

``prepare_block_results`` reads (and uses the panel's open-session snapshot
when no session is named); ``propose_block_results`` files ONE proposal in a
batch of its own, refuses a row whose bank id or category is not in the
student's messages when the server has them, and replies with counts small
enough for the reply cap even at 100 rows with every label at its longest;
``propose_bank_category_subjects`` corrects the bank's memory.
"""
from __future__ import annotations

import pytest

from database import MasterDatabase, UserDatabase, proposal_ops
from mcp_server import build_server
from mcp_tools import _paging
from mcp_tools.context import stdio_context

from tests.app._mcp_seed import call, call_text, calls, file_state, seed_profile

pytestmark = pytest.mark.unit

FORMAT = {"result_column": "Result", "category_columns": ["Subject", "System"],
          "question_id_column": "ID"}


@pytest.fixture
def folder(tmp_path):
    data = tmp_path / "data"
    master = MasterDatabase(data_dir=data, error_logger=None)
    profile = seed_profile(master, "dana")
    device_id = master.get_device_id()
    master.close()
    gui = UserDatabase(profile.db_path, profile.user_id, profile.username,
                       device_id=device_id)
    try:
        gui.update_device_settings(mcp_write_enabled=True)
        subject = gui.fetchone("SELECT id FROM subject_nodes")["id"]
        bank = gui.create_question_source("UWorld", exam_ids=[profile.exam_id])
        logged = gui.create_review_session(
            exam_context_id=profile.exam_id, total_questions=None,
            total_incorrect=None, question_source_id=bank.id,
            session_name="Block 12", totals_source="logged")
        gui.set_bank_category_subjects(bank.id, profile.exam_id, [
            {"category": ["Cardiovascular", "Heart"], "subject_id": subject}])
    finally:
        gui.close()
    return {"data": data, "profile": profile, "device_id": device_id,
            "subject": subject, "bank": bank.id, "logged": logged.id}


def _gui(folder):
    p = folder["profile"]
    return UserDatabase(p.db_path, p.user_id, p.username, device_id=folder["device_id"])


def _server(folder, messages=None, open_session=None):
    ctx = stdio_context(folder["data"], dev_tools=True)
    ctx.student_messages = messages
    ctx.open_session = open_session
    return build_server(ctx)


def _rows(n=3, category=("Cardiovascular", "Heart")):
    return [{"position": i, "bank_qid": str(1000 + i),
             "result": "correct" if i % 2 else "incorrect",
             "bank_category": list(category)} for i in range(1, n + 1)]


def _args(folder, **over):
    args = {"review_session_id": folder["logged"], "rows": _rows(),
            "bank_label": "UWorld", **FORMAT}
    args.update(over)
    return args


def _propose(server, args, prepare_session=None):
    """``propose_block_results`` the way a conversation calls it (#1193
    Wave 7): ``prepare_block_results`` first, on the same MCP session, for
    the session the block names (or the open one)."""
    prepare = {}
    sid = args.get("review_session_id", prepare_session)
    if sid is not None:
        prepare["review_session_id"] = sid
    _prepared, reply = calls(server, ("prepare_block_results", prepare),
                             ("propose_block_results", args))
    return reply


async def _propose_text_in_memory(server, args):
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(server) as client:
        await client.call_tool("prepare_block_results",
                               {"review_session_id": args["review_session_id"]})
        result = await client.call_tool("propose_block_results", args)
        return result.content[0].text


def _propose_text(server, args):
    import asyncio
    return asyncio.run(_propose_text_in_memory(server, args))


def test_every_block_tool_is_served(folder):
    from tests.app._mcp_seed import surface_in_memory
    import asyncio
    names = asyncio.run(surface_in_memory(_server(folder)))["tools"]
    assert {"prepare_block_results", "propose_block_results",
            "propose_bank_category_subjects"} <= set(names)
    assert "entry.block_results" in proposal_ops.names()
    assert "bank.category_subjects" in proposal_ops.names()


def test_prepare_reads_the_session_bank_and_memory_and_writes_nothing(folder):
    before = file_state(folder["profile"].db_path)
    reply = call(_server(folder), "prepare_block_results",
                 {"review_session_id": folder["logged"]})
    assert reply["session"]["bank"] == "UWorld"
    assert reply["accepts_block_results"] is True
    assert reply["remembered_format"] is None and reply["format_is_new"]
    assert reply["remembered_categories"]["items"][0]["category"] == (
        "Cardiovascular › Heart")
    assert reply["max_rows"] == 100 and reply["how_to"]
    assert file_state(folder["profile"].db_path) == before


def test_prepare_uses_the_open_session_and_says_so_without_one(folder):
    reply = call(_server(folder, open_session=lambda: folder["logged"]),
                 "prepare_block_results", {})
    assert reply["session"]["id"] == folder["logged"]
    assert reply["chosen_by"] == "open_in_entry_form"
    none = call(_server(folder), "prepare_block_results", {})
    assert none["code"] == "no_session" and "list_sessions" in none["error"]


def test_prepare_says_an_older_session_is_refused(folder):
    reply = call(_server(folder), "prepare_block_results",
                 {"review_session_id": folder["profile"].session_id})
    assert reply["accepts_block_results"] is False and "new session" in reply["refused"]


def test_propose_files_one_proposal_in_its_own_batch(folder):
    server = _server(folder)
    filed = _propose(server, _args(folder))
    assert filed["status"] == "pending", filed
    assert filed["summary"]["counts"]["rows"] == 3
    assert filed["summary"]["format_is_new"] is True
    assert "confirm how the table" not in filed["next"]
    assert "preview" not in filed
    gui = _gui(folder)
    try:
        batch = gui.get_assistant_batch(filed["batch_id"])
        assert batch["title"] == "Block results: UWorld"
        assert gui.fetchone("SELECT COUNT(*) AS n FROM question_entries WHERE"
                            " review_session_id = ?", (folder["logged"],))["n"] == 0
        row = gui.fetchone("SELECT payload_json FROM assistant_proposals WHERE id = ?",
                           (filed["proposal_id"],))
        assert '"source_check": "unverified"' in row["payload_json"]
    finally:
        gui.close()
    second = _propose(server, _args(folder))
    assert second["batch_id"] != filed["batch_id"]


def test_with_the_switch_off_nothing_is_filed(folder):
    gui = _gui(folder)
    try:
        gui.update_device_settings(mcp_write_enabled=False)
    finally:
        gui.close()
    before = file_state(folder["profile"].db_path)
    reply = _propose(_server(folder), _args(folder))
    assert reply["code"] == "writes_off"
    assert file_state(folder["profile"].db_path) == before


def test_in_the_panel_a_row_not_in_the_selection_is_refused(folder):
    said = ["> 1\t1001\tCorrect\tCardiovascular\tHeart\n> 2\t1002\tIncorrect\t"
            "Cardiovascular\tHeart\n> 3\t1003\tCorrect\tCardiovascular\tHeart"]
    ok = _propose(_server(folder, messages=said), _args(folder))
    assert ok["status"] == "pending", ok
    gui = _gui(folder)
    try:
        row = gui.fetchone("SELECT payload_json FROM assistant_proposals WHERE id = ?",
                           (ok["proposal_id"],))
        assert '"source_check": "checked"' in row["payload_json"]
    finally:
        gui.close()
    rows = _rows()
    rows[1]["bank_qid"] = "9999"
    refused = _propose(_server(folder, messages=said), _args(folder, rows=rows))
    assert refused["code"] == "block_results_refused"
    assert "Question 2's bank id" in refused["error"]


def test_a_validation_refusal_names_the_row(folder):
    rows = _rows()
    rows[2]["result"] = "maybe"
    reply = _propose(_server(folder), _args(folder, rows=rows))
    assert reply["code"] == "block_results_refused" and "Question 3" in reply["error"]


def test_no_session_is_refused_with_the_question_to_ask(folder):
    args = _args(folder)
    del args["review_session_id"]
    reply = call(_server(folder), "propose_block_results", args)
    assert reply["code"] == "no_session"
    used = _propose(_server(folder, open_session=lambda: folder["logged"]), args)
    assert used["status"] == "pending"


def test_a_hundred_rows_at_their_longest_stay_under_the_cap(folder):
    rows = [{"position": i, "bank_qid": f"{i:040d}", "result": "omitted",
             "bank_category": [f"{chr(65 + k)}{i:03d}" + "x" * 116 for k in range(4)]}
            for i in range(1, 101)]
    args = _args(folder, rows=rows, bank_label="B" * 100,
                 result_column="R" * 60, category_columns=["C" * 59 + str(k) for k in range(4)],
                 question_id_column="Q" * 60)
    text = _propose_text(_server(folder), args)
    assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES
    assert '"status": "pending"' in text or '"status":"pending"' in text
    prepared = call_text(_server(folder), "prepare_block_results",
                         {"review_session_id": folder["logged"]})
    assert len(prepared.encode("utf-8")) <= _paging.MAX_REPLY_BYTES


def test_the_mapping_correction_tool_proposes(folder):
    gui = _gui(folder)
    try:
        other = gui.create_subject_node(exam_context=folder["profile"].exam_name,
                                        name="Valves", level_type="Topic")
    finally:
        gui.close()
    filed = call(_server(folder), "propose_bank_category_subjects", {
        "question_source_id": folder["bank"], "exam_context_id": folder["profile"].exam_id,
        "mappings": [{"category": ["Cardiovascular", "Heart"], "subject_id": other.id}]})
    assert filed["status"] == "pending", filed
    gui = _gui(folder)
    try:
        assert gui.get_bank_category_subjects(folder["bank"])[0]["subject_id"] == folder["subject"]
        gui.apply_proposals([filed["proposal_id"]])
        assert gui.get_bank_category_subjects(folder["bank"])[0]["subject_id"] == other.id
    finally:
        gui.close()



def test_a_client_cannot_send_the_students_marks(folder):
    """Review of PR #1076, finding 4: the tool keeps only a row's own fields."""
    rows = _rows()
    rows[0].update({"mapped_by": "student", "action_by": "student",
                    "result_by": "student", "action": "log", "match": {"entry_id": 1}})
    filed = _propose(_server(folder), _args(folder, rows=rows))
    assert filed["status"] == "pending", filed
    gui = _gui(folder)
    try:
        row = gui.fetchone("SELECT payload_json FROM assistant_proposals WHERE id = ?",
                           (filed["proposal_id"],))
        assert '"student"' not in row["payload_json"]
    finally:
        gui.close()



def test_prepare_stays_under_the_cap_with_both_pages_full_and_long(folder):
    """Review of PR #1076, finding 7: 100 remembered categories at the
    longest a category can be, and 100 entries with long ids and subject
    names, at the client's largest page: the WHOLE reply fits."""
    gui = _gui(folder)
    try:
        long_subject = gui.create_subject_node(
            exam_context=folder["profile"].exam_name, name="S" * 200, level_type="Topic")
        gui.set_bank_category_subjects(folder["bank"], folder["profile"].exam_id, [
            {"category": [f"{i:03d}" + "c" * 117 for _ in range(4)], "subject_id": long_subject.id}
            for i in range(100)])
        for i in range(100):
            gui.create_question_entry(
                review_session_id=folder["logged"], user_answer="", correct_answer="",
                question_id=f"{i:03d}" + "q" * 200, primary_subject_ids=[long_subject.id])
    finally:
        gui.close()
    text = call_text(_server(folder), "prepare_block_results",
                     {"review_session_id": folder["logged"], "limit": 100})
    assert len(text.encode("utf-8")) <= _paging.MAX_REPLY_BYTES
    import json
    reply = json.loads(text)
    pages = (reply["remembered_categories"], reply["logged_entries"])
    assert any(p["truncated"] for p in pages), "the seed was not big enough to need fitting"
    for p in pages:
        if p["truncated"]:
            assert p["next_offset"] == p["offset"] + len(p["items"])


# -- #1193 Wave 7: prepare first ------------------------------------------------

def test_propose_is_refused_until_this_conversation_prepares_the_session(folder):
    """The description's "call prepare_block_results first" is enforced:
    refused (and nothing filed) before, filed after, on one session."""
    from mcp_tools.propose_content import READ_FIRST_CODE
    server = _server(folder)
    refused, prepared, filed = calls(
        server,
        ("propose_block_results", _args(folder)),
        ("prepare_block_results", {"review_session_id": folder["logged"]}),
        ("propose_block_results", _args(folder)))
    assert refused["code"] == READ_FIRST_CODE, refused
    assert "prepare_block_results" in refused["error"]
    assert str(folder["logged"]) in refused["error"]
    assert prepared["session"]["id"] == folder["logged"]
    assert filed["status"] == "pending", filed
    gui = _gui(folder)
    try:
        assert gui.fetchone("SELECT COUNT(*) AS n FROM assistant_proposals")["n"] == 1
    finally:
        gui.close()


def test_preparing_another_session_or_another_conversation_does_not_count(folder):
    from mcp_tools.propose_content import READ_FIRST_CODE
    server = _server(folder)
    # Prepared a different session in this conversation: still refused.
    _other, refused = calls(
        server,
        ("prepare_block_results", {"review_session_id": folder["profile"].session_id}),
        ("propose_block_results", _args(folder)))
    assert refused["code"] == READ_FIRST_CODE, refused
    # Prepared in one conversation (MCP session), proposed in a new one.
    call(server, "prepare_block_results", {"review_session_id": folder["logged"]})
    again = call(server, "propose_block_results", _args(folder))
    assert again["code"] == READ_FIRST_CODE, again


def test_the_open_session_is_prepared_with_no_session_named(folder):
    """With no session named, both tools use the entry form's session, so
    preparing it with no argument lets the block through."""
    args = _args(folder)
    del args["review_session_id"]
    server = _server(folder, open_session=lambda: folder["logged"])
    _prepared, filed = calls(server, ("prepare_block_results", {}),
                             ("propose_block_results", args))
    assert filed["status"] == "pending", filed
