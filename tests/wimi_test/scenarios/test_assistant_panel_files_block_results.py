"""#831 Wave 4, in the running app: the student is on the entry form of a
new session, sends the panel a bank's results table, and the model calls
``prepare_block_results`` (with no session named: the panel tells the server
which session the entry form is on) and then ``propose_block_results``. ONE
proposal is filed, in a batch of its own titled for the block, with its rows
checked against what the student sent, applied at once even though it is
the bank's first block (owner 2026-11-25, #1117), and it appears in the
history list.

The "model" is :class:`FakeModelServer` on 127.0.0.1 in this process; no
request leaves the machine. The table is typed with real input
(``Input.insertText``) and sent with a hit-tested click (#114).
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from wimi_test.page import WimiPage
from wimi_test.session import WimiTestSession

from _helpers.assistant_panel import (
    FakeModelServer, call, panel_tab, tab_click, tab_eval, tab_poll, text_reply,
    tool_call_reply,
)
from _helpers.screen_driving import enable_writes
from _helpers.w114_form_ready import poll

TABLE = ("1\t40211\tCorrect\tCardiology\n"
         "2\t40212\tIncorrect\tRenal\n"
         "3\t40213\tCorrect\tCardiology")


@pytest.mark.slow
@pytest.mark.regression
def test_a_block_sent_from_the_entry_form_is_one_proposal_for_that_session(
        wimi_session: WimiTestSession, wimi_page: WimiPage) -> None:
    db = wimi_session.user.db
    exam = db.create_exam_context(exam_name="W4 panel", exam_description="",
                                  hierarchy_levels=["System"])
    cardio = db.create_subject_node(exam_context=exam.exam_name, name="Cardio",
                                    level_type="System")
    bank = db.create_question_source("QBank P", exam_ids=[exam.id])
    session = db.create_review_session(
        exam_context_id=exam.id, total_questions=None, total_incorrect=None,
        question_source_id=bank.id, session_name="Panel block",
        date_encountered=date(2026, 11, 3), totals_source="logged")

    wimi_page.goto("dashboard")
    assert poll(wimi_page, "document.readyState === 'complete' && typeof api === 'object'")
    enable_writes(wimi_page)
    wimi_page.goto("entry-form", query={"session_id": session.id})
    assert poll(wimi_page, "typeof EntryState === 'object' && EntryState.isLoading === false",
                timeout_ms=30000)
    # Positive control: the pane knows the entry form's session.
    status = {}
    for _ in range(150):
        status = call(wimi_page, "await api.getBrowserPaneStatus()") or {}
        if status.get("session_id") == session.id:
            break
        wimi_page.wait_for_timeout(100)
    assert status.get("session_id") == session.id, (
        f"the entry form never told the pane its session: {status}")

    rows = [{"position": 1, "bank_qid": "40211", "result": "correct",
             "bank_category": ["Cardiology"], "subject_id": cardio.id},
            {"position": 2, "bank_qid": "40212", "result": "incorrect",
             "bank_category": ["Renal"]},
            {"position": 3, "bank_qid": "40213", "result": "correct",
             "bank_category": ["Cardiology"], "subject_id": cardio.id}]
    with FakeModelServer([
        tool_call_reply("call_1", "prepare_block_results", {}),
        tool_call_reply("call_2", "propose_block_results", {
            "rows": rows, "result_column": "Result", "category_columns": ["Subject"],
            "question_id_column": "ID", "bank_label": "QBank P"}),
        text_reply("I have proposed the block for you to check."),
    ]) as model:
        saved = call(wimi_page, "await api.saveAssistantSettings("
                     + json.dumps({"provider": "local", "model": "fake-model",
                                   "endpoint": model.endpoint}) + ")")
        assert saved["provider"] == "local", saved
        try:
            assert call(wimi_page, "await api.openAssistantPanel()")["open"] is True
            with panel_tab(wimi_session) as tab:
                assert tab_poll(wimi_page, tab,
                                "!document.querySelector('.assistant-page').hasAttribute('inert')"
                                " && document.getElementById('assistant-problem').hidden")
                tab_click(tab, "#assistant-message")
                tab.Input.insertText(text="Log this block:\n" + TABLE)
                tab_click(tab, "#assistant-send")
                assert tab_poll(wimi_page, tab,
                                "document.getElementById('assistant-transcript').textContent"
                                ".includes('I have proposed the block')", timeout_ms=40000), (
                    tab_eval(tab, "document.getElementById('assistant-transcript').textContent"))
        finally:
            call(wimi_page, "await api.closeAssistantPanel()")
        assert len(model.requests) == 3
        prepared = json.dumps(model.requests[1]["body"]["messages"])
        assert "open_in_entry_form" in prepared, "prepare did not use the entry form's session"

    # Applied at once, the bank's first block on the exam included (owner
    # 2026-11-25, #1117): its entries are drafts for the student to go
    # through, and nothing is remembered for the bank until one is saved.
    proposals = db.fetchall(
        "SELECT p.op, p.status, p.payload_json, b.title, b.origin_kind"
        " FROM assistant_proposals p JOIN assistant_batches b ON b.id = p.batch_id")
    assert [(r["op"], r["status"], r["origin_kind"]) for r in proposals] == [
        ("entry.block_results", "applied", "panel")], proposals
    made = db.fetchall("SELECT question_id, assistant_review FROM question_entries"
                       " WHERE review_session_id = ? ORDER BY entry_order, id",
                       (session.id,))
    assert [(r["question_id"], r["assistant_review"]) for r in made] == [
        ("40211", 1), ("40212", 1), ("40213", 1)], made
    assert db.get_bank_result_format(bank.id, exam.id) is None
    assert proposals[0]["title"] == "Block results: QBank P"
    payload = json.loads(proposals[0]["payload_json"])
    assert payload["review_session_id"] == session.id
    assert payload["source_check"] == "checked"
    assert len(payload["rows"]) == 3

    wimi_page.goto("assistant-proposals")
    assert poll(wimi_page, "!!document.querySelector('.block-results-table')",
                timeout_ms=20000), "the review list does not show the block's table"
