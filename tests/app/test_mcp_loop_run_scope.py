"""What the server enforces inside a loop run (#1102 Wave 1).

A loop run's questions each get their own MCP session whose context carries
the run's scope (``ServerContext.loop_run``). ``mcp_tools.proposals.propose``
then files every change into the run's ONE batch (decision 4), refuses a
removal (decision 8), keeps entries in the run's review session and makes no
session (decision 6), and in a metadata-only run refuses copied text
(decision 1). The last test drives the whole thing: the run driver, the
panel's own server and its direct-change hop, on a real profile.

#1198 adds two rules: a question changes nothing until its own MCP session
has read the page (``read_bank_page``, ``read_bank_page_code`` or
``bank_snapshot``), and ``report_loop_question`` is an alternative to the
``LOOP:`` line that drives the run the same way.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import pytest

from database import MasterDatabase, UserDatabase
from database.proposal_test_ops import register_test_ops, unregister_test_ops
from mcp_server import build_server
from mcp_tools.context import LoopRunScope, ServedProfile, ServerContext
from tests.app._mcp_seed import READ_PAGE, PageStub, calls_in_memory, seed_profile

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def test_ops():
    register_test_ops()
    yield
    unregister_test_ops()


class Profile:
    def __init__(self, tmp_path, mode="metadata"):
        self.data = tmp_path / "data"
        self.master = MasterDatabase(data_dir=self.data, error_logger=None)
        self.seeded = seed_profile(self.master, "wren")
        self.db = UserDatabase(self.seeded.db_path, self.seeded.user_id, "wren",
                               device_id=self.master.get_device_id())
        self.db.update_device_settings(mcp_write_enabled=True,
                                       browser_control_enabled=True,
                                       bank_page_read_enabled=True)
        self.page = PageStub()
        self.run = self.db.create_loop_run("Log each question.",
                                           session_id=self.seeded.session_id,
                                           collect_mode=mode)
        self.batch_id = self.db.create_assistant_batch("panel", title="Run")["id"]
        self.db.set_loop_run_batch(self.run["id"], self.batch_id)
        self.scope = LoopRunScope(self.run["id"], self.batch_id,
                                  self.seeded.session_id, mode)
        self.other_session = self.db.create_review_session(
            exam_context_id=self.seeded.exam_id, total_questions=10,
            total_incorrect=1, session_name="Another block").id

    def served(self):
        return ServedProfile(self.seeded.user_id, "wren", self.seeded.db_path,
                             self.master.get_device_id(), "open_in_wimi")

    def server(self, scope=True, **extra):
        ctx = ServerContext(app_data_dir=self.data, profile_resolver=self.served,
                            transport="panel", origin_kind="panel", dev_tools=True,
                            loop_run=self.scope if scope else None,
                            screen=lambda: self.page, **extra)
        return build_server(ctx)

    def call(self, name, args, *, read=True, **server):
        """One call on a fresh MCP session; in a run it reads the page
        first, on the same session (#1198), unless ``read=False``."""
        steps = ([READ_PAGE] if read else []) + [(name, args)]
        return asyncio.run(calls_in_memory(self.server(**server), steps))[-1]

    def proposals(self):
        return self.db.fetchall("SELECT * FROM assistant_proposals ORDER BY id")

    def subject_id(self):
        return self.db.fetchone("SELECT id FROM subject_nodes ORDER BY id LIMIT 1")["id"]

    def close(self):
        self.db.close()
        self.master.close()


@pytest.fixture
def profile(tmp_path):
    p = Profile(tmp_path)
    yield p
    p.close()


def test_every_change_goes_into_the_runs_batch(profile):
    """Two questions, two MCP sessions, one batch: the run's."""
    a = profile.call("propose_test_operation",
                     {"op": "test.create_source", "payload": {"name": "A"}})
    b = profile.call("propose_test_operation",
                     {"op": "test.create_source", "payload": {"name": "B"}})
    assert a["batch_id"] == b["batch_id"] == profile.batch_id, (a, b)
    assert profile.db.count_assistant_batches() == 1
    # Control: outside a run each session opens its own batch.
    c = profile.call("propose_test_operation",
                     {"op": "test.create_source", "payload": {"name": "C"}}, scope=False)
    assert c["batch_id"] != profile.batch_id


def test_a_batch_named_by_the_model_is_still_the_runs(profile):
    other = profile.db.create_assistant_batch("panel")["id"]
    reply = profile.call("propose_test_operation", {
        "op": "test.create_source", "payload": {"name": "A"}, "batch_id": other})
    assert reply["batch_id"] == profile.batch_id


def test_a_removal_is_refused_inside_a_run(profile):
    reply = profile.call("propose_test_operation", {
        "op": "test.archive_subject", "payload": {"node_id": profile.subject_id()}})
    assert reply["code"] == "removal_refused", reply
    assert "Nothing was removed" in reply["error"]
    assert profile.proposals() == []
    # Control: outside a run the same removal is recorded (and asks first).
    out = profile.call("propose_test_operation", {
        "op": "test.archive_subject", "payload": {"node_id": profile.subject_id()}},
        scope=False)
    assert "proposal_id" in out, out


def test_a_payload_dependent_removal_is_refused_too(profile):
    """``bank.category_subjects`` asks first only when it removes: the
    refusal reads the operation's own predicate, not a fixed list."""
    from database import proposal_ops
    from mcp_tools.proposals import loop_run_refusal
    proposal_ops.register_builtin_ops()
    asking = {"op": "note.delete", "payload": {"note_id": 1}}
    assert loop_run_refusal(profile.scope, profile.db, asking)[0] == "removal_refused"
    plain = {"op": "test.create_source", "payload": {"name": "A"}}
    assert loop_run_refusal(profile.scope, profile.db, plain) is None


def test_an_entry_goes_into_the_runs_session_only(profile):
    wrong = profile.call("propose_entry", {"review_session_id": profile.other_session,
                                           "user_answer": "A", "correct_answer": "B"})
    assert wrong["code"] == "outside_run_session", wrong
    assert f"review_session_id {profile.seeded.session_id}" in wrong["error"]
    right = profile.call("propose_entry", {"review_session_id": profile.seeded.session_id,
                                           "user_answer": "A", "correct_answer": "B"})
    assert "proposal_id" in right and right["batch_id"] == profile.batch_id, right
    assert len(profile.proposals()) == 1


def test_a_run_never_creates_a_session(profile):
    reply = profile.call("propose_review_session", {
        "exam_context_id": profile.seeded.exam_id, "session_name": "New block"})
    assert reply["code"] == "outside_run_session", reply
    assert profile.proposals() == []


def test_a_metadata_run_refuses_copied_text(profile):
    reply = profile.call("propose_entry", {
        "review_session_id": profile.seeded.session_id, "user_answer": "A",
        "correct_answer": "B", "explanation": "The stem describes preload."})
    assert reply["code"] == "metadata_only", reply
    assert "explanation" in reply["error"]
    note = profile.call("propose_note", {"content_html": "<p>Copied stem.</p>"})
    assert note["code"] == "metadata_only", note
    assert profile.proposals() == []


def test_a_run_that_may_copy_text_takes_it_and_labels_it_copied(tmp_path):
    """Owner, on #1102 after Wave 1: the copied fields say exactly "Copied
    from the question bank by the assistant. Check it." in place of the
    "Your words" label. The panel's run sessions carry the student's
    messages (the brief), and copied text is not in them: decision 14's
    check does not apply in such a run."""
    p = Profile(tmp_path, mode="with_text")
    try:
        reply = p.call("propose_entry", {
            "review_session_id": p.seeded.session_id, "user_answer": "A",
            "correct_answer": "B", "explanation": "The stem describes preload."},
            student_messages=["Log each question."])
        assert "proposal_id" in reply, reply
        [row] = p.proposals()
        assert json.loads(row["payload_json"])["words"] == "copied"
        labels = [f["label"] for f in p.db._describe(dict(row))["fields"]]
        assert "Explanation. Copied from the question bank by the assistant. Check it." in labels
        assert not [l for l in labels if "Your words" in l]
    finally:
        p.close()


def test_outside_a_run_the_label_is_still_your_words(profile):
    """Control: an outside client's entry keeps STUDENT_WORDS_LABEL."""
    reply = profile.call("propose_entry", {
        "review_session_id": profile.seeded.session_id, "user_answer": "A",
        "correct_answer": "B", "explanation": "The stem describes preload."}, scope=False)
    assert "proposal_id" in reply, reply
    row = profile.proposals()[-1]
    labels = [f["label"] for f in profile.db._describe(dict(row))["fields"]]
    assert "Explanation. Your words, as given to the assistant. Check them." in labels


def test_a_run_whose_batch_was_undone_files_nothing(profile):
    with profile.db.transaction():
        profile.db.execute("UPDATE assistant_batches SET undone_at = CURRENT_TIMESTAMP"
                           " WHERE id = ?", (profile.batch_id,))
    reply = profile.call("propose_test_operation",
                         {"op": "test.create_source", "payload": {"name": "A"}})
    assert reply["code"] == "run_batch_undone", reply
    assert profile.db.count_assistant_batches() == 1


def test_the_scope_reaches_the_panels_context_from_a_plain_dict():
    from app.assistant.client import panel_context
    ctx = panel_context(app_data_dir=".", profile_resolver=lambda: None,
                        student_messages=[], loop_run={
                            "run_id": 1, "batch_id": 2, "session_id": 3,
                            "collect_mode": "with_text", "profile": [1, "x.db"]})
    assert ctx.loop_run == LoopRunScope(1, 2, 3, "with_text")
    assert panel_context(app_data_dir=".", profile_resolver=lambda: None,
                         student_messages=[]).loop_run is None


# -- the whole run, through the panel's own server ---------------------------------

def _drive(profile, script, *, question_cap=5):
    """Run the driver over ``script`` (one list of provider events per model
    call) through the panel's own server and its direct-change hop
    (``apply_now`` running ``work(db)`` directly, as no Qt loop runs here).
    Returns ``(end, run, contexts)``."""
    from app.assistant.client import open_panel_session, build_panel_server, panel_context
    from app.assistant.direct_changes import ProposalWaits, apply_now
    from app.assistant.loop_runs import LoopRunDriver, RunStore
    from app.assistant.providers.base import CancelToken

    db = profile.db
    run = db.create_loop_run("Log each question.", session_id=profile.seeded.session_id,
                             question_cap=question_cap, pause_seconds=1)

    def on_gui(work, _timeout):
        return work(db)

    def hop(proposal_id, _who):
        return apply_now(proposal_id, on_gui=on_gui, waits=ProposalWaits(),
                         owner="panel", open_dialog=lambda _p: None,
                         announce=lambda _db, _o: None)

    contexts = []

    def open_session(conversation):
        ctx = panel_context(app_data_dir=profile.data, profile_resolver=profile.served,
                            student_messages=conversation.student_messages,
                            open_session=conversation.open_session, apply=hop,
                            loop_run=conversation.loop_scope, dev_tools=True,
                            screen=lambda: profile.page)
        contexts.append(ctx)
        return open_panel_session(build_panel_server(ctx))

    class Provider:
        kind, model = "local", "fake"

        def stream(self, messages, tools, cancel, *, system=None):
            events = script.pop(0)

            async def gen():
                for event in events:
                    yield event
            return gen()

    async def no_pause(_seconds):
        return None

    driver = LoopRunDriver(run["id"], store=RunStore(on_gui), provider=Provider(),
                           open_session=open_session, emit=lambda e: None,
                           sleep=no_pause)
    end = asyncio.run(driver.run(CancelToken()))
    return end, run, contexts


def _read():
    from app.assistant.providers.base import Done, ToolCall
    return [ToolCall(id="read", name="read_bank_page", arguments={}), Done()]


def _source(name):
    from app.assistant.providers.base import Done, ToolCall
    return [ToolCall(id="p", name="propose_test_operation",
                     arguments={"op": "test.create_source", "payload": {"name": name}}),
            Done()]


def _line(text):
    from app.assistant.providers.base import Done, TextDelta
    return [TextDelta(text), Done()]


def _report(outcome, note=None):
    from app.assistant.providers.base import Done, ToolCall
    args = {"outcome": outcome}
    if note is not None:
        args["note"] = note
    return [ToolCall(id="rep", name="report_loop_question", arguments=args), Done()]


def test_a_run_through_the_panels_server_files_one_batch_and_skips_a_removal(profile):
    """The driver, the panel's in-process server and its direct-change hop:
    question 1 makes a change, question 2 tries a removal and is skipped,
    question 3 makes a change and says it was the last. Each question
    reads the page first (#1198)."""
    from app.assistant.providers.base import Done, ToolCall

    removal = [ToolCall(id="r", name="propose_test_operation",
                        arguments={"op": "test.archive_subject",
                                   "payload": {"node_id": profile.subject_id()}}), Done()]
    script = [_read(), _source("Q1"), _line("LOOP: next"),
              _read(), removal, _line("LOOP: next"),
              _read(), _source("Q3"), _line("LOOP: last")]
    end, run, contexts = _drive(profile, script)
    db = profile.db
    assert end["status"] == "finished", end
    items = [(i["status"], i["reason"]) for i in db.list_loop_items(run["id"])]
    assert items == [("done", None), ("skipped", "removal_refused"), ("done", None)]
    batch_id = db.get_loop_run(run["id"])["batch_id"]
    rows = db.fetchall("SELECT op, status, batch_id FROM assistant_proposals"
                       " WHERE batch_id = ? ORDER BY id", (batch_id,))
    assert [(r["op"], r["status"]) for r in rows] == [
        ("test.create_source", "applied"), ("test.create_source", "applied")]
    assert all(ctx.loop_run.batch_id == batch_id for ctx in contexts)
    assert len(contexts) == 3
    assert profile.page.reads == 3


# -- #1198: read the page first ---------------------------------------------------

def test_a_change_in_a_run_is_refused_until_the_question_reads_the_page(profile):
    """Owner, PR #1197 comment 15917, answer 4: "enforce it"."""
    early = profile.call("propose_test_operation",
                         {"op": "test.create_source", "payload": {"name": "A"}}, read=False)
    assert early["code"] == "read_first", early
    assert "read the page first" in early["error"]
    assert "read_bank_page" in early["error"] and "bank_snapshot" in early["error"]
    assert profile.proposals() == []
    # After a read on the same session, the same change goes in.
    after = profile.call("propose_test_operation",
                         {"op": "test.create_source", "payload": {"name": "A"}})
    assert after.get("status") == "applied" or "proposal_id" in after, after
    assert len(profile.proposals()) == 1


def test_an_entry_too_is_refused_before_the_read(profile):
    args = {"review_session_id": profile.seeded.session_id,
            "user_answer": "A", "correct_answer": "B"}
    assert profile.call("propose_entry", args, read=False)["code"] == "read_first"
    assert "proposal_id" in profile.call("propose_entry", args)


def test_outside_a_run_no_read_is_needed(profile):
    reply = profile.call("propose_test_operation",
                         {"op": "test.create_source", "payload": {"name": "A"}},
                         read=False, scope=False)
    assert "proposal_id" in reply, reply


def test_a_read_on_another_question_does_not_count(profile):
    """Each question is its own MCP session: a read on one does not let the
    next one change things without reading."""
    server = profile.server()
    asyncio.run(calls_in_memory(server, [READ_PAGE]))
    [reply] = asyncio.run(calls_in_memory(server, [
        ("propose_test_operation", {"op": "test.create_source", "payload": {"name": "A"}})]))
    assert reply["code"] == "read_first", reply
    assert profile.proposals() == []


def test_a_refused_read_does_not_count(profile):
    class Unreadable:
        def read_bank_page(self, timeout=None):
            return {"ok": False, "code": "pdf_viewer", "message": "A PDF cannot be read."}

    profile.page = Unreadable()
    read, reply = asyncio.run(calls_in_memory(profile.server(), [
        READ_PAGE,
        ("propose_test_operation", {"op": "test.create_source", "payload": {"name": "A"}})]))
    assert read["code"] == "pdf_viewer", read
    assert reply["code"] == "read_first", reply


class _Pane(PageStub):
    """A pane that also answers the bank_ tools' actions and the code read."""

    def __init__(self):
        super().__init__()
        self.actions = []
        self.confirmations = None

    def browser_action(self, action, args, timeout=None):
        self.actions.append(action)
        base = {"ok": True, "host": "bank.example", "title": "Block 3"}
        if action == "snapshot":
            return {**base, "total": 1, "items": [
                {"ref": "s1-1", "kind": "button", "name": "Next", "in_view": True}]}
        if action == "resolve":
            return {**base, "label": "Next", "kind": "button", "editable": False,
                    "password": False, "dialog_text": "", "disabled": False, "count": 1}
        return base

    def read_bank_page_code(self, args, timeout=None):
        return {"ok": True, "host": "bank.example", "title": "Block 3",
                "html": "<p>Q1</p>", "full_length": 9, "tag": "html"}


@pytest.mark.parametrize("read", [
    ("bank_snapshot", {}),
    ("read_bank_page_code", {}),
])
def test_a_page_map_or_a_code_read_counts_as_reading(profile, read):
    profile.page = _Pane()
    got, reply = asyncio.run(calls_in_memory(profile.server(), [
        read,
        ("propose_test_operation", {"op": "test.create_source", "payload": {"name": "A"}})]))
    assert "error" not in got, got
    assert "proposal_id" in reply, reply


def test_pressing_the_banks_next_is_not_gated(profile):
    """The choice recorded on the PR: a click, a key or typing changes
    nothing in WIMI, and a page the read tools refuse (a PDF, say) must
    still be left with the bank's own Next, as the brief asks."""
    profile.page = _Pane()
    [reply] = asyncio.run(calls_in_memory(profile.server(), [
        ("bank_click", {"label": "Next"})]))
    assert reply.get("code") != "read_first", reply
    assert reply.get("ok") is True, reply
    assert "click" in profile.page.actions


# -- #1198: report_loop_question, the alternative to the LOOP: line -----------------

def test_the_report_tool_is_listed_only_in_a_runs_question(profile):
    from tests.app._mcp_seed import surface_in_memory
    assert "report_loop_question" in asyncio.run(surface_in_memory(profile.server()))["tools"]
    assert "report_loop_question" not in asyncio.run(
        surface_in_memory(profile.server(scope=False)))["tools"]


def test_the_report_tool_refuses_outside_a_run_and_a_bad_outcome(profile):
    ctx = ServerContext(app_data_dir=profile.data, profile_resolver=profile.served,
                        transport="panel", origin_kind="panel", dev_tools=True,
                        loop_run=profile.scope)
    server = build_server(ctx)
    [bad] = asyncio.run(calls_in_memory(server, [
        ("report_loop_question", {"outcome": "done"})]))
    assert bad["code"] == "bad_outcome", bad
    ctx.loop_run = None
    [outside] = asyncio.run(calls_in_memory(server, [
        ("report_loop_question", {"outcome": "next"})]))
    assert outside["code"] == "not_in_run", outside
    assert "only for a run over a session" in outside["error"]


def test_the_tool_and_the_line_both_drive_the_run(profile):
    """Question 1 reports with the tool, question 2 with the line, question 3
    with the tool's "last": three done questions and a finished run."""
    script = [_read(), _source("Q1"), _report("next"), _line("Done with this one."),
              _read(), _source("Q2"), _line("LOOP: next"),
              _read(), _source("Q3"), _report("last"), _line("That was the last.")]
    end, run, _contexts = _drive(profile, script)
    assert end["status"] == "finished", end
    items = [(i["status"], i["reason"]) for i in profile.db.list_loop_items(run["id"])]
    assert items == [("done", None), ("done", None), ("done", None)]


def test_a_failed_report_by_tool_counts_as_the_lines_failed(profile):
    script = [_read(), _report("failed", "The page would not load."), _line("Sorry."),
              _read(), _line("LOOP: last")]
    end, run, _contexts = _drive(profile, script)
    items = [(i["status"], i["reason"], i["note"])
             for i in profile.db.list_loop_items(run["id"])]
    assert items[0] == ("failed", "model_failed", "The page would not load."), items
    assert end["status"] == "finished", end


def test_a_refused_report_is_no_report(profile):
    script = [_read(), _report("done"), _line("Finished."),
              _read(), _line("LOOP: last")]
    _end, run, _contexts = _drive(profile, script)
    first = profile.db.list_loop_items(run["id"])[0]
    assert (first["status"], first["reason"]) == ("failed", "no_report")


def test_the_line_still_decides_when_both_are_given(profile):
    """The tool said last, the line said next: the line counts, so the run
    goes on to a second question."""
    script = [_read(), _report("last"), _line("LOOP: next"),
              _read(), _line("LOOP: last")]
    end, run, _contexts = _drive(profile, script)
    assert len(profile.db.list_loop_items(run["id"])) == 2
    assert end["status"] == "finished", end


def test_the_report_tools_name_is_the_drivers():
    from app.assistant.loop_runs import REPORT_TOOL
    from mcp_tools.loop_runs import REPORT_TOOL_NAME
    assert REPORT_TOOL == REPORT_TOOL_NAME


def test_the_brief_mentions_the_tool_and_the_enforced_read():
    from app.assistant.loop_runs import run_brief
    brief = run_brief({"question_cap": 5, "instruction": "Log it.",
                       "collect_mode": "metadata", "session_id": 7}, 1)
    assert "report_loop_question" in brief
    assert "LOOP: next" in brief
    assert "WIMI refuses every change until this question has read the page" in brief
